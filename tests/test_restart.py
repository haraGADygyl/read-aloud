#!/usr/bin/env python3
"""Tests for replacing an older daemon where there is no systemd to do it:
`read-aloud restart`, and what say.py does by itself on a Mac.

    python3 -m unittest discover tests

A daemon outlives the update that replaced it, and one from before 0.11.0
answers "quit" with "ok" and stays up. The pkill behind it used to look in the
running CLI's own directory, which is never where an older daemon came from:
"daemon stopped" was printed over one that went on speaking for weeks.

The daemons here are shell loops started from a temporary data directory, and
systemctl is a stub that fails: the real one would restart the real daemon.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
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


# Answers like the daemon and writes down what it was told, under the command
# line say.py starts the real one with. It leaves by itself after 30 seconds.
FAKE_DAEMON = '''
import json, os, socket, sys
sock, log, script = sys.argv[1:4]
status = json.loads(os.environ.get("FAKE_STATUS") or '{"speaking": null, "queued": []}')
if "version" not in status and script.startswith(%r):
    manifest = os.path.join(os.path.dirname(os.path.dirname(script)),
                            ".claude-plugin", "plugin.json")
    status["version"] = json.load(open(manifest))["version"]
if os.path.exists(sock):
    os.unlink(sock)
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(sock)
server.listen(8)
server.settimeout(30)
while True:
    conn, _ = server.accept()
    with conn:
        line = conn.makefile().readline()
        msg = json.loads(line) if line.strip() else {}
        if msg.get("cmd") == "say":
            with open(log, "a") as fh:
                fh.write(json.dumps([script, msg["text"]]) + "\\n")
        reply = json.dumps(status) if msg.get("cmd") == "status" else "queued"
        try:
            conn.sendall((reply + "\\n").encode())
        except OSError:
            pass
''' % (ROOT + os.sep)

IDLE = {"speaking": None, "queued": []}
OLD = "/cache/read-aloud/0.10.0/scripts/kokorod.py"
OURS = os.path.join(ROOT, "scripts", "kokorod.py")


@unittest.skipUnless(sys.platform == "darwin", "only a Mac replaces it by itself")
class ReplacedByTheNextReply(unittest.TestCase):

    def setUp(self):
        # Short and under /tmp: AF_UNIX paths cap near 104 here.
        self.dir = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        # Whatever say.py started is not our child; its command line names us.
        self.addCleanup(subprocess.run, ["pkill", "-f", self.dir + "/"])
        self.sock = os.path.join(self.dir, "read-aloud.sock")
        self.log = os.path.join(self.dir, "said")
        self.python = os.path.join(self.dir, "venv", "bin", "python")
        with open(os.path.join(self.dir, "fake.py"), "w") as fh:
            fh.write(FAKE_DAEMON)
        # A shell in front, so ps shows the venv's python as it does for real.
        executable(self.python, '''trap 'kill $!; exit' TERM
"%s" "%s/fake.py" "%s" "%s" "$1" &
wait
''' % (sys.executable, self.dir, self.sock, self.log))
        os.makedirs(os.path.join(self.dir, "models"))
        for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
            open(os.path.join(self.dir, "models", name), "w").close()
        self.env = dict(os.environ, HOME=self.dir, XDG_RUNTIME_DIR=self.dir,
                        READ_ALOUD_HOME=self.dir,
                        READ_ALOUD_CONFIG=os.path.join(self.dir, "config.json"))

    def daemon(self, script=OLD, **status):
        proc = subprocess.Popen([self.python, script], env=dict(
            self.env, FAKE_STATUS=json.dumps(dict(IDLE, **status))))
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        deadline = time.time() + 5
        while not os.path.exists(self.sock):
            if proc.poll() is not None or time.time() > deadline:
                self.fail("the stand-in daemon did not start")
            time.sleep(0.05)
        return proc

    def say(self, text):
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "say.py"), text],
                       env=self.env, check=True, timeout=20)
        with open(self.log) as fh:
            return [json.loads(line) for line in fh]

    def test_an_idle_older_daemon_is_replaced_and_the_reply_is_heard(self):
        old = self.daemon()                 # reports no version, like 0.10.0
        self.assertEqual(self.say("hello"), [[OURS, "hello"]])
        old.wait(timeout=5)

    def test_it_happens_once(self):
        self.daemon()
        self.say("one")
        before = os.stat(self.sock).st_ino
        self.assertEqual(self.say("two"), [[OURS, "one"], [OURS, "two"]])
        self.assertEqual(os.stat(self.sock).st_ino, before)

    def test_one_that_is_speaking_is_left_to_finish(self):
        old = self.daemon(speaking="proj")
        self.assertEqual(self.say("hello"), [[OLD, "hello"]])
        self.assertIsNone(old.poll())

    def test_one_speaking_without_a_label_is_left_too(self):
        old = self.daemon(speaking="")
        self.assertEqual(self.say("hello"), [[OLD, "hello"]])
        self.assertIsNone(old.poll())

    def test_one_with_replies_waiting_is_left_to_finish(self):
        old = self.daemon(queued=["proj"])
        self.assertEqual(self.say("hello"), [[OLD, "hello"]])
        self.assertIsNone(old.poll())

    def test_a_newer_one_is_never_taken_back(self):
        """A terminal not yet reloaded still sends from the release before."""
        newer = self.daemon(version="99.0.0")
        self.assertEqual(self.say("hello"), [[OLD, "hello"]])
        self.assertIsNone(newer.poll())


if __name__ == "__main__":
    unittest.main()
