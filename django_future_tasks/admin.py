from django import forms
from django.conf import settings
from django.contrib import admin

from django_future_tasks.models import FutureTask, PeriodicFutureTask


def _type_choices(current_type):
    choices = list(settings.FUTURE_TASK_TYPES)
    # E.g. tasks enqueued via `django.tasks`, whose type is the module path of the task.
    if current_type and current_type not in {value for value, _label in choices}:
        choices.append((current_type, current_type))
    return choices


class FutureTaskAdminForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["type"].widget = forms.Select(
            choices=_type_choices(self.instance.type),
        )

    class Meta:
        model = FutureTask
        exclude = ()


@admin.register(FutureTask)
class FutureTaskAdmin(admin.ModelAdmin):
    list_display = [
        "task_id",
        "eta",
        "type",
        "queue",
        "status",
        "periodic_parent_task",
    ]
    readonly_fields = [
        "periodic_parent_task",
        "backend",
        "worker",
        "heartbeat",
        "enqueued_at",
        "started_at",
        "finished_at",
    ]
    list_filter = ["type", "queue", "status", "backend", "periodic_parent_task"]
    form = FutureTaskAdminForm


class PeriodicFutureTaskAdminForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["type"].widget = forms.Select(choices=settings.FUTURE_TASK_TYPES)

    class Meta:
        model = PeriodicFutureTask
        exclude = ()

    class Media:
        css = {"all": ("django_future_tasks/cronfield.css",)}


@admin.register(PeriodicFutureTask)
class PeriodicFutureTaskAdmin(admin.ModelAdmin):
    readonly_fields = [
        "last_task_creation",
        "next_planned_execution",
    ]
    list_display = [
        "periodic_task_id",
        "cron_string",
        "is_active",
        "type",
        "queue",
        "next_planned_execution",
    ]
    list_editable = ["cron_string", "is_active"]
    list_filter = ["type", "queue", "is_active"]
    form = PeriodicFutureTaskAdminForm
