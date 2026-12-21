# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `process_future_tasks --workers=N` starts N worker sub-processes per queue (default: 1), so tasks of the same queue
  can be processed in parallel.

## [1.4.0]

### Added

- Named queues: `FutureTask` and `PeriodicFutureTask` have a new `queue` field (default: `"default"`).
  Tasks created from a periodic future task inherit its queue.
- `process_future_tasks --queues=default,queue1,...` processes the given queues (default: `default`), each in its
  own worker sub-process with its own database connection. Crashed workers are restarted after 10 seconds.
- Safe processing on multiple servers: tasks are claimed atomically (conditional update, plus
  `SELECT ... FOR UPDATE SKIP LOCKED` where supported), so every task is executed at most once.
- Heartbeat for running tasks (new `worker` and `heartbeat` fields on `FutureTask`): tasks of crashed workers are
  marked as interrupted after 60 seconds without heartbeat.
- Maximal runtime per task (`max_runtime`, in seconds, also on `PeriodicFutureTask`): tasks exceeding it are
  killed and get the new status `timeout`.
- `django.tasks` backend (Django 6.0+): `django_future_tasks.backends.FutureTaskBackend` stores tasks enqueued via
  Django's task framework as future tasks, processed by `process_future_tasks`. Supports `run_after`, priorities,
  async tasks, `takes_context`, retrieving results and an additional `max_runtime` option (`.using()`, and `@task`
  on Django 6.1+).
- New `FutureTask` fields `priority` (due tasks with a higher priority are processed first), `backend`,
  `enqueued_at`, `started_at` and `finished_at`.
- Errors recorded on tasks contain the exception class (`exception_class`).
- Support for Django 5.2, 6.0 and 6.1.
- Support for Python 3.14 and 3.15.

### Changed

- Explicit `AppConfig` with `default_auto_field = "django.db.models.AutoField"`, so no new migration is
  generated with Django 6.0's `BigAutoField` default.
- Use `CheckConstraint(condition=...)` instead of the removed `check=` argument.
- Due tasks, heartbeats and periodic task population use the database clock instead of the local clock.

### Removed

- Support for Django 4.2, 5.0 and 5.1 (end of life).
- Support for Python 3.9.

## [1.3.1]

### Fixed

- infinite loop in populate_periodic_future_tasks on IntegrityError

## [1.3.0]

### Added

- Support for Django 5.0 and 5.1.
- Support for Python 3.12 and 3.13.

### Changed

- pre-commit configuration

### Removed

- Support for Django 3.2 and 4.1.
- Support for Python 3.8.

## [1.2.1]

### Added

- Log exceptions in handle_tick in process_future_tasks

## [1.2.0]

### Added

- Allow seconds in cron string settings

## [1.1.2]

### Fixed

- Fixes compatibility between Django 3.2 and 4.2 for next planned execution in admin

## [1.1.1]

### Fixed

- Use custom css to fix external depenceny upload restriction

## [1.1.0]

### Added

- Support of periodic, cron-like tasks.

## [1.0.0] - 2023-05-05

### Added

- Initial setup.

[Unreleased]: https://github.com/anexia/django-future-tasks/compare/1.4.0...HEAD
[1.4.0]: https://github.com/anexia/django-future-tasks/releases/tag/1.4.0
[1.3.1]: https://github.com/anexia/django-future-tasks/releases/tag/1.3.1
[1.3.0]: https://github.com/anexia/django-future-tasks/releases/tag/1.3.0
[1.2.1]: https://github.com/anexia/django-future-tasks/releases/tag/1.2.1
[1.2.0]: https://github.com/anexia/django-future-tasks/releases/tag/1.2.0
[1.1.2]: https://github.com/anexia/django-future-tasks/releases/tag/1.1.2
[1.1.1]: https://github.com/anexia/django-future-tasks/releases/tag/1.1.1
[1.1.0]: https://github.com/anexia/django-future-tasks/releases/tag/1.1.0
[1.0.0]: https://github.com/anexia/django-future-tasks/releases/tag/1.0.0
