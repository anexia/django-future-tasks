import os
import signal
import subprocess
import sys
from threading import Thread

from django.core.management import call_command
from django.db import connection

from django_future_tasks.management.commands.populate_periodic_future_tasks import (
    Command as PopulatePeriodicTasksCommand,
)


class TestThread(Thread):
    def run(self):
        super().run()
        connection.close()


class ProcessTasksCommandMixin:
    """
    Runs `manage.py process_future_tasks` as separate process(es) on the test database.

    The command starts a worker sub-process per queue. Forking these from a thread of the
    multi-threaded test process could inherit locked SQLite state, so the command runs in
    its own (single-threaded) process, just like in production.
    """

    # Additional command line arguments, e.g. ["--queues=default,queue1"].
    command_args = []
    # Number of independent command processes (e.g. to simulate several servers).
    command_count = 1
    process = None
    processes = None

    @classmethod
    def setUpClass(cls):
        assert cls.processes is None, "process_future_tasks has already been started"
        super().setUpClass()
        print("Starting process_future_tasks...")

        env = {
            **os.environ,
            "FUTURE_TASKS_TEST_DATABASE": connection.settings_dict["NAME"],
            # Use the same import paths as the test process (e.g. `manage.py` may be a symlink).
            "PYTHONPATH": os.pathsep.join(path for path in sys.path if path),
        }
        cls.processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    os.path.abspath(sys.argv[0]),
                    "process_future_tasks",
                    *cls.command_args,
                ],
                env=env,
            )
            for _ in range(cls.command_count)
        ]
        cls.process = cls.processes[0]

    @classmethod
    def tearDownClass(cls):
        assert (
            cls.processes is not None
        ), "process_future_tasks has not been started and can therefore not be stopped"
        print("Stopping process_future_tasks...")

        cls.stop_processes()
        cls.process = cls.processes = None
        super().tearDownClass()

    @classmethod
    def stop_processes(cls, sig=signal.SIGTERM):
        for process in cls.processes:
            if process.poll() is None:
                process.send_signal(sig)
        for process in cls.processes:
            process.wait(timeout=60)


class PopulatePeriodicTaskCommandMixin:
    @classmethod
    def setUpClass(cls):
        assert (
            not hasattr(cls, "command_instance") or cls.command_instance is None
        ), "populate_periodic_future_tasks has already been started"
        print("Starting populate_periodic_future_tasks...")

        cls.command_instance = PopulatePeriodicTasksCommand()
        cls.thread = TestThread(target=call_command, args=(cls.command_instance,))
        cls.thread.start()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        assert (
            cls.command_instance is not None
        ), "populate_periodic_future_tasks has not been started and can therefore not be stopped"
        print("Stopping populate_periodic_future_tasks...")

        super().tearDownClass()
        cls.command_instance._handle_termination()
        cls.thread.join()
