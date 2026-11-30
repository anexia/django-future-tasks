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

**Command for starting the future task processing**
```bash
python manage.py process_future_tasks
```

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

`process_future_tasks` starts a separate worker sub-process (with its own database connection) for every queue, so
a long-running task only blocks the tasks of its own queue. Within a queue, tasks are still processed one after
another, ordered by their ETA. If a worker process crashes, it is restarted after a cool-down time of 10 seconds.
On `SIGINT` (CTRL+C) or `SIGTERM`, the workers are stopped and the command exits.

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

## Django Compatibility Matrix

If your project uses an older version of Django or Django Rest Framework, you can choose an older version of this project.

| This Project | Python Version                     | Django Version |
|--------------|------------------------------------|----------------|
| 1.4.*        | 3.10, 3.11, 3.12, 3.13, 3.14, 3.15 | 5.2, 6.0, 6.1  |
| 1.3.*        | 3.9, 3.10, 3.11, 3.12, 3.13        | 4.2, 5.0, 5.1  |
| 1.2.*        | 3.8, 3.9, 3.10, 3.11               | 3.2, 4.1, 4.2  |
| 1.1.*        | 3.8, 3.9, 3.10, 3.11               | 3.2, 4.1, 4.2  |
| 1.0.*        | 3.8, 3.9, 3.10, 3.11               | 3.2, 4.0, 4.1  |
