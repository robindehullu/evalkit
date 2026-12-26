"""Powering the machine off when the queue reaches a pause (evalkit/runqueue.py), with a password given once per pause.

Powering off while nobody sits at the machine needs root, and evalkit keeps no root rights and no password. So the
person gives the right in advance, in a terminal or on the dashboard's Runs tab, for one pause (authorize): `sudo
systemd-run` makes a transient path unit that waits for one file and runs `shutdown -h +1` when it appears. The unit is
root's and runs only that. The file is data/poweroff/<token>, in a folder only this user can write; the worker creates
it when the queue reaches the pause (fire). shutdown warns everyone who is logged in and waits a minute: `sudo shutdown
-c` stops it.

An authorization ends with a reboot, since transient units live in /run. One whose pause was cancelled stays until then,
and does nothing: no one writes its file. `--remain-after-exit` keeps the unit from starting again while its file is
there."""
import secrets
import subprocess
from pathlib import Path

SUDO = "sudo"
UNITS = Path("/run/systemd/transient")   # where systemd keeps the files of transient units, readable by everyone
UNIT = "evalkit-poweroff-{}"


class NotAuthorized(RuntimeError):
    """sudo did not arm the power-off: no password, a wrong one, or no terminal to ask for it. Never holds the password."""


def _folder(root) -> Path:
    return Path(root).resolve() / "data" / "poweroff"


def authorize(root, password: str | None = None) -> str:
    """Arm one power-off with sudo, which asks for the password on the terminal, or gets `password` (from the dashboard)
    on its standard input: never as an argument, which other processes can read, and with -k, so sudo caches nothing
    for the process that asked. Returns its token, for ready() and fire()."""
    if password is not None and (not password or any(c in password for c in "\n\r\0")):
        raise NotAuthorized("the password is empty or not one line")
    folder = _folder(root)
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    for old in folder.iterdir():   # triggers of units a reboot took away
        if not ready(old.name):
            old.unlink()
    token = secrets.token_hex(8)
    how = {} if password is None else {"input": password + "\n", "text": True, "capture_output": True}
    p = subprocess.run([SUDO, *([] if password is None else ["-k", "-S", "-p", ""]), "systemd-run", f"--unit={UNIT.format(token)}", "--remain-after-exit",
                        "--description=Power off when the evalkit queue reaches its pause",
                        f"--path-property=PathExists={folder / token}",
                        "shutdown", "-h", "+1", "The evalkit queue reached its pause"], **how)
    if password is not None and p.returncode:
        said = [x.strip() for x in p.stderr.splitlines() if x.strip()]
        raise NotAuthorized("the power-off is not authorized: " + (" ".join(said[-2:]) or "sudo refused"))
    if p.returncode or not ready(token):
        raise NotAuthorized("the power-off is not authorized: sudo has to ask for your password, so run this in a"
                            " terminal (over SSH: `ssh -t`)")
    return token


def ready(token: str) -> bool:
    """The power-off is armed: its unit still exists (no reboot since)."""
    return (UNITS / f"{UNIT.format(token)}.path").exists()


def fire(root, token: str) -> bool:
    """Power the machine off in a minute. False, and nothing happens, when the authorization is gone."""
    if not ready(token):
        return False
    (_folder(root) / token).touch()
    return True
