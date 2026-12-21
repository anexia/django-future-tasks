"""
Runs one or several worker sub-processes per queue and restarts crashed workers.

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


def run_worker(queue, tick, runtime_state=None):
    """Entry point of a worker sub-process."""
    from django.apps import apps

    if not apps.ready:
        import django

        django.setup()

    from django_future_tasks.worker import FutureTaskWorker

    db.connections.close_all()

    worker = FutureTaskWorker(queue=queue, tick=tick, runtime_state=runtime_state)
    worker.install_signal_handlers()
    logger.info(f"Worker for queue '{queue}' started")
    worker.run()
    logger.info(f"Worker for queue '{queue}' stopped")


def _timeout_result(max_runtime):
    from django_future_tasks.exceptions import TaskTimeout, exception_class_path

    return {
        "exception": f"The task exceeded its maximal runtime of {max_runtime} seconds "
        f"and has been killed.",
        "exception_class": exception_class_path(TaskTimeout),
        "args": [],
        "traceback": [],
    }


class WorkerProcess:
    def __init__(self, queue):
        self.queue = queue
        self.process = None
        # Monotonic timestamp, after which a crashed worker gets restarted.
        self.restart_at = None
        # Shared with the worker process: [task pk, maximal runtime in seconds].
        self.runtime_state = None
        # The running task as observed by the supervisor, and since when (monotonic).
        self.task_pk = None
        self.task_started_at = None


class WorkerSupervisor:
    """
    Starts the worker sub-processes of every queue, restarts them after a crash and kills them
    when their task exceeds the maximal runtime.
    """

    def __init__(self, queues, tick=1, workers_per_queue=1):
        self.tick = tick
        self.workers = [
            WorkerProcess(queue) for queue in queues for _ in range(workers_per_queue)
        ]
        self._context = _multiprocessing_context()
        self._running = True

    def stop(self):
        self._running = False

    def _start(self, worker):
        # Child processes must open their own database connections, so make sure no open
        # connection is inherited.
        db.connections.close_all()

        worker.runtime_state = self._context.Array("q", 2)
        worker.task_pk = worker.task_started_at = None
        worker.process = self._context.Process(
            target=run_worker,
            args=(worker.queue, self.tick, worker.runtime_state),
            name=f"future-tasks-worker-{worker.queue}",
        )
        worker.process.start()
        worker.restart_at = None
        logger.info(
            f"Started worker process {worker.process.pid} for queue '{worker.queue}'",
        )

    def _kill_if_runtime_exceeded(self, worker, now):
        """
        Kill the worker process if its task exceeds the maximal runtime and return whether it
        has been killed.

        The runtime is measured from when the supervisor first sees the task (at most one tick
        after it started), so a task is never killed too early.
        """
        if worker.process is None or worker.runtime_state is None:
            return False

        # The worker reports the end of a task with this lock held, so it cannot continue with
        # the next task while it is being killed. The timeout prevents blocking forever on a
        # lock held by a worker process that died in the meantime.
        lock = worker.runtime_state.get_lock()
        if not lock.acquire(timeout=1):
            return False
        try:
            task_pk = worker.runtime_state[0] or None
            max_runtime = worker.runtime_state[1] or None
            if task_pk != worker.task_pk:
                worker.task_pk = task_pk
                worker.task_started_at = now
                return False
            if task_pk is None or max_runtime is None:
                return False
            runtime = now - worker.task_started_at
            if runtime < max_runtime:
                return False

            worker.process.kill()
            worker.process.join()
        finally:
            lock.release()

        logger.error(
            f"Task {task_pk} on queue '{worker.queue}' exceeded its maximal runtime of "
            f"{max_runtime} seconds, killed worker process {worker.process.pid}",
        )
        self._mark_timed_out(task_pk, max_runtime, runtime)
        worker.process.close()
        worker.process = None
        worker.runtime_state = None
        worker.task_pk = worker.task_started_at = None
        return True

    @staticmethod
    def _mark_timed_out(task_pk, max_runtime, runtime):
        from django_future_tasks import utils
        from django_future_tasks.models import FutureTask

        try:
            FutureTask.objects.filter(
                pk=task_pk,
                status=FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
            ).update(
                status=FutureTask.FUTURE_TASK_STATUS_TIMEOUT,
                execution_time=runtime,
                result=_timeout_result(max_runtime),
                finished_at=utils.database_now(),
            )
        except Exception:
            logger.exception(f"Marking task {task_pk} as timed out failed")
        finally:
            db.connections.close_all()

    def check_workers(self):
        now = time.monotonic()
        for worker in self.workers:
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

            if self._kill_if_runtime_exceeded(worker, now):
                # Not a crash, so restart the worker right away.
                self._start(worker)

            if (
                worker.process is None
                and worker.restart_at is not None
                and now >= worker.restart_at
            ):
                self._start(worker)

    def _shutdown(self):
        alive = [
            worker
            for worker in self.workers
            if worker.process is not None and worker.process.is_alive()
        ]
        for worker in alive:
            try:
                worker.process.terminate()
            except ProcessLookupError:
                pass

        # The workers finish their running task first, which must still respect its maximal
        # runtime.
        while alive:
            now = time.monotonic()
            for worker in list(alive):
                if self._kill_if_runtime_exceeded(worker, now):
                    alive.remove(worker)
                    continue
                worker.process.join(timeout=0)
                if not worker.process.is_alive():
                    logger.info(
                        f"Worker process {worker.process.pid} for queue '{worker.queue}' "
                        f"stopped",
                    )
                    alive.remove(worker)
            if alive:
                time.sleep(min(self.tick, 0.1))

    def run(self):
        for worker in self.workers:
            self._start(worker)

        try:
            while self._running:
                time.sleep(self.tick)
                if self._running:
                    self.check_workers()
        finally:
            self._shutdown()
