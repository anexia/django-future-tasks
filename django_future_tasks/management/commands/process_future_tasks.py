import logging
import signal

from django.core.management.base import BaseCommand, CommandError

from django_future_tasks.models import DEFAULT_QUEUE, QUEUE_MAX_LENGTH
from django_future_tasks.supervisor import WorkerSupervisor
from django_future_tasks.worker import FutureTaskWorker

logger = logging.getLogger("process_future_tasks")


def parse_queues(value):
    """Parse a comma separated list of queue names, keeping the order and dropping duplicates."""
    queues = []
    for queue in value.split(","):
        queue = queue.strip()
        if queue and queue not in queues:
            queues.append(queue)

    if not queues:
        raise CommandError("At least one queue name must be given.")
    too_long = [queue for queue in queues if len(queue) > QUEUE_MAX_LENGTH]
    if too_long:
        raise CommandError(
            f"Queue names must not be longer than {QUEUE_MAX_LENGTH} characters: {', '.join(too_long)}",
        )
    return queues


class Command(BaseCommand):
    help = (
        "Process future tasks from database. Every queue is processed in its own "
        "worker sub-process(es), which get restarted if they crash."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--onetimerun",
            action="append",
            type=bool,
            default=False,
            help="Run command only one times (in the current process, queue after queue)",
        )
        parser.add_argument(
            "--queues",
            default=DEFAULT_QUEUE,
            help=f"Comma separated list of queues to process (default: '{DEFAULT_QUEUE}')",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=1,
            help="Number of worker sub-processes per queue, i.e. how many tasks of a queue are "
            "processed in parallel (default: 1, ignored with --onetimerun)",
        )

    def _handle_termination(self, *args, **kwargs):
        self._running = False
        if self.supervisor is not None:
            self.supervisor.stop()

    def _handle_options(self, options):
        self.tick = 1
        self.one_time_run = options["onetimerun"]
        self.queues = parse_queues(options["queues"])
        self.workers_per_queue = options["workers"]
        if self.workers_per_queue < 1:
            raise CommandError("The number of workers must be at least 1.")

    def handle(self, *args, **options):
        # Load given options.
        self._handle_options(options)

        if self.one_time_run:
            for queue in self.queues:
                FutureTaskWorker(queue=queue, tick=self.tick).run(one_time_run=True)
            return

        self.supervisor = WorkerSupervisor(
            queues=self.queues,
            tick=self.tick,
            workers_per_queue=self.workers_per_queue,
        )
        if not self._running:
            # Terminated before the supervisor has been created.
            return
        logger.info(
            f"Processing future tasks on queues: {', '.join(self.queues)} "
            f"({self.workers_per_queue} worker(s) per queue)",
        )
        self.supervisor.run()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.supervisor = None

        # The command will run as long as the `_running` attribute is set to `True`. To safely
        # quit the command, just set this attribute to `False`: the worker processes get
        # terminated, finish their running tick and quit afterwards.
        self._running = True

        # Register system signal handler to gracefully quit the service when
        # getting a `SIGINT` or `SIGTERM` signal (e.g. by CTRL+C).
        signal.signal(signal.SIGINT, self._handle_termination)
        signal.signal(signal.SIGTERM, self._handle_termination)
