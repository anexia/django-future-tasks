import threading
import time
from collections import Counter
from datetime import timedelta
from timeit import default_timer
from unittest import mock, skipUnless

import time_machine
from django.db import connection, transaction
from django.db.models.functions import Now
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

# Import the runner module the same way TEST_RUNNER does: a second module instance (e.g.
# `tests.core.runner`) would be imported after the patch and hold the fake as "real" function.
from core.runner import fake_database_now, real_database_now
from django_future_tasks import utils
from django_future_tasks import worker as worker_module
from django_future_tasks.models import FutureTask, PeriodicFutureTask
from django_future_tasks.worker import (
    HEARTBEAT_TIMEOUT,
    LOST_TASK_RESULT,
    FutureTaskWorker,
    _HeartbeatThread,
)
from tests.core import settings
from tests.testapp.handlers import EXECUTION_MARKER_QUEUE
from tests.testapp.mixins import ProcessTasksCommandMixin
from tests.testapp.tests.test_future_tasks import _wait_for_task_status

NOW = "2025-01-01 12:00:00+0000"


def _create_task(task_id, **kwargs):
    kwargs.setdefault("eta", timezone.now() - timedelta(seconds=1))
    kwargs.setdefault("type", settings.FUTURE_TASK_TYPE_ONE)
    return FutureTask.objects.create(task_id=task_id, **kwargs)


class TestDatabaseNow(TestCase):
    """
    Tests of the real database clock. All other tests replace it by the local clock (see
    `tests.core.runner`), so they can use time_machine.
    """

    def test_database_now_is_mocked_in_tests(self):
        self.assertIs(utils.database_now, fake_database_now)

    @time_machine.travel(NOW, tick=False)
    def test_database_now_value_evaluates_mocked_database_now(self):
        self.assertEqual(utils.database_now_value(), timezone.now())

    def test_database_now_is_expression(self):
        self.assertIsInstance(real_database_now(), Now)

    def test_database_now_value(self):
        with mock.patch.object(utils, "database_now", real_database_now):
            now = utils.database_now_value()
        self.assertTrue(timezone.is_aware(now))
        self.assertLess(abs(timezone.now() - now), timedelta(seconds=5))

    @time_machine.travel("2100-01-01 00:00 +0000", tick=False)
    def test_database_now_value_ignores_local_clock(self):
        with mock.patch.object(utils, "database_now", real_database_now):
            self.assertLess(utils.database_now_value().year, 2100)

    def test_worker_needs_no_clock_query(self):
        """The worker evaluates the database clock within its queries."""
        _create_task("task")
        worker = FutureTaskWorker(queue="default")

        with (
            mock.patch.object(utils, "database_now", real_database_now),
            mock.patch.object(
                utils,
                "database_now_value",
                side_effect=AssertionError("separate clock query"),
            ),
            mock.patch("time.sleep"),
        ):
            worker.run(one_time_run=True)

        self.assertEqual(
            FutureTask.objects.get(task_id="task").status,
            FutureTask.FUTURE_TASK_STATUS_DONE,
        )

    def test_worker_uses_database_clock(self):
        task = _create_task("task", eta=timezone.now() + timedelta(hours=1))
        worker = FutureTaskWorker(queue="default")

        with (
            mock.patch.object(utils, "database_now", real_database_now),
            time_machine.travel("2100-01-01 00:00 +0000", tick=False),
        ):
            # Due according to the local clock, but not according to the database clock.
            self.assertIsNone(worker.claim_next_task())

            FutureTask.objects.filter(pk=task.pk).update(
                eta=real_database_now() - timedelta(seconds=1),
            )
            claimed = worker.claim_next_task()

        self.assertEqual(claimed.pk, task.pk)
        self.assertLess(claimed.heartbeat.year, 2100)

    def test_periodic_task_uses_database_clock(self):
        with (
            mock.patch.object(utils, "database_now", real_database_now),
            time_machine.travel("2100-01-01 00:00 +0000", tick=False),
        ):
            p_task = PeriodicFutureTask.objects.create(
                periodic_task_id="periodic task",
                type=settings.FUTURE_TASK_TYPE_ONE,
                cron_string="42 * * * *",
            )
        self.assertLess(p_task.last_task_creation.year, 2100)


class TestClaimTask(TestCase):
    @time_machine.travel(NOW, tick=False)
    def test_claim_sets_status_worker_and_heartbeat(self):
        task = _create_task("task")
        worker = FutureTaskWorker(queue="default")

        claimed = worker.claim_next_task()

        self.assertEqual(claimed.pk, task.pk)
        self.assertEqual(claimed.status, FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS)
        self.assertEqual(claimed.worker, worker.worker_id)
        self.assertEqual(claimed.heartbeat, timezone.now())

    @time_machine.travel(NOW, tick=False)
    def test_task_is_claimed_only_once(self):
        _create_task("task")
        worker_1 = FutureTaskWorker(queue="default")
        worker_2 = FutureTaskWorker(queue="default")

        self.assertIsNotNone(worker_1.claim_next_task())
        self.assertIsNone(worker_2.claim_next_task())
        self.assertIsNone(worker_1.claim_next_task())

    @time_machine.travel(NOW, tick=False)
    def test_task_stays_claimed_when_handler_saves_the_instance(self):
        """Receivers get the claimed instance and may save it, which must not reopen it."""
        _create_task("task")
        task = FutureTaskWorker(queue="default").claim_next_task()

        task.save()

        task.refresh_from_db()
        self.assertEqual(task.status, FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS)
        self.assertIsNone(FutureTaskWorker(queue="default").claim_next_task())

    @time_machine.travel(NOW, tick=False)
    def test_claim_in_eta_order(self):
        task_late = _create_task("task late", eta=timezone.now() - timedelta(seconds=1))
        task_early = _create_task(
            "task early",
            eta=timezone.now() - timedelta(seconds=2),
        )
        worker = FutureTaskWorker(queue="default")

        self.assertEqual(worker.claim_next_task().pk, task_early.pk)
        self.assertEqual(worker.claim_next_task().pk, task_late.pk)

    @time_machine.travel(NOW, tick=False)
    def test_lost_race_claims_next_task(self):
        """Another worker claims the selected task before the conditional update."""
        task_taken = _create_task("taken", eta=timezone.now() - timedelta(seconds=2))
        task_next = _create_task("next", eta=timezone.now() - timedelta(seconds=1))
        worker = FutureTaskWorker(queue="default")
        original_tasks_for_processing = worker.tasks_for_processing

        def tasks_for_processing(now):
            if not hasattr(tasks_for_processing, "called"):
                tasks_for_processing.called = True
                # The other worker wins the race: it claims the task right after this
                # worker has selected it as candidate (simulated by a stale candidate query).
                FutureTask.objects.filter(pk=task_taken.pk).update(
                    status=FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
                    worker="other-host:1",
                )
                return FutureTask.objects.filter(pk=task_taken.pk)
            return original_tasks_for_processing(now)

        with mock.patch.object(worker, "tasks_for_processing", tasks_for_processing):
            claimed = worker.claim_next_task()

        self.assertEqual(claimed.pk, task_next.pk)
        task_taken.refresh_from_db()
        self.assertEqual(task_taken.worker, "other-host:1")

    def test_task_is_claimed_when_due(self):
        with time_machine.travel(NOW, tick=False) as traveller:
            task = _create_task("task", eta=timezone.now() + timedelta(hours=1))
            worker = FutureTaskWorker(queue="default")
            self.assertIsNone(worker.claim_next_task())

            traveller.shift(timedelta(hours=1))
            self.assertEqual(worker.claim_next_task().pk, task.pk)


class TestRecoverLostTasks(TestCase):
    def _in_progress_task(self, task_id, queue="default"):
        return _create_task(
            task_id,
            queue=queue,
            status=FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
            worker="crashed-host:1",
            heartbeat=timezone.now(),
        )

    def test_lost_task_is_interrupted_and_does_not_block_queue(self):
        with time_machine.travel(NOW, tick=False) as traveller:
            lost_task = self._in_progress_task("lost")
            other_queue_task = self._in_progress_task("other queue", queue="queue1")
            traveller.shift(timedelta(seconds=10))
            alive_task = self._in_progress_task("alive")
            no_heartbeat_task = self._in_progress_task("no heartbeat")
            FutureTask.objects.filter(pk=no_heartbeat_task.pk).update(heartbeat=None)
            open_task = _create_task("open")

            # The heartbeat of `lost_task` is just too old, the one of `alive_task` not yet.
            traveller.shift(timedelta(seconds=HEARTBEAT_TIMEOUT - 9))
            with mock.patch("time.sleep"):
                FutureTaskWorker(queue="default").run(one_time_run=True)

        for task in (
            lost_task,
            alive_task,
            no_heartbeat_task,
            other_queue_task,
            open_task,
        ):
            task.refresh_from_db()
        # At-most-once: the lost task is not executed again, but marked as interrupted.
        self.assertEqual(lost_task.status, FutureTask.FUTURE_TASK_STATUS_INTERRUPTED)
        self.assertEqual(lost_task.result, LOST_TASK_RESULT)
        self.assertEqual(alive_task.status, FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS)
        # Tasks without heartbeat (claimed by an older version) are left alone.
        self.assertEqual(
            no_heartbeat_task.status,
            FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
        )
        self.assertEqual(
            other_queue_task.status,
            FutureTask.FUTURE_TASK_STATUS_IN_PROGRESS,
        )
        # The queue is not blocked.
        self.assertEqual(open_task.status, FutureTask.FUTURE_TASK_STATUS_DONE)


class TestHeartbeat(TransactionTestCase):
    def test_heartbeat_is_refreshed_while_processing(self):
        worker = FutureTaskWorker(queue="default")
        _create_task("task")
        task = worker.claim_next_task()
        old_heartbeat = timezone.now() - timedelta(seconds=30)
        FutureTask.objects.filter(pk=task.pk).update(heartbeat=old_heartbeat)
        task.refresh_from_db()
        worker.current_task_pk = task.pk

        with mock.patch.object(worker_module, "HEARTBEAT_INTERVAL", 0.1):
            heartbeat = _HeartbeatThread(worker)
            heartbeat.start()
            try:
                start_time = default_timer()
                while task.heartbeat == old_heartbeat:
                    self.assertLess(default_timer() - start_time, 5)
                    time.sleep(0.05)
                    task.refresh_from_db()
            finally:
                heartbeat.stop()
                heartbeat.join()

        self.assertGreater(task.heartbeat, old_heartbeat)


@skipUnless(
    connection.features.has_select_for_update_skip_locked,
    "SELECT ... FOR UPDATE SKIP LOCKED is not supported by the database",
)
class TestSkipLocked(TransactionTestCase):
    def test_locked_task_is_skipped(self):
        task_locked = _create_task("locked", eta=timezone.now() - timedelta(seconds=2))
        task_free = _create_task("free", eta=timezone.now() - timedelta(seconds=1))
        locked = threading.Event()
        release = threading.Event()

        def lock_task():
            try:
                with transaction.atomic():
                    FutureTask.objects.select_for_update().get(pk=task_locked.pk)
                    locked.set()
                    release.wait(10)
            finally:
                connection.close()

        thread = threading.Thread(target=lock_task)
        thread.start()
        try:
            self.assertTrue(locked.wait(10))
            # The locked task is skipped instead of blocking the worker.
            claimed = FutureTaskWorker(queue="default").claim_next_task()
            self.assertEqual(claimed.pk, task_free.pk)
        finally:
            release.set()
            thread.join()


class TestMultipleServers(ProcessTasksCommandMixin, TransactionTestCase):
    """
    Several independent process_future_tasks commands process the same queue. They run as
    separate processes, which use the real database clock.
    """

    command_count = 3
    task_count = 60

    def test_every_task_is_executed_exactly_once(self):
        eta = timezone.now() + timedelta(seconds=2)
        tasks = [
            _create_task(
                f"task {i}",
                eta=eta,
                type=settings.FUTURE_TASK_TYPE_EXECUTION_MARKER,
            )
            for i in range(self.task_count)
        ]

        for task in tasks:
            _wait_for_task_status(
                task,
                FutureTask.FUTURE_TASK_STATUS_DONE,
                timeout_seconds=30,
            )

        markers = FutureTask.objects.filter(queue=EXECUTION_MARKER_QUEUE)
        executions = Counter(marker.data["task_id"] for marker in markers)
        self.assertEqual(
            executions,
            Counter({task.task_id: 1 for task in tasks}),
        )
        # The tasks have been distributed among the workers of the commands.
        self.assertGreater(len({marker.data["pid"] for marker in markers}), 1)
