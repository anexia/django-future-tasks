from timeit import default_timer

import time_machine
from django.core.exceptions import ValidationError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from django_future_tasks.management.commands.populate_periodic_future_tasks import (
    Command as PopulatePeriodicTasksCommand,
)
from django_future_tasks.models import FutureTask, PeriodicFutureTask
from tests.core import settings
from tests.testapp.mixins import ProcessTasksCommandMixin
from tests.testapp.tests.test_future_tasks import _wait_for_task_status


def _create_task(task_id, **kwargs):
    kwargs.setdefault("eta", timezone.now())
    kwargs.setdefault("type", settings.FUTURE_TASK_TYPE_PID)
    return FutureTask.objects.create(task_id=task_id, **kwargs)


class TestMaxRuntimeField(TestCase):
    def test_no_limit_by_default(self):
        self.assertIsNone(_create_task("task").max_runtime)

    def test_max_runtime_must_be_positive(self):
        task = _create_task("task", max_runtime=0)
        with self.assertRaises(ValidationError):
            task.full_clean()

    @time_machine.travel("2025-01-01 12:00:00+0000", tick=False)
    def test_periodic_task_passes_max_runtime(self):
        p_task = PeriodicFutureTask.objects.create(
            periodic_task_id="periodic task",
            type=settings.FUTURE_TASK_TYPE_ONE,
            cron_string="0 * * * *",
            max_runtime=600,
        )
        command = PopulatePeriodicTasksCommand()
        command.tick = 0
        command.handle_tick()

        task = FutureTask.objects.get(periodic_parent_task=p_task)
        self.assertEqual(task.max_runtime, 600)


class TestMaxRuntime(ProcessTasksCommandMixin, TransactionTestCase):
    command_args = ["--queues=default,queue1"]

    def test_task_is_killed_after_max_runtime(self):
        pid_task = _create_task("pid task")
        queue1_task = _create_task("queue1 task", queue="queue1")
        _wait_for_task_status(pid_task, FutureTask.FUTURE_TASK_STATUS_DONE)
        _wait_for_task_status(queue1_task, FutureTask.FUTURE_TASK_STATUS_DONE)

        # Sleeps for 10 seconds.
        task = _create_task(
            "long task",
            type=settings.FUTURE_TASK_TYPE_INTERRUPTION,
            max_runtime=2,
        )
        _wait_for_task_status(task, FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS)
        started = default_timer()
        _wait_for_task_status(task, FutureTask.FUTURE_TASK_STATUS_TIMEOUT)
        killed_after = default_timer() - started

        self.assertGreaterEqual(task.execution_time, 2)
        self.assertLess(killed_after, 5)
        self.assertIn("maximal runtime of 2 seconds", task.result["exception"])

        # The worker is restarted right away (no crash cool-down) and processes the queue.
        next_task = _create_task("next task")
        _wait_for_task_status(next_task, FutureTask.FUTURE_TASK_STATUS_DONE)
        self.assertLess(default_timer() - started, 8)
        self.assertNotEqual(next_task.result["pid"], pid_task.result["pid"])

        # The worker of the other queue is not affected.
        queue1_task_2 = _create_task("queue1 task 2", queue="queue1")
        _wait_for_task_status(queue1_task_2, FutureTask.FUTURE_TASK_STATUS_DONE)
        self.assertEqual(queue1_task_2.result["pid"], queue1_task.result["pid"])

    def test_task_within_max_runtime_is_not_killed(self):
        first_task = _create_task("first task", max_runtime=30)
        _wait_for_task_status(first_task, FutureTask.FUTURE_TASK_STATUS_DONE)

        second_task = _create_task("second task", max_runtime=30)
        _wait_for_task_status(second_task, FutureTask.FUTURE_TASK_STATUS_DONE)
        # Processed by the same worker process.
        self.assertEqual(second_task.result["pid"], first_task.result["pid"])


class TestMaxRuntimeOnShutdown(ProcessTasksCommandMixin, TransactionTestCase):
    def test_max_runtime_is_enforced_on_shutdown(self):
        # Sleeps for 10 seconds.
        task = _create_task(
            "long task",
            type=settings.FUTURE_TASK_TYPE_INTERRUPTION,
            max_runtime=3,
        )
        _wait_for_task_status(task, FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS)

        started = default_timer()
        self.stop_processes()
        self.assertLess(default_timer() - started, 7)

        # The worker marked the task as interrupted when it got terminated.
        task.refresh_from_db()
        self.assertEqual(task.status, FutureTask.FUTURE_TASK_STATUS_INTERRUPTED)
