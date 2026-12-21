import os
import signal
from timeit import default_timer

import time_machine
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from django_future_tasks import supervisor
from django_future_tasks.management.commands.populate_periodic_future_tasks import (
    Command as PopulatePeriodicTasksCommand,
)
from django_future_tasks.management.commands.process_future_tasks import (
    parse_queues,
)
from django_future_tasks.models import DEFAULT_QUEUE, FutureTask, PeriodicFutureTask
from tests.core import settings
from tests.testapp.mixins import ProcessTasksCommandMixin
from tests.testapp.tests.test_future_tasks import (
    WaitForTaskStatusTimeout,
    _wait_for_task_status,
)


def _create_task(task_id, queue=None, **kwargs):
    kwargs.setdefault("eta", timezone.now())
    kwargs.setdefault("type", settings.FUTURE_TASK_TYPE_PID)
    if queue is not None:
        kwargs["queue"] = queue
    return FutureTask.objects.create(task_id=task_id, **kwargs)


class TestQueueDefaults(TestCase):
    def test_future_task_default_queue(self):
        task = _create_task("task")
        self.assertEqual(task.queue, DEFAULT_QUEUE)
        self.assertEqual(DEFAULT_QUEUE, "default")

    def test_periodic_future_task_default_queue(self):
        p_task = PeriodicFutureTask.objects.create(
            periodic_task_id="periodic task",
            type=settings.FUTURE_TASK_TYPE_ONE,
            cron_string="42 * * * *",
        )
        self.assertEqual(p_task.queue, DEFAULT_QUEUE)


class TestParseQueues(SimpleTestCase):
    def test_parse_queues(self):
        self.assertEqual(parse_queues("default"), ["default"])
        self.assertEqual(
            parse_queues(" default, queue1,,queue2 ,queue1"),
            ["default", "queue1", "queue2"],
        )

    def test_parse_queues_empty(self):
        with self.assertRaises(CommandError):
            parse_queues(" , ")

    def test_parse_queues_too_long(self):
        with self.assertRaises(CommandError):
            parse_queues("q" * 256)


class TestPeriodicFutureTaskQueue(TransactionTestCase):
    @time_machine.travel("2025-01-01 12:00:00+0000", tick=False)
    def test_populate_uses_queue_of_periodic_task(self):
        p_task_default = PeriodicFutureTask.objects.create(
            periodic_task_id="default queue",
            type=settings.FUTURE_TASK_TYPE_ONE,
            cron_string="0 * * * *",
        )
        p_task_queue1 = PeriodicFutureTask.objects.create(
            periodic_task_id="queue1",
            type=settings.FUTURE_TASK_TYPE_ONE,
            cron_string="0 * * * *",
            queue="queue1",
        )

        command = PopulatePeriodicTasksCommand()
        command.tick = 0
        command.handle_tick()

        task_default = FutureTask.objects.get(periodic_parent_task=p_task_default)
        self.assertEqual(task_default.queue, DEFAULT_QUEUE)
        task_queue1 = FutureTask.objects.get(periodic_parent_task=p_task_queue1)
        self.assertEqual(task_queue1.queue, "queue1")


class TestOnetimeRunQueues(TestCase):
    def test_onetimerun_processes_default_queue_only(self):
        task_default = _create_task("task default", type=settings.FUTURE_TASK_TYPE_ONE)
        task_queue1 = _create_task(
            "task queue1",
            queue="queue1",
            type=settings.FUTURE_TASK_TYPE_ONE,
        )
        call_command("process_future_tasks", onetimerun=True)
        task_default.refresh_from_db()
        task_queue1.refresh_from_db()
        self.assertEqual(task_default.status, FutureTask.FUTURE_TASK_STATUS_DONE)
        self.assertEqual(task_queue1.status, FutureTask.FUTURE_TASK_STATUS_OPEN)

    def test_onetimerun_processes_given_queues(self):
        task_default = _create_task("task default", type=settings.FUTURE_TASK_TYPE_ONE)
        task_queue1 = _create_task(
            "task queue1",
            queue="queue1",
            type=settings.FUTURE_TASK_TYPE_ONE,
        )
        task_queue2 = _create_task(
            "task queue2",
            queue="queue2",
            type=settings.FUTURE_TASK_TYPE_ONE,
        )
        call_command("process_future_tasks", onetimerun=True, queues="queue1,queue2")
        task_default.refresh_from_db()
        task_queue1.refresh_from_db()
        task_queue2.refresh_from_db()
        self.assertEqual(task_default.status, FutureTask.FUTURE_TASK_STATUS_OPEN)
        self.assertEqual(task_queue1.status, FutureTask.FUTURE_TASK_STATUS_DONE)
        self.assertEqual(task_queue2.status, FutureTask.FUTURE_TASK_STATUS_DONE)


class TestProcessMultipleQueues(ProcessTasksCommandMixin, TransactionTestCase):
    command_args = ["--queues=default,queue1"]

    def test_one_worker_process_per_queue(self):
        task_default = _create_task("task default")
        task_queue1 = _create_task("task queue1", queue="queue1")
        _wait_for_task_status(task_default, FutureTask.FUTURE_TASK_STATUS_DONE)
        _wait_for_task_status(task_queue1, FutureTask.FUTURE_TASK_STATUS_DONE)

        pid_default = task_default.result["pid"]
        pid_queue1 = task_queue1.result["pid"]
        self.assertNotEqual(pid_default, pid_queue1)
        self.assertNotIn(self.process.pid, (pid_default, pid_queue1))
        self.assertNotIn(os.getpid(), (pid_default, pid_queue1))

        task_default_2 = _create_task("task default 2")
        _wait_for_task_status(task_default_2, FutureTask.FUTURE_TASK_STATUS_DONE)
        self.assertEqual(task_default_2.result["pid"], pid_default)

    def test_unknown_queue_is_not_processed(self):
        task_default = _create_task("task default")
        task_queue2 = _create_task("task queue2", queue="queue2")
        _wait_for_task_status(task_default, FutureTask.FUTURE_TASK_STATUS_DONE)
        with self.assertRaises(WaitForTaskStatusTimeout):
            _wait_for_task_status(
                task_queue2,
                FutureTask.FUTURE_TASK_STATUS_DONE,
                timeout_seconds=3,
            )
        task_queue2.refresh_from_db()
        self.assertEqual(task_queue2.status, FutureTask.FUTURE_TASK_STATUS_OPEN)

    def test_long_running_task_does_not_block_other_queue(self):
        blocking_task = _create_task(
            "blocking task",
            type=settings.FUTURE_TASK_TYPE_INTERRUPTION,
        )
        _wait_for_task_status(blocking_task, FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS)

        task_queue1 = _create_task("task queue1", queue="queue1")
        _wait_for_task_status(task_queue1, FutureTask.FUTURE_TASK_STATUS_DONE)

        blocking_task.refresh_from_db()
        self.assertEqual(
            blocking_task.status,
            FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
        )

        # Do not leave a busy worker behind for the next test.
        _wait_for_task_status(
            blocking_task,
            FutureTask.FUTURE_TASK_STATUS_DONE,
            timeout_seconds=15,
        )


class TestWorkersOption(SimpleTestCase):
    def test_workers_must_be_positive(self):
        for workers in (0, -1):
            with self.subTest(workers=workers), self.assertRaises(CommandError):
                call_command("process_future_tasks", workers=workers, onetimerun=True)

    def test_supervisor_has_one_worker_per_queue_by_default(self):
        workers = supervisor.WorkerSupervisor(queues=["default", "queue1"]).workers
        self.assertEqual([worker.queue for worker in workers], ["default", "queue1"])

    def test_supervisor_has_given_number_of_workers_per_queue(self):
        workers = supervisor.WorkerSupervisor(
            queues=["default", "queue1"],
            workers_per_queue=2,
        ).workers
        self.assertEqual(
            [worker.queue for worker in workers],
            ["default", "default", "queue1", "queue1"],
        )


class TestSeveralWorkersPerQueue(ProcessTasksCommandMixin, TransactionTestCase):
    command_args = ["--workers=2"]

    def test_tasks_of_a_queue_are_processed_in_parallel(self):
        # Both sleep for 10 seconds.
        tasks = [
            _create_task(f"long task {i}", type=settings.FUTURE_TASK_TYPE_INTERRUPTION)
            for i in range(2)
        ]
        for task in tasks:
            _wait_for_task_status(task, FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS)

        # Still running, so the second task did not wait for the first one.
        for task in tasks:
            task.refresh_from_db()
            self.assertEqual(task.status, FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS)
        self.assertNotEqual(tasks[0].worker, tasks[1].worker)

        # Do not leave busy workers behind for the next test.
        for task in tasks:
            _wait_for_task_status(
                task,
                FutureTask.FUTURE_TASK_STATUS_DONE,
                timeout_seconds=15,
            )

    def test_exceeded_max_runtime_does_not_affect_other_worker(self):
        # Both sleep for 10 seconds.
        limited_task = _create_task(
            "limited task",
            type=settings.FUTURE_TASK_TYPE_INTERRUPTION,
            max_runtime=2,
        )
        unlimited_task = _create_task(
            "unlimited task",
            type=settings.FUTURE_TASK_TYPE_INTERRUPTION,
        )
        _wait_for_task_status(limited_task, FutureTask.FUTURE_TASK_STATUS_TIMEOUT)
        _wait_for_task_status(
            unlimited_task,
            FutureTask.FUTURE_TASK_STATUS_DONE,
            timeout_seconds=15,
        )


class TestWorkerRestart(ProcessTasksCommandMixin, TransactionTestCase):
    command_args = ["--queues=default,queue1"]

    def test_default_cooldown(self):
        self.assertEqual(supervisor.WORKER_RESTART_COOLDOWN, 10)

    def test_crashed_worker_is_restarted_after_cooldown(self):
        task_default = _create_task("task default")
        task_queue1 = _create_task("task queue1", queue="queue1")
        _wait_for_task_status(task_default, FutureTask.FUTURE_TASK_STATUS_DONE)
        _wait_for_task_status(task_queue1, FutureTask.FUTURE_TASK_STATUS_DONE)
        pid_default = task_default.result["pid"]
        pid_queue1 = task_queue1.result["pid"]

        # Simulate a crash of the worker process of the default queue.
        os.kill(pid_default, signal.SIGKILL)
        killed_at = default_timer()

        task_after_crash = _create_task("task after crash")
        _wait_for_task_status(
            task_after_crash,
            FutureTask.FUTURE_TASK_STATUS_DONE,
            timeout_seconds=supervisor.WORKER_RESTART_COOLDOWN + 10,
        )
        processed_after = default_timer() - killed_at

        self.assertNotEqual(task_after_crash.result["pid"], pid_default)
        self.assertGreaterEqual(processed_after, supervisor.WORKER_RESTART_COOLDOWN)
        self.assertEqual(self.process.poll(), None)

        task_queue1_2 = _create_task("task queue1 2", queue="queue1")
        _wait_for_task_status(task_queue1_2, FutureTask.FUTURE_TASK_STATUS_DONE)
        self.assertEqual(task_queue1_2.result["pid"], pid_queue1)
