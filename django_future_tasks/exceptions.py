class FutureTaskException(Exception):
    """Base class of the errors recorded on tasks by django-future-tasks itself."""


class TaskTimeout(FutureTaskException):
    """The task exceeded its maximal runtime and has been killed."""


class TaskLost(FutureTaskException):
    """The worker processing the task stopped sending heartbeats (e.g. it crashed)."""


class TaskInterrupted(FutureTaskException):
    """The worker processing the task has been terminated."""


def exception_class_path(exception_class):
    return f"{exception_class.__module__}.{exception_class.__qualname__}"
