# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""One module per coding tool. The engine and the guard only ever talk to `tool`.

An adapter turns that tool's hook input into an `Event` and the engine's answer back into the tool's
format. It provides: NAME, FOLDER, OWN_FILES, ASK_WITH, read_event, refuse_call, add_note and hold.
"""
from . import claude as tool

__all__ = ["tool"]
