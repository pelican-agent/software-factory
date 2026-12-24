# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Run on a Python that still gets security fixes, also where `python3` is an older one, as on many Macs.

This file must run on that older Python too. Run by itself, it prints the Python to use.
"""
import os
import shutil
import subprocess
import sys

MINIMUM = (3, 11)
# Apps started outside a terminal often don't have these on their PATH.
USUAL_FOLDERS = ("/opt/homebrew/bin", "/usr/local/bin", os.path.expanduser("~/.local/bin"))
IS_RECENT = f"import sys; sys.exit(sys.version_info < {MINIMUM})"


def recent_python():
    """A Python that is recent enough, this one if possible, or None."""
    if sys.version_info >= MINIMUM:
        return sys.executable
    folders = os.pathsep.join([os.environ.get("PATH", ""), *USUAL_FOLDERS])
    for minor in range(MINIMUM[1] + 9, MINIMUM[1] - 1, -1):
        found = shutil.which(f"python3.{minor}", path=folders)
        # A version manager can offer a command for a version that isn't active, so try it.
        if found and subprocess.run([found, "-c", IS_RECENT], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0:
            return found
    return None


def problem():
    return (f"the factory needs Python {MINIMUM[0]}.{MINIMUM[1]} or later. `python3` is {sys.version_info[0]}.{sys.version_info[1]}, "
            f"and no newer one was found. Install one, for example from python.org or with Homebrew.")


def use_recent_python(active_run=None):
    """Start the running script again on a recent Python if this one is too old.

    Without one, a hook stays out of the way of other work: only a run that is already going is protected, by
    refusing its calls. `active_run` is the file that names it.
    """
    if sys.version_info >= MINIMUM:
        return
    found = recent_python()
    if found:
        os.execv(found, [found, *sys.argv])
    if sys.argv[1:2] == ["hook"]:
        running = active_run and os.path.exists(active_run) and os.path.getsize(active_run)
        if not running or sys.argv[2:3] != ["pre"]:
            sys.exit(0)
    print("factory: " + problem(), file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    print(recent_python() or sys.exit("factory: " + problem()))
