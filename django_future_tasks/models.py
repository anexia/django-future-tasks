import croniter
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, router
from django.db.models import JSONField, Q
from django.utils import timezone
from django.utils.dateformat import format
from django.utils.translation import gettext_lazy as _

from .fields import FutureTaskCronField
from . import utils

DEFAULT_QUEUE = "default"
QUEUE_MAX_LENGTH = 255


class FutureTask(models.Model):
    FUTURE_TASK_STATUS_OPEN = "open"
    FUTURE_TASK_STATUS_IN_PROGRESS = "in_progress"
    FUTURE_TASK_STATUS_INTERRUPTED = "interrupted"
    FUTURE_TASK_STATUS_DONE = "done"
    FUTURE_TASK_STATUS_ERROR = "error"
    FUTURE_TASK_STATUS_TIMEOUT = "timeout"

    FUTURE_TASK_STATUS = (
        (FUTURE_TASK_STATUS_OPEN, _("Status open")),
        (FUTURE_TASK_STATUS_IN_PROGRESS, _("Status in progress")),
        (FUTURE_TASK_STATUS_INTERRUPTED, _("Status interrupted")),
        (FUTURE_TASK_STATUS_DONE, _("Status done")),
        (FUTURE_TASK_STATUS_ERROR, _("Status error")),
        (FUTURE_TASK_STATUS_TIMEOUT, _("Status timeout")),
    )

    task_id = models.CharField(_("task ID"), max_length=255, unique=True)
    eta = models.DateTimeField(
        _("ETA"),
        help_text=_("The date and time when the task should be executed"),
    )
    data = JSONField(
        _("Various execution data"),
        blank=True,
        null=True,
    )
    type = models.CharField(
        _("Task type"),
        max_length=255,
        blank=False,
        null=False,
    )
    status = models.CharField(
        _("Status"),
        max_length=255,
        choices=FUTURE_TASK_STATUS,
        default=FUTURE_TASK_STATUS_OPEN,
    )
    queue = models.CharField(
        _("Queue"),
        max_length=QUEUE_MAX_LENGTH,
        default=DEFAULT_QUEUE,
        db_index=True,
        help_text=_("Name of the queue the task is processed on"),
    )
    # Result of the task execution
    result = JSONField(
        _("Result"),
        blank=True,
        null=True,
    )
    execution_time = models.FloatField(blank=True, null=True, help_text="in seconds")
    max_runtime = models.PositiveIntegerField(
        _("Maximal runtime"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text=_(
            "In seconds. The task is killed when it runs longer. Empty for no limit.",
        ),
    )
    priority = models.IntegerField(
        _("Priority"),
        default=0,
        validators=[MinValueValidator(-100), MaxValueValidator(100)],
        help_text=_(
            "Due tasks with a higher priority are processed first (-100 to 100)",
        ),
    )
    backend = models.CharField(
        _("Task backend"),
        max_length=255,
        blank=True,
        default="",
        help_text=_(
            "Alias of the Django task backend that enqueued the task, empty for tasks "
            "handled by `future_task_signal` receivers",
        ),
    )
    enqueued_at = models.DateTimeField(_("Enqueued at"), blank=True, null=True)
    started_at = models.DateTimeField(_("Started at"), blank=True, null=True)
    finished_at = models.DateTimeField(_("Finished at"), blank=True, null=True)
    worker = models.CharField(
        _("Worker"),
        max_length=255,
        blank=True,
        default="",
        help_text=_("The worker (host:pid) that claimed the task for processing"),
    )
    heartbeat = models.DateTimeField(
        _("Heartbeat"),
        blank=True,
        null=True,
        help_text=_(
            "Last sign of life of the worker processing the task (database time)",
        ),
    )

    periodic_parent_task = models.ForeignKey(
        "PeriodicFutureTask",
        on_delete=models.CASCADE,
        null=True,
        default=None,
    )


class PeriodicFutureTask(models.Model):
    __original_is_active = None

    periodic_task_id = models.CharField(
        _("periodic task ID"),
        max_length=255,
        unique=True,
    )
    type = models.CharField(
        _("Task type"),
        max_length=255,
        blank=False,
        null=False,
    )
    data = JSONField(
        _("Various execution data"),
        blank=True,
        null=True,
    )
    cron_string = FutureTaskCronField()
    max_runtime = models.PositiveIntegerField(
        _("Maximal runtime"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text=_(
            "Maximal runtime (in seconds) of the created tasks. Empty for no limit.",
        ),
    )
    queue = models.CharField(
        _("Queue"),
        max_length=QUEUE_MAX_LENGTH,
        default=DEFAULT_QUEUE,
        db_index=True,
        help_text=_("Name of the queue the created tasks are processed on"),
    )
    is_active = models.BooleanField(_("Active"), default=True)
    max_number_of_executions = models.IntegerField(
        _("Maximal number of executions"),
        null=True,
        blank=True,
    )
    end_time = models.DateTimeField(_("Executions until"), null=True, blank=True)
    last_task_creation = models.DateTimeField(
        _("Last single task creation"),
        help_text=_("The last time corresponding single tasks where created."),
        editable=False,
    )

    def next_planned_execution(self):
        now = timezone.now()
        next_planned_execution = croniter.croniter(self.cron_string, now).get_next(
            timezone.datetime,
        )
        if (
            not self.is_active
            or (
                self.max_number_of_executions is not None
                and FutureTask.objects.filter(periodic_parent_task=self.pk).count()
                >= self.max_number_of_executions
            )
            or (
                self.end_time is not None
                and self.end_time
                < croniter.croniter(self.cron_string, now).get_next(timezone.datetime)
            )
        ):
            return None

        return format(
            timezone.template_localtime(next_planned_execution),
            settings.DATETIME_FORMAT,
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__original_is_active = self.is_active

    def save(
        self,
        force_insert=False,
        force_update=False,
        using=None,
        update_fields=None,
    ):
        if (self._state.adding and self.last_task_creation is None) or (
            self.is_active and not self.__original_is_active
        ):
            self.last_task_creation = utils.database_now_value(
                using=using or router.db_for_write(type(self), instance=self),
            )

        self.clean()
        super().save()
        self.__original_is_active = self.is_active

    def __str__(self):
        return f"{self.periodic_task_id} ({self.cron_string})"

    def clean(self):
        if self.end_time is not None and self.max_number_of_executions is not None:
            raise ValidationError(
                {
                    "end_time": _(
                        "Cannot be set together with maximal number of executions, at least one must be empty.",
                    ),
                    "max_number_of_executions": _(
                        "Cannot be set together with execution end time, at least one must be empty.",
                    ),
                },
            )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(end_time__isnull=True)
                | Q(max_number_of_executions__isnull=True),
                name="not_both_not_null",
            ),
        ]
