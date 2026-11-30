from unittest import mock

from django.db.models import DateTimeField, Value
from django.test.runner import DiscoverRunner
from django.utils import timezone

from django_future_tasks import utils

real_database_now = utils.database_now


def fake_database_now():
    # An expression, like the real `database_now`.
    return Value(timezone.now(), output_field=DateTimeField())


class FutureTasksTestRunner(DiscoverRunner):
    """
    Replaces the database clock by the local clock during the tests, so time_machine can be
    used. Note: commands started as separate processes still use the database clock.
    """

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        self._database_now_patcher = mock.patch.object(
            utils,
            "database_now",
            fake_database_now,
        )
        self._database_now_patcher.start()

    def teardown_test_environment(self, **kwargs):
        self._database_now_patcher.stop()
        super().teardown_test_environment(**kwargs)
