# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Where the engine, the repo and its other worktrees are, and which paths a pattern covers."""
import os
import re
import tempfile
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]  # the folder the engine came in
ROOT = KIT  # the project it works on. An attached copy is part of its project; a plugin names another one with work_on.


def work_on(project):
    """Set the project. Call it before importing a module that takes ROOT from here."""
    global ROOT
    ROOT = Path(project).resolve()


def is_guest():
    """Whether the engine works from outside the project, as a plugin does."""
    return ROOT != KIT


def project_of(folder):
    """The project a folder belongs to: its git repo, else the nearest folder the factory was used in, else itself."""
    folder, home = Path(os.path.realpath(folder)), Path.home().resolve()
    parents = [parent for parent in (folder, *folder.parents) if parent != home and parent != parent.parent]
    for mark in (".git", ".factory"):
        found = next((parent for parent in parents if (parent / mark).exists()), None)
        if found:
            return found
    return folder if folder in parents else None


def in_kit(path):
    """Whether a path is one of the engine's own files, when those are outside the project."""
    path = Path(os.path.realpath(ROOT / os.path.expanduser(path)))
    return is_guest() and (path == KIT or KIT in path.parents)


def main_checkout():
    """The main folder of the repo when this is one of its worktrees, else None. Worktrees come and go; it stays."""
    link = ROOT / ".git"
    if not link.is_file():
        return None
    worktree = (ROOT / link.read_text().partition("gitdir:")[2].strip()).resolve()
    main = worktree.parent.parent.parent
    return main if worktree.parent.name == "worktrees" and (main / ".git").is_dir() else None


def checkouts():
    """This folder and every other worktree of the same repo."""
    git_folder, others = ROOT / ".git", []
    if git_folder.is_file():  # a linked worktree or a submodule: "gitdir: <folder>"
        git_folder = (ROOT / git_folder.read_text().partition("gitdir:")[2].strip()).resolve()
        if git_folder.parent.name == "worktrees":
            git_folder = git_folder.parent.parent
            others.append(git_folder.parent)
    others += [Path(file.read_text().strip()).parent for file in git_folder.glob("worktrees/*/gitdir")]
    return [ROOT] + [folder.resolve() for folder in others
                     if is_guest() or (folder / ".factory/factory.py").is_file()]


def relative_to_root(path, working_folder):
    """The path inside this repo, or None when it is outside."""
    path = Path(path).expanduser()
    path = Path(os.path.realpath(path if path.is_absolute() else Path(working_folder or ROOT) / path))
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return None


def temp_folders():
    return {os.path.realpath(folder) for folder in ("/tmp", "/private/tmp", tempfile.gettempdir())}


def in_temp(path):
    path = os.path.realpath(os.path.expanduser(path))
    return any(path.startswith(folder + "/") for folder in temp_folders())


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
