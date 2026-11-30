import contextlib
import logging
import os
import signal
import socket
import sys
import threading
import time
import timeit
import traceback
from datetime import timedelta
from sys import intern

from django import db
from django.db import router, transaction

from django_future_tasks import utils
from django_future_tasks.exceptions import TaskLost, exception_class_path
from django_future_tasks.handlers import future_task_signal
from django_future_tasks.models import FutureTask

logger = logging.getLogger("process_future_tasks")

HEARTBEAT_INTERVAL = 10

# Seconds without a heartbeat, after which an `in_progress` task is considered lost (e.g. the
# worker process or its server crashed). Lost tasks are marked as interrupted, they are never
# executed again (at-most-once execution).
HEARTBEAT_TIMEOUT = 60

LOST_TASK_RESULT = {
    "exception": "The worker processing this task stopped sending heartbeats.",
    "exception_class": exception_class_path(TaskLost),
    "args": [],
    "traceback": [],
}


class _HeartbeatThread(threading.Thread):
    """Regularly refreshes the heartbeat of the task the worker is currently processing."""

    def __init__(self, worker):
        super().__init__(name=f"future-tasks-heartbeat-{worker.queue}", daemon=True)
        self.worker = worker
        self._stopped = threading.Event()

    def stop(self):
        self._stopped.set()

    def run(self):
        try:
            while not self._stopped.wait(HEARTBEAT_INTERVAL):
                task_pk = self.worker.current_task_pk
                if task_pk is None:
                    continue
                try:
                    FutureTask.objects.filter(
                        pk=task_pk,
                        status=FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
                        worker=self.worker.worker_id,
                    ).update(heartbeat=utils.database_now())
                except Exception:
                    logger.exception("Updating the task heartbeat failed")
                    db.connection.close()
        finally:
            db.connection.close()


class FutureTaskWorker:
    """
    Processes the due future tasks of a single queue.

    Several workers (on the same or on different servers) may process the same queue: every
    task is claimed with an atomic, conditional update before it is processed, so each task
    is executed at most once.
    """

    def __init__(self, queue, tick=1, runtime_state=None):
        self.queue = queue
        self.tick = tick
        self.current_task_pk = None
        # Shared with the supervisor, which enforces the maximal runtime of the running task:
        # [task pk, maximal runtime in seconds], 0 meaning none.
        self.runtime_state = runtime_state
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"

        # The worker will run as long as the `_running` attribute is set to `True`. To safely
        # quit the worker, just set this attribute to `False` and the worker will finish a
        # running task and quit afterwards.
        self._running = True

    def install_signal_handlers(self):
        # Gracefully quit the worker when getting a `SIGINT` or `SIGTERM` signal
        # (e.g. by CTRL+C or by the parent process).
        signal.signal(signal.SIGINT, self.handle_termination)
        signal.signal(signal.SIGTERM, self.handle_termination)

    def handle_termination(self, *args, **kwargs):
        if self.current_task_pk is not None:
            FutureTask.objects.filter(pk=self.current_task_pk).update(
                status=FutureTask.FUTURE_TASK_STATUS_INTERRUPTED,
            )
        self._running = False

    def tasks_for_processing(self, now):
        return FutureTask.objects.filter(
            queue=self.queue,
            eta__lte=now,
            status=FutureTask.FUTURE_TASK_STATUS_OPEN,
        ).order_by("-priority", "eta", "pk")

    @staticmethod
    def _use_skip_locked(using):
        features = db.connections[using].features
        return (
            features.has_select_for_update_skip_locked
            and features.supports_select_for_update_with_limit
        )

    def claim_next_task(self):
        """
        Claim the next due task of the queue and return it, or `None` if there is none.

        The conditional update (`status` must still be `open`) guarantees that only one
        worker can claim a task. On databases supporting it, `SELECT ... FOR UPDATE SKIP
        LOCKED` additionally lets concurrent workers skip tasks another worker is claiming,
        instead of competing for the same task.
        """
        using = router.db_for_write(FutureTask)
        use_skip_locked = self._use_skip_locked(using)
        while True:
            # The row lock of `SELECT ... FOR UPDATE` needs a transaction. Without it, no
            # transaction is used: the conditional update is atomic on its own, and e.g. SQLite
            # cannot upgrade a reading transaction to a writing one under concurrency.
            with (
                transaction.atomic(using=using)
                if use_skip_locked
                else contextlib.nullcontext(),
            ):
                now = utils.database_now()
                candidates = self.tasks_for_processing(now).using(using)
                if use_skip_locked:
                    candidates = candidates.select_for_update(skip_locked=True)
                task = candidates.first()
                if task is None:
                    return None

                claimed = (
                    FutureTask.objects.using(using)
                    .filter(pk=task.pk, status=FutureTask.FUTURE_TASK_STATUS_OPEN)
                    .update(
                        status=FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
                        worker=self.worker_id,
                        heartbeat=now,
                        started_at=now,
                    )
                )

            if claimed:
                task.refresh_from_db()
                return task
            # Another worker claimed the task in the meantime, try the next one.

    def recover_lost_tasks(self):
        """Mark `in_progress` tasks of the queue without a recent heartbeat as interrupted."""
        expired = utils.database_now() - timedelta(seconds=HEARTBEAT_TIMEOUT)
        count = FutureTask.objects.filter(
            queue=self.queue,
            status=FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
            heartbeat__lt=expired,
        ).update(
            status=FutureTask.FUTURE_TASK_STATUS_INTERRUPTED,
            result=LOST_TASK_RESULT,
            finished_at=utils.database_now(),
        )
        if count:
            logger.warning(
                f"Marked {count} lost task(s) on queue '{self.queue}' as interrupted",
            )

    @staticmethod
    def _convert_exception_args(args):
        return [str(arg) for arg in args]

    def _report_running_task(self, task_pk=0, max_runtime=0):
        if self.runtime_state is None:
            if max_runtime:
                logger.warning(
                    f"The maximal runtime of task {task_pk} is not enforced, as it is not "
                    f"processed by a worker sub-process (e.g. due to --onetimerun)",
                )
            return
        with self.runtime_state.get_lock():
            self.runtime_state[0] = task_pk
            self.runtime_state[1] = max_runtime or 0

    @staticmethod
    def _execute(task):
        if task.backend:
            # Enqueued via `django.tasks` (Django 6.0+ only, so imported lazily).
            from django_future_tasks.backends import execute_django_task

            task.result = execute_django_task(task)
        else:
            future_task_signal.send(sender=intern(task.type), instance=task)

    def process_task(self, task):
        self.current_task_pk = task.pk
        self._report_running_task(task.pk, task.max_runtime)
        try:
            start_time = timeit.default_timer()
            try:
                self._execute(task)
            finally:
                # Before saving the result: once the supervisor sees the task as finished, it
                # must not kill the process anymore.
                self._report_running_task()
            task.execution_time = timeit.default_timer() - start_time
            task.status = FutureTask.FUTURE_TASK_STATUS_DONE
        except Exception as exc:
            task.status = FutureTask.FUTURE_TASK_STATUS_ERROR
            task.result = {
                "exception": "An exception of type {} occurred.".format(
                    type(exc).__name__,
                ),
                "exception_class": exception_class_path(type(exc)),
                "args": self._convert_exception_args(exc.args),
                "traceback": traceback.format_exception(
                    *sys.exc_info(),
                    limit=None,
                    chain=None,
                ),
            }
            logger.exception(exc)
        self.current_task_pk = None
        task.finished_at = utils.database_now()
        task.save()

        if task.backend:
            from django_future_tasks.backends import send_task_finished

            send_task_finished(task)

    def handle_tick(self):
        self.recover_lost_tasks()

        while self._running:
            task = self.claim_next_task()
            if task is None:
                break
            self.process_task(task)

        time.sleep(self.tick)

    def run(self, one_time_run=False):
        heartbeat = _HeartbeatThread(self)
        heartbeat.start()
        try:
            while self._running:
                time.sleep(self.tick)

                try:
                    self.handle_tick()
                    if one_time_run:
                        break

                except Exception as exc:
                    logger.exception(
                        f"{exc.__class__.__name__} exception occurred...",
                    )

                    # As the database connection might have failed, we discard it here, so
                    # django will create a new one on the next database access.
                    db.close_old_connections()
        finally:
            heartbeat.stop()
