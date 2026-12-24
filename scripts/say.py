#!/usr/bin/env python3
"""Client for the read-aloud daemon. Standard library only, so the Stop hook
can call it with whatever python3 is on the system.

    say.py "some text"              speak it
    say.py < notes.txt              speak a pipe or redirect
    say.py --stop                   cancel current speech
    say.py --quit                   stop, and shut the daemon down
    say.py --status                 what is speaking / waiting
    say.py --voice af_bella "…"     override voice
"""

import json
import os
import signal
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cspaths  # noqa: E402

SERVICE = "read-aloud.service"


def endpoint():
    """Where the daemon listens, and the token it wants ("" on a unix socket)."""
    if cspaths.UNIX_SOCKETS:
        return socket.AF_UNIX, cspaths.SOCK, ""
    try:
        with open(cspaths.ENDPOINT) as fh:
            port, token = fh.read().split()
        return socket.AF_INET, ("127.0.0.1", int(port)), token
    except ValueError:
        raise OSError("unreadable endpoint file")   # half-written; retry later


def connect(timeout=1.0):
    """A (connection, token) pair. Raises OSError while nothing is listening."""
    family, address, token = endpoint()
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(address)
    except BaseException:
        sock.close()
        raise
    return sock, token


def older_daemons():
    """Pids of this data directory's daemons that run another release's code.

    Known by the venv that runs them, which stays put when the plugin moves.
    One running our own copy is never listed: another terminal may have just
    started it, having seen the same old daemon we did.
    """
    out = subprocess.run(["ps", "-axo", "pid=,command="],
                         capture_output=True, text=True).stdout
    found = []
    for line in out.splitlines():
        pid, _, command = line.strip().partition(" ")
        if (cspaths.VENV_PY + " " in command
                and command.endswith("/scripts/kokorod.py")
                and not command.endswith(" " + cspaths.DAEMON)):
            found.append(int(pid))
    return found


def retire_older_daemon(wait=3.0):
    """Stop an idle daemon from an older release, so a new one takes over.

    A daemon outlives the update that replaced it, for as long as the login
    lasts. systemd users have theirs restarted by csheal.sh; a Mac has nothing
    that would. Only ever older, never merely different: a terminal still on
    the previous release must not take the daemon back. One that is speaking
    or has replies waiting is left to finish — a later reply will find it idle.

    Killed rather than asked: before 0.11.0 "quit" is answered and ignored.
    """
    try:
        status = json.loads(send({"cmd": "status"}, start_daemon=False) or "")
        theirs = cspaths.version_key(status.get("version"))    # none before 0.11.4
        if theirs >= cspaths.plugin_version(cspaths.SCRIPTS):
            return
        if status.get("speaking") is not None or status.get("queued"):
            return
        pids = older_daemons()
        for pid in pids:
            os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError, AttributeError):
        return

    # Until it is gone it can still accept a reply, and take it down with it.
    deadline = time.time() + wait
    while pids and time.time() < deadline:
        try:
            connect()[0].close()
        except (OSError, socket.timeout):
            return
        time.sleep(0.05)


def ensure_daemon(wait=60.0):
    """Return (connection, token), starting the daemon if it isn't up yet."""
    if sys.platform == "darwin":
        retire_older_daemon()
    try:
        return connect()
    except (OSError, socket.timeout):
        pass
    if not cspaths.kokoro_ready():
        return None

    started = False
    try:
        if subprocess.run(["systemctl", "--user", "is-enabled", "--quiet", SERVICE],
                          capture_output=True).returncode == 0:
            subprocess.run(["systemctl", "--user", "start", SERVICE],
                           capture_output=True)
            started = True
    except OSError:
        pass  # no systemd on this box

    if not started:
        try:
            os.makedirs(cspaths.DATA, exist_ok=True)
            with open(cspaths.LOG, "ab") as log:
                cspaths.spawn([cspaths.VENV_PY, cspaths.DAEMON],
                              stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        except OSError:
            return None

    deadline = time.time() + wait
    while time.time() < deadline:
        try:
            return connect()
        except (OSError, socket.timeout):
            time.sleep(0.25)
    return None


def send(msg, start_daemon=True):
    conn = ensure_daemon() if start_daemon else None
    if conn is None and not start_daemon:
        try:
            conn = connect()
        except (OSError, socket.timeout):
            return None
    if conn is None:
        return None
    conn, token = conn
    if token:
        msg = dict(msg, token=token)
    with conn:
        try:
            conn.sendall((json.dumps(msg) + "\n").encode())
            return conn.recv(4096).decode().strip()
        except OSError:
            return None


def main():
    args = sys.argv[1:]

    if args and args[0] == "--stop":
        send({"cmd": "stop"}, start_daemon=False)   # never boot it just to hush it
        sys.exit(0)

    if args and args[0] == "--quit":
        sys.exit(0 if send({"cmd": "quit"}, start_daemon=False) else 1)

    if args and args[0] == "--status":
        # Checking on the daemon must never be the thing that starts it.
        out = send({"cmd": "status"}, start_daemon=False)
        print(out if out else "daemon not running")
        sys.exit(0 if out else 1)

    voice = os.environ.get("READ_ALOUD_VOICE", "af_heart")
    speed, session, label, mode = 1.0, "cli", "", "queue"
    same = "interrupt"      # a second `read` or `play` replaces the first
    while args and args[0].startswith("--"):
        flag = args.pop(0)
        if flag == "--voice":
            voice = args.pop(0)
        elif flag == "--speed":
            speed = float(args.pop(0))
        elif flag == "--session":
            session = args.pop(0)
        elif flag == "--label":
            label = args.pop(0)
        elif flag == "--mode":
            mode = args.pop(0)
        elif flag == "--same":
            same = args.pop(0)

    # Anything left is the text; with none, take it from a pipe or redirect.
    # A bare `say.py` on a terminal has nothing to say, so it stops there rather
    # than blocking on a tty that will never send anything.
    if args:
        text = " ".join(args)
    elif sys.stdin.isatty():
        sys.exit(1)
    else:
        text = sys.stdin.read()

    if not text.strip():
        sys.exit(0)
    ok = send({"cmd": "say", "text": text, "voice": voice, "speed": speed,
               "session": session, "label": label, "mode": mode,
               "same": same})
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
