# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""One module per coding tool. The engine and the guard only ever talk to `tool`.

An adapter turns that tool's hook input into an `Event` and the engine's answer back into the tool's
format, and writes the agents and the factory command as files that tool loads. It provides:

    NAME, FOLDER, OWN_FILES, ASK_WITH    facts about the tool; ASK_WITH is None if it can't ask with buttons
    RULES_FILES                          files it can keep learned rules in, the usual one first
    rules_file_in_use, load_rules_from   which of them a project uses, and making the tool read it
    WORDS, plugin_words                  what stands for each {{word}} in roles/ and skill.md, and in the engine's messages
    PLUGIN_MODELS                        the models a plugin can choose when it launches an agent
    KEY, MODELS                          its name in profile.json, and the model for each tier
    accepts_model, same_model, model_note  checks and advice about a model's name
    model_edited_in                      a model the user once chose by editing an agent file
    read_usage                           what a transcript says about models and tokens
    read_context                         how many tokens a session holds now, or None
    connector_service, CONNECTOR_EXAMPLE  which service a connector's tool belongs to, and a name to show
    read_event                           hook input to Event
    launched_agent                       the factory agent a call is about to start
    refuse_call, allow_call, add_note, hold  answers to a hook
    agent_file, skill_file               a Source to the path and text of the tool's own file
"""
from . import claude as tool

__all__ = ["tool"]
