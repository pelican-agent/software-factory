# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Where the repo and its other worktrees are, and which paths a pattern covers."""
import os
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def checkouts():
    """This folder and every other worktree of the same repo."""
    git_folder, others = ROOT / ".git", []
    if git_folder.is_file():  # a linked worktree or a submodule: "gitdir: <folder>"
        git_folder = (ROOT / git_folder.read_text().partition("gitdir:")[2].strip()).resolve()
        if git_folder.parent.name == "worktrees":
            git_folder = git_folder.parent.parent
            others.append(git_folder.parent)
    others += [Path(file.read_text().strip()).parent for file in git_folder.glob("worktrees/*/gitdir")]
    return [ROOT] + [folder.resolve() for folder in others if (folder / ".factory/factory.py").is_file()]


def relative_to_root(path, working_folder):
    """The path inside this repo, or None when it is outside."""
    path = Path(path).expanduser()
    path = Path(os.path.realpath(path if path.is_absolute() else Path(working_folder or ROOT) / path))
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return None


def in_temp(path):
    path = os.path.realpath(os.path.expanduser(path))
    folders = {os.path.realpath(folder) for folder in ("/tmp", "/private/tmp", tempfile.gettempdir())}
    return any(path.startswith(folder + "/") for folder in folders)


def in_other_checkout(path):
    target = Path(os.path.realpath(Path(path).expanduser()))
    return any(folder in target.parents for folder in checkouts())


def glob_re(pattern):
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


def owns(globs, rel):
    return any(glob_re(pattern).match(rel) for pattern in globs)


def overlap(first, second):
    """Whether two sets of patterns could cover the same file."""
    wild = re.compile(r"[*?]")
    for a in first:
        for b in second:
            if not wild.search(b) and glob_re(a).match(b):
                return True
            if not wild.search(a) and glob_re(b).match(a):
                return True
            if wild.search(a) and wild.search(b):
                start_a, start_b = wild.split(a)[0], wild.split(b)[0]
                if start_a.startswith(start_b) or start_b.startswith(start_a):
                    return True
    return False
