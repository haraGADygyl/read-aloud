#!/usr/bin/env python3
"""Tests for `read-aloud restart` where there is no systemd to do it.

    python3 -m unittest discover tests

A daemon outlives the update that replaced it, and one from before 0.11.0
answers "quit" with "ok" and stays up. The pkill behind it used to look in the
running CLI's own directory, which is never where an older daemon came from:
"daemon stopped" was printed over one that went on speaking for weeks.

The daemons here are shell loops started from a temporary data directory, and
systemctl is a stub that fails: the real one would restart the real daemon.
"""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402
BIN = os.path.join(ROOT, "bin", "read-aloud")


def executable(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)


@support.posix_only
class Restart(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        executable(os.path.join(self.dir, "stubs", "systemctl"), "exit 1\n")

    def daemon(self, data, scripts):
        """A process with the command line say.py gives the daemon."""
        python = os.path.join(data, "venv", "bin", "python")
        executable(python, "while :; do sleep 0.1; done\n")
        proc = subprocess.Popen([python, os.path.join(scripts, "kokorod.py")])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def restart(self, data):
        env = dict(os.environ, HOME=self.dir, XDG_RUNTIME_DIR=self.dir,
                   READ_ALOUD_HOME=data,
                   READ_ALOUD_CONFIG=os.path.join(self.dir, "config.json"),
                   PATH=os.path.join(self.dir, "stubs") + os.pathsep + os.environ["PATH"])
        return subprocess.run([BIN, "restart"], capture_output=True, text=True,
                              env=env, cwd=self.dir)

    def assert_stopped(self, proc):
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.fail("the daemon is still running")

    def test_a_daemon_from_an_older_release_is_stopped(self):
        data = os.path.join(self.dir, "data")
        old = self.daemon(data, "/cache/read-aloud/0.10.0/scripts")
        self.assertIn("daemon stopped", self.restart(data).stdout)
        self.assert_stopped(old)

    def test_a_daemon_from_this_release_is_stopped(self):
        data = os.path.join(self.dir, "data")
        current = self.daemon(data, os.path.join(ROOT, "scripts"))
        self.restart(data)
        self.assert_stopped(current)

    def test_a_home_with_regex_characters_in_it(self):
        data = os.path.join(self.dir, "a+b (c) [d]")
        old = self.daemon(data, "/cache/read-aloud/0.10.0/scripts")
        self.restart(data)
        self.assert_stopped(old)

    def test_a_daemon_with_another_data_directory_is_left_alone(self):
        """Which is what keeps a redirected run off the real one."""
        other = self.daemon(os.path.join(self.dir, "other"),
                            os.path.join(ROOT, "scripts"))
        self.restart(os.path.join(self.dir, "data"))
        self.assertIsNone(other.poll())


if __name__ == "__main__":
    unittest.main()
