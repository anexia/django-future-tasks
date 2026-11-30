"""
Runs one worker sub-process per queue and restarts crashed workers.

This module must not import any models on module level: with the `spawn` start method, the
worker sub-process imports it (to find `run_worker`) before Django has been set up.
"""

import logging
import multiprocessing
import time

from django import db

logger = logging.getLogger("process_future_tasks")

WORKER_RESTART_COOLDOWN = 10


def _multiprocessing_context():
    # `fork` keeps the already configured Django state (e.g. the test database) in the
    # worker processes. Platforms without `fork` fall back to `spawn`.
    if "fork" in multiprocessing.get_all_start_methods():
        return multiprocessing.get_context("fork")
    return multiprocessing.get_context("spawn")


def run_worker(queue, tick):
    """Entry point of a worker sub-process."""
    from django.apps import apps

    if not apps.ready:
        import django

        django.setup()

    from django_future_tasks.worker import FutureTaskWorker

    db.connections.close_all()

    worker = FutureTaskWorker(queue=queue, tick=tick)
    worker.install_signal_handlers()
    logger.info(f"Worker for queue '{queue}' started")
    worker.run()
    logger.info(f"Worker for queue '{queue}' stopped")


class WorkerProcess:
    def __init__(self, queue):
        self.queue = queue
        self.process = None
        # Monotonic timestamp, after which a crashed worker gets restarted.
        self.restart_at = None


class WorkerSupervisor:
    """Starts a worker sub-process per queue and restarts it after a crash."""

    def __init__(self, queues, tick=1):
        self.tick = tick
        self.workers = {queue: WorkerProcess(queue) for queue in queues}
        self._context = _multiprocessing_context()
        self._running = True

    def stop(self):
        self._running = False

    def _start(self, worker):
        # Child processes must open their own database connections, so make sure no open
        # connection is inherited.
        db.connections.close_all()

        worker.process = self._context.Process(
            target=run_worker,
            args=(worker.queue, self.tick),
            name=f"future-tasks-worker-{worker.queue}",
        )
        worker.process.start()
        worker.restart_at = None
        logger.info(
            f"Started worker process {worker.process.pid} for queue '{worker.queue}'",
        )

    def check_workers(self):
        now = time.monotonic()
        for worker in self.workers.values():
            if worker.process is not None and not worker.process.is_alive():
                worker.process.join()
                logger.error(
                    f"Worker process {worker.process.pid} for queue '{worker.queue}' exited "
                    f"unexpectedly with exit code {worker.process.exitcode}, restarting in "
                    f"{WORKER_RESTART_COOLDOWN} seconds",
                )
                worker.process.close()
                worker.process = None
                worker.restart_at = now + WORKER_RESTART_COOLDOWN

            if (
                worker.process is None
                and worker.restart_at is not None
                and now >= worker.restart_at
            ):
                self._start(worker)

    def _shutdown(self):
        alive = [
            worker
            for worker in self.workers.values()
            if worker.process is not None and worker.process.is_alive()
        ]
        for worker in alive:
            try:
                worker.process.terminate()
            except ProcessLookupError:
                pass
        for worker in alive:
            worker.process.join()
            logger.info(
                f"Worker process {worker.process.pid} for queue '{worker.queue}' stopped",
            )

    def run(self):
        for worker in self.workers.values():
            self._start(worker)

        try:
            while self._running:
                time.sleep(self.tick)
                if self._running:
                    self.check_workers()
        finally:
            self._shutdown()
