from datetime import timedelta
from unittest import mock, skipUnless

import django
import time_machine
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from django_future_tasks.models import FutureTask
from django_future_tasks.worker import FutureTaskWorker
from tests.testapp.mixins import ProcessTasksCommandMixin
from tests.testapp.tests.test_future_tasks import _wait_for_task_status

try:
    from django.tasks import default_task_backend, task_backends
    from django.tasks.base import TaskResultStatus
    from django.tasks.exceptions import InvalidTask, TaskResultDoesNotExist
    from django.tasks.signals import task_enqueued, task_finished, task_started

    from django_future_tasks.backends import FutureTaskBackend
    from django_future_tasks.exceptions import (
        TaskInterrupted,
        TaskLost,
        TaskTimeout,
    )
    from tests.testapp import tasks

    HAS_DJANGO_TASKS = True
except ImportError:
    HAS_DJANGO_TASKS = False

requires_django_tasks = skipUnless(
    HAS_DJANGO_TASKS,
    "django.tasks requires Django 6.0+",
)

NOW = "2025-01-01 12:00:00+0000"


def _process(queue="default"):
    with mock.patch("time.sleep"):
        FutureTaskWorker(queue=queue).run(one_time_run=True)


@requires_django_tasks
class TestEnqueue(TestCase):
    @time_machine.travel(NOW, tick=False)
    def test_enqueue_creates_future_task(self):
        result = tasks.add.enqueue(1, b=2)

        future_task = FutureTask.objects.get(pk=result.id)
        self.assertEqual(future_task.type, "tests.testapp.tasks.add")
        self.assertEqual(future_task.data, {"args": [1], "kwargs": {"b": 2}})
        self.assertEqual(future_task.eta, timezone.now())
        self.assertEqual(future_task.enqueued_at, timezone.now())
        self.assertEqual(future_task.queue, "default")
        self.assertEqual(future_task.priority, 0)
        self.assertEqual(future_task.backend, "default")
        self.assertIsNone(future_task.max_runtime)
        self.assertEqual(future_task.status, FutureTask.FUTURE_TASK_STATUS_OPEN)

        self.assertIsInstance(task_backends["default"], FutureTaskBackend)
        self.assertEqual(result.status, TaskResultStatus.READY)
        self.assertEqual(result.args, [1])
        self.assertEqual(result.kwargs, {"b": 2})
        self.assertEqual(result.enqueued_at, timezone.now())
        self.assertIsNone(result.task.run_after)

    @time_machine.travel(NOW, tick=False)
    def test_enqueue_with_options(self):
        run_after = timezone.now() + timedelta(hours=1)
        result = tasks.add.using(
            run_after=run_after,
            priority=10,
            queue_name="queue1",
            max_runtime=60,
        ).enqueue(1, 2)

        future_task = FutureTask.objects.get(pk=result.id)
        self.assertEqual(future_task.eta, run_after)
        self.assertEqual(future_task.priority, 10)
        self.assertEqual(future_task.queue, "queue1")
        self.assertEqual(future_task.max_runtime, 60)

        result = default_task_backend.get_result(result.id)
        self.assertEqual(result.task.run_after, run_after)
        self.assertEqual(result.task.priority, 10)
        self.assertEqual(result.task.queue_name, "queue1")
        self.assertEqual(result.task.max_runtime, 60)

    def test_max_runtime_from_using(self):
        result = tasks.sleep.enqueue(0)
        self.assertEqual(FutureTask.objects.get(pk=result.id).max_runtime, 1)

    @skipUnless(django.VERSION >= (6, 1), "@task options require Django 6.1+")
    def test_max_runtime_from_decorator(self):
        result = tasks.sleep_decorated.enqueue(0)
        self.assertEqual(FutureTask.objects.get(pk=result.id).max_runtime, 2)

    def test_invalid_tasks(self):
        with self.assertRaisesMessage(InvalidTask, "Queue 'unknown' is not valid"):
            tasks.add.using(queue_name="unknown")
        with self.assertRaisesMessage(InvalidTask, "max_runtime must be a positive"):
            tasks.add.using(max_runtime=0)

    def test_enqueued_signal(self):
        received = []
        receiver = lambda sender, task_result, **kwargs: received.append(  # noqa: E731
            (sender, task_result.id),
        )
        task_enqueued.connect(receiver)
        try:
            result = tasks.add.enqueue(1, 2)
        finally:
            task_enqueued.disconnect(receiver)
        self.assertEqual(received, [(FutureTaskBackend, result.id)])


@requires_django_tasks
class TestGetResult(TestCase):
    def test_unknown_result(self):
        for result_id in ("4711", "not a number"):
            with self.assertRaises(TaskResultDoesNotExist):
                default_task_backend.get_result(result_id)

    def test_signal_based_tasks_are_not_results(self):
        future_task = FutureTask.objects.create(
            task_id="task",
            eta=timezone.now(),
            type="task_one",
        )
        with self.assertRaises(TaskResultDoesNotExist):
            default_task_backend.get_result(str(future_task.pk))

    def test_failed_statuses(self):
        cases = [
            (FutureTask.FUTURE_TASK_STATUS_TIMEOUT, None, TaskTimeout),
            (FutureTask.FUTURE_TASK_STATUS_INTERRUPTED, None, TaskInterrupted),
            (
                FutureTask.FUTURE_TASK_STATUS_INTERRUPTED,
                {"exception_class": "django_future_tasks.exceptions.TaskLost"},
                TaskLost,
            ),
            # Error results stored before the exception class has been recorded.
            (FutureTask.FUTURE_TASK_STATUS_ERROR, {"exception": "..."}, Exception),
        ]
        for status, stored_result, exception_class in cases:
            with self.subTest(status=status, result=stored_result):
                result = tasks.add.enqueue(1, 2)
                FutureTask.objects.filter(pk=result.id).update(
                    status=status,
                    result=stored_result,
                )
                result.refresh()
                self.assertEqual(result.status, TaskResultStatus.FAILED)
                self.assertIs(result.errors[0].exception_class, exception_class)


@requires_django_tasks
class TestProcessDjangoTasks(TestCase):
    def test_successful_task(self):
        result = tasks.add.enqueue(1, 2)
        _process()
        result.refresh()

        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertEqual(result.return_value, 3)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.attempts, 1)
        self.assertIsNotNone(result.started_at)
        self.assertIsNotNone(result.finished_at)
        self.assertEqual(result.last_attempted_at, result.started_at)
        self.assertLessEqual(result.started_at, result.finished_at)

    def test_failed_task(self):
        result = tasks.fail.enqueue("failure message")
        _process()
        result.refresh()

        self.assertEqual(result.status, TaskResultStatus.FAILED)
        self.assertIs(result.errors[0].exception_class, ValueError)
        self.assertIn("failure message", result.errors[0].traceback)
        with self.assertRaises(ValueError):
            result.return_value  # noqa: B018

    def test_task_with_context(self):
        result = tasks.with_context.enqueue("value")
        _process()
        result.refresh()
        self.assertEqual(
            result.return_value,
            {"id": result.id, "attempt": 1, "value": "value"},
        )

    def test_async_task(self):
        result = tasks.async_add.enqueue(2, 3)
        _process()
        result.refresh()
        self.assertEqual(result.return_value, 5)

    def test_not_serializable_return_value(self):
        result = tasks.not_serializable.enqueue()
        _process()
        result.refresh()
        self.assertEqual(result.status, TaskResultStatus.FAILED)
        self.assertIs(result.errors[0].exception_class, TypeError)

    def test_task_which_cannot_be_loaded(self):
        result = tasks.add.enqueue(1, 2)
        FutureTask.objects.filter(pk=result.id).update(
            type="tests.testapp.tasks.not_a_task",
        )
        _process()
        future_task = FutureTask.objects.get(pk=result.id)
        self.assertEqual(future_task.status, FutureTask.FUTURE_TASK_STATUS_ERROR)
        self.assertEqual(
            future_task.result["exception_class"],
            "django.tasks.exceptions.InvalidTask",
        )

    def test_started_and_finished_signals(self):
        received = []

        def receiver(signal_name):
            def receive(sender, task_result, **kwargs):
                received.append((signal_name, sender, task_result.status))

            return receive

        started = receiver("started")
        finished = receiver("finished")
        task_started.connect(started)
        task_finished.connect(finished)
        try:
            tasks.add.enqueue(1, 2)
            _process()
        finally:
            task_started.disconnect(started)
            task_finished.disconnect(finished)

        self.assertEqual(
            received,
            [
                ("started", FutureTaskBackend, TaskResultStatus.RUNNING),
                ("finished", FutureTaskBackend, TaskResultStatus.SUCCESSFUL),
            ],
        )

    def test_higher_priority_first(self):
        with time_machine.travel(NOW, tick=False):
            low = tasks.add.using(priority=-10).enqueue(1, 1)
            normal = tasks.add.enqueue(1, 2)
            high = tasks.add.using(priority=10).enqueue(1, 3)

        worker = FutureTaskWorker(queue="default")
        claimed = [worker.claim_next_task().pk for _ in range(3)]
        self.assertEqual(claimed, [int(high.id), int(normal.id), int(low.id)])

    def test_signal_based_tasks_still_work(self):
        future_task = FutureTask.objects.create(
            task_id="task",
            eta=timezone.now(),
            type="task_pid",
        )
        result = tasks.add.enqueue(1, 2)
        _process()

        future_task.refresh_from_db()
        result.refresh()
        self.assertEqual(future_task.status, FutureTask.FUTURE_TASK_STATUS_DONE)
        self.assertIn("pid", future_task.result)
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)


@requires_django_tasks
class TestProcessDjangoTasksCommand(ProcessTasksCommandMixin, TransactionTestCase):
    command_args = ["--queues=default,queue1"]

    def test_processed_by_worker_process_of_queue(self):
        result = tasks.pid.using(queue_name="queue1").enqueue()
        _wait_for_task_status(
            FutureTask.objects.get(pk=result.id),
            FutureTask.FUTURE_TASK_STATUS_DONE,
        )
        result.refresh()
        self.assertEqual(result.status, TaskResultStatus.SUCCESSFUL)
        self.assertNotIn(result.return_value, (self.process.pid,))

    def test_max_runtime(self):
        result = tasks.sleep.enqueue(10)
        _wait_for_task_status(
            FutureTask.objects.get(pk=result.id),
            FutureTask.FUTURE_TASK_STATUS_TIMEOUT,
        )
        result.refresh()
        self.assertEqual(result.status, TaskResultStatus.FAILED)
        self.assertIs(result.errors[0].exception_class, TaskTimeout)


class TestAdminTypeChoices(TestCase):
    def test_current_type_is_a_choice(self):
        from django_future_tasks.admin import FutureTaskAdminForm

        future_task = FutureTask.objects.create(
            task_id="task",
            eta=timezone.now(),
            type="myapp.tasks.some_task",
        )
        choices = dict(
            FutureTaskAdminForm(instance=future_task).fields["type"].widget.choices,
        )
        self.assertIn("myapp.tasks.some_task", choices)
        self.assertIn("task_one", choices)

        choices = dict(FutureTaskAdminForm().fields["type"].widget.choices)
        self.assertNotIn("myapp.tasks.some_task", choices)
