# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""The agents' instructions and the factory command, written once for every coding tool.

`roles/<name>.md` becomes the agent `factory-<name>`, and `skill.md` the command the user types. Words
that differ between tools stand in double braces, such as {{command}}; the adapter supplies them.
{{writing}} stands for `writing.md`, the rules for every text that people and agents read.

Header of a role:
    description  when to launch it
    tier         strongest (designs, verifies or judges), session (the user's own model) or light
    access       report (writes only its report), edit, or connectors (also reads outside services)
    effort       optional, how long to think
    color        optional, for tools that show one
"""
import re
from typing import NamedTuple

from paths import ROOT

ROLES = ROOT / ".factory/roles"
SKILL = ROOT / ".factory/skill.md"
WRITING = ROOT / ".factory/writing.md"
TIERS = ("strongest", "session", "light")
ACCESS = ("report", "edit", "connectors")


class SourceProblem(Exception):
    """A role or the skill can't be turned into a tool's own file."""


class Source(NamedTuple):
    name: str
    origin: str  # path from the repo root, to tell people which file to edit
    header: dict
    body: str


def read_source(path, name, words):
    """One file with the tool's words filled in."""
    origin, text = path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")
    parts = text.split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise SourceProblem(f"{origin} must start with a header between two --- lines")
    words = {**words, "writing": WRITING.read_text(encoding="utf-8").strip()}
    unknown = sorted(set(re.findall(r"\{\{(\w+)\}\}", text)) - set(words))
    if unknown:
        raise SourceProblem(f"{origin} uses words this tool doesn't have: {', '.join(unknown)}")
    header, body = (re.sub(r"\{\{(\w+)\}\}", lambda match: words[match.group(1)], part) for part in parts[1:])
    fields = dict(line.split(": ", 1) for line in header.splitlines() if ": " in line)
    if not fields.get("description"):
        raise SourceProblem(f"{origin} needs a description")
    return Source(name, origin, fields, body)


def read_roles(words):
    roles = [read_source(path, f"factory-{path.stem}", words) for path in sorted(ROLES.glob("*.md"))]
    for role in roles:
        if role.header.get("tier") not in TIERS or role.header.get("access") not in ACCESS:
            raise SourceProblem(f"{role.origin} needs a tier ({', '.join(TIERS)}) and an access ({', '.join(ACCESS)})")
    return roles


def read_skill(words):
    return read_source(SKILL, "factory", words)
