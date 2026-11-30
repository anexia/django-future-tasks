"""Tasks for `django.tasks` (Django 6.0+ only)."""

import os
import time

import django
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


@task
def sleep(seconds):
    time.sleep(seconds)


# `.using(max_runtime=...)` works with all Django versions supporting `django.tasks`.
sleep = sleep.using(max_runtime=1)


if django.VERSION >= (6, 1):
    # Additional options in the `@task` decorator require Django 6.1+.
    @task(max_runtime=2)
    def sleep_decorated(seconds):
        time.sleep(seconds)


@task
def not_serializable():
    return object()


def not_a_task():
    pass
