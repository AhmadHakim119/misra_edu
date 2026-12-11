import unittest
from unittest.mock import patch

from rq import SpawnWorker, Worker

from worker import WindowsSimpleWorker, select_worker_class


class WorkerPlatformTests(unittest.TestCase):
    def test_macos_uses_spawn_worker(self):
        self.assertTrue(issubclass(select_worker_class("darwin"), SpawnWorker))

    def test_windows_retains_timer_worker(self):
        self.assertIs(select_worker_class("win32"), WindowsSimpleWorker)

    def test_linux_retains_standard_worker(self):
        self.assertTrue(issubclass(select_worker_class("linux"), Worker))

    def test_default_uses_current_platform(self):
        with patch("worker.sys.platform", "darwin"):
            self.assertTrue(issubclass(select_worker_class(), SpawnWorker))
