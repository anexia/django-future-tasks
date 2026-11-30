"""Tasks for `django.tasks` (Django 6.0+ only)."""

import os
import time

from django.tasks import task


@task
def add(a, b):
    return a + b


@task
def fail(message):
    raise ValueError(message)


@task(takes_context=True)
def with_context(context, value):
    return {
        "id": context.task_result.id,
        "attempt": context.attempt,
        "value": value,
    }


@task
async def async_add(a, b):
    return a + b


@task
def pid():
    return os.getpid()


@task(max_runtime=1)
def sleep(seconds):
    time.sleep(seconds)


@task
def not_serializable():
    return object()


def not_a_task():
    pass
