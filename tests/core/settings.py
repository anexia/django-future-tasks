"""
Django settings for "tests" project which assures the functionality of the "django-future-tasks" package
(https://github.com/anexia/django-future-tasks).
"""

import os
from urllib.parse import urlparse

# Build paths inside the project like this: os.path.join(BASE_DIR, ...)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = "H0&?S3ZyJVDoLdvzU6OhQ1i?rabJ7Pwd3#2NF.ge7NgWrRQKX$utvpd!4MPL"

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = True

ALLOWED_HOSTS = ["*"]

# Application definition

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_future_tasks",
    "cronfield",
    "testapp",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "core.wsgi.application"

# Database
# https://docs.djangoproject.com/en/3.2/ref/settings/#databases

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        # The tests run process_future_tasks in a sub-process and pass the name of the test
        # database via this environment variable.
        "NAME": os.environ.get(
            "FUTURE_TASKS_TEST_DATABASE",
            os.path.join(BASE_DIR, "db.sqlite3"),
        ),
        # process_future_tasks and its workers run in separate processes, which cannot
        # access an in-memory database. Therefore, a file based test database is required.
        "TEST": {"NAME": os.path.join(BASE_DIR, "test_db.sqlite3")},
        # Several processes access the database concurrently during the tests.
        "OPTIONS": {"timeout": 20},
    },
}

# Run the tests against PostgreSQL instead, e.g.
# FUTURE_TASKS_POSTGRES_URL=postgres://user:password@localhost:5432/future_tasks
if os.environ.get("FUTURE_TASKS_POSTGRES_URL"):
    _postgres_url = urlparse(os.environ["FUTURE_TASKS_POSTGRES_URL"])
    _postgres_name = _postgres_url.path.lstrip("/")
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("FUTURE_TASKS_TEST_DATABASE", _postgres_name),
        "USER": _postgres_url.username,
        "PASSWORD": _postgres_url.password,
        "HOST": _postgres_url.hostname,
        "PORT": _postgres_url.port or 5432,
        "TEST": {"NAME": f"test_{_postgres_name}"},
    }

# Password validation
# https://docs.djangoproject.com/en/3.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# Internationalization
# https://docs.djangoproject.com/en/3.2/topics/i18n/

LANGUAGE_CODE = "en-us"

TIME_ZONE = "Europe/Vienna"

USE_I18N = True


USE_TZ = True

FUTURE_TASK_TYPE_ONE = "task_one"
FUTURE_TASK_TYPE_TWO = "task_two"
FUTURE_TASK_TYPE_ERROR = "task_error"
FUTURE_TASK_TYPE_INTERRUPTION = "task_interruption"
FUTURE_TASK_TYPE_ETA_ORDERING = "task_eta_ordering"
FUTURE_TASK_TYPE_PID = "task_pid"
FUTURE_TASK_TYPE_EXECUTION_MARKER = "task_execution_marker"

FUTURE_TASK_TYPES = (
    (FUTURE_TASK_TYPE_ONE, "Task 1"),
    (FUTURE_TASK_TYPE_TWO, "Task 2"),
    (FUTURE_TASK_TYPE_ERROR, "Task Error"),
    (FUTURE_TASK_TYPE_INTERRUPTION, "Task Interruption"),
    (FUTURE_TASK_TYPE_ETA_ORDERING, "Task ETA Ordering"),
    (FUTURE_TASK_TYPE_PID, "Task PID"),
    (FUTURE_TASK_TYPE_EXECUTION_MARKER, "Task Execution Marker"),
)

STATIC_URL = "/static/"
ROOT_URLCONF = "core.urls"
STATIC_ROOT = os.path.join(BASE_DIR, "static")

TEST_RUNNER = "core.runner.FutureTasksTestRunner"

# django.tasks (Django 6.0+) processed by django-future-tasks.
TASKS = {
    "default": {
        "BACKEND": "django_future_tasks.backends.FutureTaskBackend",
        "QUEUES": ["default", "queue1"],
    },
}
