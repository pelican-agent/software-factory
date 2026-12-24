# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""One module per coding tool. The engine and the guard only ever talk to `tool`.

An adapter turns that tool's hook input into an `Event` and the engine's answer back into the tool's
format, and writes the agents and the factory command as files that tool loads. It provides:

    NAME, FOLDER, OWN_FILES, ASK_WITH    facts about the tool
    WORDS                                what stands for each {{word}} in roles/ and skill.md
    read_event                           hook input to Event
    refuse_call, add_note, hold          answers to a hook
    agent_file, skill_file               a Source to the path and text of the tool's own file
"""
from . import claude as tool

__all__ = ["tool"]
