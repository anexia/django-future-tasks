import os
import time
import uuid
from datetime import timedelta
from sys import intern
from time import monotonic_ns

from django.dispatch import receiver
from django.utils import timezone

from django_future_tasks.handlers import future_task_signal
from tests.core import settings


@receiver(future_task_signal, sender=intern(settings.FUTURE_TASK_TYPE_ONE))
def my_task_function1(sender, instance, **kwargs):
    pass


@receiver(future_task_signal, sender=intern(settings.FUTURE_TASK_TYPE_TWO))
def my_task_function2(sender, instance, **kwargs):
    pass


@receiver(future_task_signal, sender=intern(settings.FUTURE_TASK_TYPE_ERROR))
def my_task_function_error(sender, instance, **kwargs):
    raise Exception("task error")


@receiver(future_task_signal, sender=intern(settings.FUTURE_TASK_TYPE_INTERRUPTION))
def my_task_function_interruption(sender, instance, **kwargs):
    time.sleep(10)


@receiver(future_task_signal, sender=intern(settings.FUTURE_TASK_TYPE_ETA_ORDERING))
def my_task_function_eta_ordering(sender, instance, **kwargs):
    instance.result = monotonic_ns()
    instance.save()


@receiver(future_task_signal, sender=intern(settings.FUTURE_TASK_TYPE_PID))
def my_task_function_pid(sender, instance, **kwargs):
    instance.result = {"pid": os.getpid()}
    instance.save()


EXECUTION_MARKER_QUEUE = "execution-markers"


@receiver(future_task_signal, sender=intern(settings.FUTURE_TASK_TYPE_EXECUTION_MARKER))
def my_task_function_execution_marker(sender, instance, **kwargs):
    """Record every single execution of the task as a (never processed) marker task."""
    # Imported here, as this module is imported before the models are ready.
    from django_future_tasks.models import FutureTask

    time.sleep(0.05)
    FutureTask.objects.create(
        task_id=f"marker {instance.task_id} {uuid.uuid4()}",
        eta=timezone.now() + timedelta(days=365),
        type=settings.FUTURE_TASK_TYPE_ONE,
        queue=EXECUTION_MARKER_QUEUE,
        data={"task_id": instance.task_id, "pid": os.getpid()},
    )
