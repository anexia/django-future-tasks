from django.apps import AppConfig


class DjangoFutureTasksConfig(AppConfig):
    name = "django_future_tasks"
    # Keep the primary key type of the existing migrations, independent of the
    # project's DEFAULT_AUTO_FIELD (which defaults to BigAutoField since Django 6.0).
    default_auto_field = "django.db.models.AutoField"
