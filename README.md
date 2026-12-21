# Django Future Tasks

[![PyPI version](https://img.shields.io/pypi/v/django-future-tasks.svg)](https://pypi.org/project/django-future-tasks/)
[![Run linter and tests](https://github.com/anexia/django-future-tasks/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/anexia/django-future-tasks/actions/workflows/test.yml)
[![Codecov](https://img.shields.io/codecov/c/gh/anexia/django-future-tasks)](https://codecov.io/gh/anexia/django-future-tasks)

A library to create periodic, cron-like tasks or single tasks with a specified execution/start time and schedule it to run in the future.

## Installation

1. Install using pip:

```sh
pip install django-future-tasks
```

2. Add the library to your INSTALLED_APPS list.

```python
INSTALLED_APPS = [
    ...
    'django_future_tasks',
    ...
]
```

4. Configure the task types in your `settings.py` according to your needs:

```python
# within settings.py

FUTURE_TASK_TYPE_ONE = "task_one"
FUTURE_TASK_TYPE_TWO = "task_two"

FUTURE_TASK_TYPES = (
    (FUTURE_TASK_TYPE_ONE, _("Task 1")),
    (FUTURE_TASK_TYPE_TWO, _("Task 2")),
)
```

## Usage

To receive a signal, register a receiver function using the signal `future_task_signal` and the task type as sender.
The `instance` is the FutureTask object.

```python
@receiver(future_task_signal, sender=intern(settings.FUTURE_TASK_TYPE_ONE))
def my_function(sender, instance, **kwargs):
    # do something
```

### Structuring tasks as classes

In larger projects it helps to bundle everything belonging to a task type in one class: how the task is scheduled,
how it is rebuilt from the stored data and what it does. A base class connects every task class to the signal
automatically, so a task cannot be written without being wired up.

Define the task types as `TextChoices` in a module that does not import any models, so `settings.py` can import it:

```python
# myapp/task_types.py
from django.db.models import TextChoices
from django.utils.translation import gettext_lazy as _


class FutureTaskType(TextChoices):
    SEND_WELCOME_EMAIL = "SEND_WELCOME_EMAIL", _("Send welcome email")
```

```python
# settings.py
from myapp.task_types import FutureTaskType

FUTURE_TASK_TYPES = FutureTaskType.choices
```

The base class:

```python
# myapp/tasks.py
from abc import ABC, abstractmethod
from sys import intern

from django_future_tasks.handlers import future_task_signal
from django_future_tasks.models import FutureTask

from myapp.task_types import FutureTaskType


class Task(ABC):
    future_task_type: FutureTaskType

    def __init_subclass__(cls, **kwargs):
        """Connect every task class that declares a task type to the signal."""
        super().__init_subclass__(**kwargs)
        future_task_type = getattr(cls, "future_task_type", None)
        if future_task_type is None:
            return
        # `intern`: the signal matches senders by identity, and the worker sends the type it read from
        # the database. `weak=False`: the connection lives as long as the process.
        future_task_signal.connect(
            cls._receive,
            sender=intern(future_task_type.value),
            weak=False,
        )

    @classmethod
    def _receive(cls, sender, instance, **kwargs):
        result = cls.from_future_task(instance).process()
        if result is not None:
            # Saved by the worker together with the task's status.
            instance.result = result

    @abstractmethod
    def spawn(self) -> FutureTask:
        """Store the task as a future task for a worker to pick up."""

    @classmethod
    @abstractmethod
    def from_future_task(cls, instance: FutureTask) -> "Task":
        """Rebuild the task from the data `spawn` stored on the future task."""

    @abstractmethod
    def process(self) -> dict | None:
        """Do the work. A returned (JSON serializable) value is stored as the task's result."""
```

A concrete task:

```python
# myapp/tasks.py (continued)
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.utils import timezone


class SendWelcomeEmail(Task):
    future_task_type = FutureTaskType.SEND_WELCOME_EMAIL

    def __init__(self, user):
        self.user = user

    def spawn(self) -> FutureTask:
        eta = timezone.now()
        return FutureTask.objects.create(
            task_id=f"Send welcome email to user {self.user.pk} at {eta.isoformat()}",
            eta=eta,
            data={"user_pk": self.user.pk},
            type=self.future_task_type,
        )

    @classmethod
    def from_future_task(cls, instance: FutureTask) -> "SendWelcomeEmail":
        return cls(get_user_model().objects.get(pk=instance.data["user_pk"]))

    def process(self) -> dict:
        sent = send_mail(
            subject="Welcome!",
            message=f"Hello {self.user.get_username()}, welcome on board.",
            from_email=None,
            recipient_list=[self.user.email],
        )
        return {"sent": sent}
```

Schedule it anywhere in the business logic:

```python
SendWelcomeEmail(user).spawn()
```

Some notes on this pattern:

* The module containing the task classes must be imported on startup, e.g. in your app config's `ready()`.
  A class that is never imported is never connected, and its tasks are silently marked as done without doing
  anything.
* Store only identifiers (e.g. primary keys) in `data` and load the objects in `from_future_task`, so the task
  works with the current state when it runs. If loading or processing fails, the exception is recorded on the
  task, which gets the status `error`.
* `task_id` must be unique. `spawn` can also set the other fields of a future task, like `eta`, `queue` or
  `max_runtime`.

**Command for starting the future task processing**
```bash
python manage.py process_future_tasks
```

### Django's task framework (`django.tasks`)

Since Django 6.0, Django has a built-in API for defining and enqueuing tasks, but no backend which stores and
processes them in the background. django-future-tasks provides one: tasks enqueued with it are stored as future
tasks and processed by `process_future_tasks`, with all features described here (queues, maximal runtime, running on
multiple servers).

```python
# settings.py
TASKS = {
    "default": {
        "BACKEND": "django_future_tasks.backends.FutureTaskBackend",
        # Queues tasks may be enqueued on, process them with `process_future_tasks --queues=...`.
        "QUEUES": ["default", "emails"],
    },
}
```

```python
# myapp/tasks.py
from django.core.mail import send_mail
from django.tasks import task


@task(queue_name="emails", max_runtime=60)  # `max_runtime` in `@task` requires Django 6.1+
def send_welcome_email(user_pk):
    ...
    return {"sent": send_mail(...)}
```

```python
result = send_welcome_email.enqueue(user.pk)
# Or with options for this call:
result = send_welcome_email.using(run_after=timezone.now() + timedelta(hours=1), priority=10).enqueue(user.pk)

# Later, e.g. in another request:
result = send_welcome_email.get_result(result_id)
result.status  # READY, RUNNING, SUCCESSFUL or FAILED
```

The backend supports deferring (`run_after`), priorities (due tasks with a higher priority are processed first),
async tasks, `takes_context` and retrieving results. In addition to the options of Django, `max_runtime` (in seconds)
can be set with `.using(max_runtime=...)`, and on Django 6.1+ also with `@task(max_runtime=...)`.

How it maps to future tasks:

* A task is stored with its module path as `type`, its arguments in `data` and the backend alias in `backend`.
  `TaskResult.id` is the primary key of the future task. As the future task is created in the current database
  transaction, it is only processed once the transaction is committed.
* `open`, `in_progress` and `done` map to `READY`, `RUNNING` and `SUCCESSFUL`. `error`, `timeout` and `interrupted`
  map to `FAILED`, with `django_future_tasks.exceptions.TaskTimeout`, `TaskInterrupted` or `TaskLost` as exception
  class if the task did not raise an exception itself.
* Tasks are executed at most once, so a result has at most one attempt.
* The `task_enqueued`, `task_started` and `task_finished` signals of `django.tasks` are sent.

Tasks handled by `future_task_signal` receivers keep working unchanged, both kinds can be used side by side.

### Queues

Every `FutureTask` (and `PeriodicFutureTask`) belongs to a named queue, given by its `queue` field. If no queue is
set, the task is put on the queue `"default"`. Tasks created by a periodic future task are put on the queue of the
periodic future task.

```python
FutureTask.objects.create(
    task_id="my-task",
    eta=timezone.now(),
    type=settings.FUTURE_TASK_TYPE_ONE,
    queue="emails",
)
```

By default, `process_future_tasks` only processes the `default` queue. Use `--queues` to process other or multiple
queues:

```bash
python manage.py process_future_tasks --queues=default,emails,reports
```

`process_future_tasks` starts a separate worker sub-process (with its own database connections) for every queue, so
a long-running task only blocks the tasks of its own queue. By default, the tasks of a queue are processed one after
another, ordered by their priority and ETA. If a worker process crashes, it is restarted after a cool-down time of 10 seconds.
On `SIGINT` (CTRL+C) or `SIGTERM`, the workers are stopped and the command exits.

### Processing tasks of a queue in parallel

Use `--workers` to start several worker sub-processes per queue, so several tasks of the same queue are processed at
the same time:

```bash
python manage.py process_future_tasks --queues=default,emails --workers=4  # 4 workers for each of the 2 queues
```

* Every task is still executed at most once, see [Running on multiple servers](#running-on-multiple-servers).
* Tasks are **started** in the order of their priority and ETA, but a later task may finish before an earlier one. If
  a task must not start before another one has finished, put them on a queue processed by a single worker.
* The number of workers applies to every queue of the command. To use different numbers, run the command several
  times, e.g. once with `--queues=default --workers=4` and once with `--queues=reports`.
* Every worker uses its own process and up to two database connections (one for the tasks, one for the heartbeat).
* `--workers` has no effect with `--onetimerun`.

### Maximal runtime

A task can be limited to a maximal runtime in seconds with its `max_runtime` field (`None`, the default, means no
limit). Periodic future tasks pass their `max_runtime` on to the tasks they create.

```python
FutureTask.objects.create(
    task_id="my-report",
    eta=timezone.now(),
    type=settings.FUTURE_TASK_TYPE_ONE,
    max_runtime=600,  # 10 minutes
)
```

If a task runs longer, `process_future_tasks` kills its worker process (`SIGKILL`, within about a second after the
limit), sets the task's status to `timeout` and immediately starts a new worker for the queue. The task is not
executed again. The limit is enforced by the worker sub-processes only, so it does not apply with `--onetimerun`.

### Running on multiple servers

`process_future_tasks` can run on several servers at the same time, also for the same queues. Every task is executed
**at most once**:

* A worker claims a task with an atomic, conditional database update (`open` → `in_progress`) before executing it,
  so only one worker can win a task. On databases supporting it (e.g. PostgreSQL), `SELECT ... FOR UPDATE SKIP LOCKED`
  additionally lets concurrent workers skip tasks another worker is claiming.
* While a task is executed, its worker refreshes the task's `heartbeat` every 10 seconds. If a worker (or its server)
  crashes, the task stops getting heartbeats: after 60 seconds, the workers of the queue mark it as `interrupted`.
  It is not executed again, and it never blocks the other tasks of the queue.
* All timing decisions (whether a task is due, heartbeats, periodic task population) use the clock of the database
  server, so clock differences between the servers do not matter.

All servers must use the same database, which therefore cannot be SQLite.

**Command for starting the periodic future task processing**
```bash
python manage.py populate_periodic_future_tasks
```

Run this command only **once**, even if `process_future_tasks` runs with several workers or on several servers: when it
starts, it resets the creation time of all active periodic tasks to the current time, so starting a second instance
can make the first one skip tasks that are due.

## Django Compatibility Matrix

If your project uses an older version of Django or Django Rest Framework, you can choose an older version of this project.

| This Project | Python Version                     | Django Version |
|--------------|------------------------------------|----------------|
| 1.4.*        | 3.10, 3.11, 3.12, 3.13, 3.14, 3.15 | 5.2, 6.0, 6.1  |
| 1.3.*        | 3.9, 3.10, 3.11, 3.12, 3.13        | 4.2, 5.0, 5.1  |
| 1.2.*        | 3.8, 3.9, 3.10, 3.11               | 3.2, 4.1, 4.2  |
| 1.1.*        | 3.8, 3.9, 3.10, 3.11               | 3.2, 4.1, 4.2  |
| 1.0.*        | 3.8, 3.9, 3.10, 3.11               | 3.2, 4.0, 4.1  |
