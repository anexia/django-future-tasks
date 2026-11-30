"""
A `django.tasks` backend (Django 6.0+) storing the tasks as future tasks.

Tasks enqueued with it are processed by `process_future_tasks`, together with the tasks
handled by `future_task_signal` receivers.
"""

import logging
import uuid
from dataclasses import dataclass, fields, replace

from django.apps import apps
from django.core import checks
from django.db import router
from django.tasks import task_backends
from django.tasks.backends.base import BaseTaskBackend
from django.tasks.base import (
    Task,
    TaskContext,
    TaskError,
    TaskResult,
    TaskResultStatus,
)
from django.tasks.exceptions import InvalidTask, TaskResultDoesNotExist
from django.tasks.signals import task_enqueued, task_finished, task_started
from django.utils.json import normalize_json
from django.utils.module_loading import import_string

from django_future_tasks import utils
from django_future_tasks.exceptions import (
    TaskInterrupted,
    TaskTimeout,
    exception_class_path,
)

logger = logging.getLogger("process_future_tasks")

TYPE_MAX_LENGTH = 255


@dataclass(frozen=True, slots=True, kw_only=True)
class FutureTaskTask(Task):
    """A `django.tasks` task, which can additionally be limited to a maximal runtime."""

    # In seconds, `None` for no limit.
    max_runtime: int | None = None

    def using(self, *, max_runtime=None, **kwargs):
        # Explicit base class call: zero-argument `super()` does not work with `slots=True`.
        task = Task.using(self, **kwargs)
        if max_runtime is not None:
            task = replace(task, max_runtime=max_runtime)
        return task


class FutureTaskBackend(BaseTaskBackend):
    task_class = FutureTaskTask
    supports_defer = True
    supports_async_task = True
    supports_get_result = True
    supports_priority = True

    def validate_task(self, task):
        super().validate_task(task)

        max_runtime = getattr(task, "max_runtime", None)
        if max_runtime is not None and (
            int(max_runtime) != max_runtime or max_runtime < 1
        ):
            raise InvalidTask("max_runtime must be a positive whole number of seconds.")

        if len(task.module_path) > TYPE_MAX_LENGTH:
            raise InvalidTask(
                f"The module path of the task must not be longer than {TYPE_MAX_LENGTH} "
                f"characters.",
            )

    def enqueue(self, task, args, kwargs):
        from django_future_tasks.models import FutureTask

        self.validate_task(task)

        now = utils.database_now_value(using=router.db_for_write(FutureTask))
        future_task = FutureTask.objects.create(
            task_id=str(uuid.uuid4()),
            type=task.module_path,
            data={"args": normalize_json(args), "kwargs": normalize_json(kwargs)},
            eta=task.run_after or now,
            queue=task.queue_name,
            priority=task.priority,
            max_runtime=getattr(task, "max_runtime", None),
            backend=self.alias,
            enqueued_at=now,
        )

        task_result = task_result_from_future_task(future_task, task=task)
        task_enqueued.send(type(self), task_result=task_result)
        return task_result

    def get_result(self, result_id):
        from django_future_tasks.models import FutureTask

        try:
            future_task = FutureTask.objects.get(pk=int(result_id), backend=self.alias)
        except (FutureTask.DoesNotExist, ValueError, TypeError):
            raise TaskResultDoesNotExist(result_id) from None
        return task_result_from_future_task(future_task)

    def check(self, **kwargs):
        errors = list(super().check(**kwargs))
        if not apps.is_installed("django_future_tasks"):
            errors.append(
                checks.Error(
                    f"{type(self).__name__} requires 'django_future_tasks' in "
                    f"INSTALLED_APPS.",
                    id="django_future_tasks.E001",
                ),
            )
        return errors


def load_task(future_task):
    """Rebuild the `django.tasks` task, with the options it has been enqueued with."""
    try:
        task = import_string(future_task.type)
    except ImportError as exc:
        raise InvalidTask(f"Task {future_task.type!r} cannot be imported.") from exc
    if not isinstance(task, Task):
        raise InvalidTask(f"{future_task.type!r} is not a task.")

    changes = {
        "priority": future_task.priority,
        "queue_name": future_task.queue,
        "backend": future_task.backend,
        # The ETA is the enqueue time, if the task has been enqueued without `run_after`.
        "run_after": (
            future_task.eta
            if future_task.enqueued_at is None
            or future_task.eta > future_task.enqueued_at
            else None
        ),
    }
    if "max_runtime" in {field.name for field in fields(task)}:
        changes["max_runtime"] = future_task.max_runtime
    return replace(task, **changes)


_STATUSES = {
    "open": TaskResultStatus.READY,
    "in_progress": TaskResultStatus.RUNNING,
    "done": TaskResultStatus.SUCCESSFUL,
    "error": TaskResultStatus.FAILED,
    "interrupted": TaskResultStatus.FAILED,
    "timeout": TaskResultStatus.FAILED,
}

_DEFAULT_EXCEPTION_CLASSES = {
    "interrupted": exception_class_path(TaskInterrupted),
    "timeout": exception_class_path(TaskTimeout),
}


def _task_errors(future_task):
    result = future_task.result if isinstance(future_task.result, dict) else {}
    return [
        TaskError(
            exception_class_path=(
                result.get("exception_class")
                or _DEFAULT_EXCEPTION_CLASSES.get(future_task.status)
                or exception_class_path(Exception)
            ),
            traceback="".join(result.get("traceback") or [])
            or result.get("exception", ""),
        ),
    ]


def task_result_from_future_task(future_task, task=None):
    status = _STATUSES[future_task.status]
    data = future_task.data or {}
    task_result = TaskResult(
        task=task or load_task(future_task),
        id=str(future_task.pk),
        status=status,
        enqueued_at=future_task.enqueued_at,
        started_at=future_task.started_at,
        finished_at=future_task.finished_at,
        # Tasks are executed at most once, so the last attempt is the only one.
        last_attempted_at=future_task.started_at,
        args=data.get("args", []),
        kwargs=data.get("kwargs", {}),
        backend=future_task.backend,
        errors=_task_errors(future_task) if status == TaskResultStatus.FAILED else [],
        worker_ids=[future_task.worker] if future_task.worker else [],
    )
    if status == TaskResultStatus.SUCCESSFUL:
        object.__setattr__(task_result, "_return_value", future_task.result)
    return task_result


def execute_django_task(future_task):
    """Execute a task enqueued via `django.tasks` and return its (JSON) return value."""
    task_result = task_result_from_future_task(future_task)
    task = task_result.task
    task_started.send(type(task.get_backend()), task_result=task_result)

    if task.takes_context:
        return_value = task.call(
            TaskContext(task_result=task_result),
            *task_result.args,
            **task_result.kwargs,
        )
    else:
        return_value = task.call(*task_result.args, **task_result.kwargs)
    return normalize_json(return_value)


def send_task_finished(future_task):
    """Send `task_finished` for a processed task enqueued via `django.tasks`."""
    try:
        future_task.refresh_from_db(fields=["finished_at"])
        task_result = task_result_from_future_task(future_task)
    except InvalidTask:
        logger.warning(
            f"Not sending task_finished for task {future_task.pk}: {future_task.type!r} "
            f"cannot be loaded",
        )
        return
    task_finished.send(
        type(task_backends[future_task.backend]),
        task_result=task_result,
    )
