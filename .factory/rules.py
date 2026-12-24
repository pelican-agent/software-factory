# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""The factory's part of the project's instruction file: learned rules and the list of personalised tests.

Works on text only; `factory.py` decides which file it is.
"""
RULES_START = "<!-- factory:rules:start -->"
RULES_END = "<!-- factory:rules:end -->"
FLOWS_START = "<!-- factory:flows:start -->"
FLOWS_END = "<!-- factory:flows:end -->"
LEARNED_HEADING = """### Learned from past factory runs

Maintained by the factory-memory agent. Edit or delete rules freely.

"""
HEADING = """## Engineering rules

- Always run the verifier before committing. During a factory run no agent commits; the engine does, only if the user chose it.
- Never skip an eval, edge cases least of all, and never weaken a test or eval to make it pass.

""" + LEARNED_HEADING


def split_at(text, start, end):
    """The text before, between and after two markers, or None unless each stands there once and in order."""
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) > text.index(end):
        return None
    before, _, rest = text.partition(start)
    inside, _, after = rest.partition(end)
    return before, inside, after


def split_rules(text):
    return split_at(text, RULES_START, RULES_END)


def rule_lines(text):
    parts = split_rules(text)
    return [line for line in parts[1].splitlines() if line.strip().startswith("- ")] if parts else []


def join(before, after):
    return (before.rstrip() + "\n\n" + after.lstrip("\n")).strip("\n") + "\n" if before.strip() or after.strip() else ""


def learned_lines(text):
    """Everything between the rules markers, also what the user has added there."""
    parts = split_rules(text)
    return parts[1].strip("\n").splitlines() if parts else []


def add_rules(text, lines=()):
    """Add the rules section, or only the lines that are missing when the section is already there."""
    if not split_rules(text):
        return text.rstrip() + "\n\n" + HEADING + "\n".join([RULES_START, *lines, RULES_END]) + "\n"
    present = learned_lines(text)
    missing = [line for line in lines if line.strip() and line not in present]
    return text.replace(RULES_END, "\n".join([*missing, RULES_END])) if missing else text


def remove_factory_parts(text):
    """The text without the factory's sections. Headings the user has reworded stay."""
    parts = split_rules(text)
    if parts:
        before = parts[0]
        for heading in (HEADING, LEARNED_HEADING):
            before = before[:-len(heading)] if before.endswith(heading) else before
        text = join(before, parts[2])
    parts = split_at(text, FLOWS_START, FLOWS_END)
    return join(parts[0], parts[2]) if parts else text
