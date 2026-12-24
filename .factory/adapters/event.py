# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""What happened in a coding tool, in words that fit all of them."""
from typing import NamedTuple, Optional

# before_tool   an agent is about to use a tool
# after_question  the user answered a question
# user_command  the user typed the factory command
# turn_start    the main session starts a turn: the user wrote something, or an agent reported back
# stop          the main session wants to end its turn
# agent_stop    a subagent wants to finish
KINDS = {"pre": "before_tool", "post": "after_question", "command": "user_command", "prompt": "turn_start",
         "stop": "stop", "subagent-stop": "agent_stop"}

# shell, read, search, edit   work on this machine
# connector                   a call to an outside service
# question                    a question to the user
# display                     only shows progress in the tool's own window
# launch                      starting a subagent
# other                       anything else
ACTIONS = ("shell", "read", "search", "edit", "connector", "question", "display", "launch", "other")


class Event(NamedTuple):  # not a dataclass: importing those adds 20 ms to every hook call
    kind: str
    session: Optional[str]
    working_folder: Optional[str]
    agent: Optional[str]  # the subagent's type; see from_agent
    from_agent: bool  # False for the main session
    action: str = "other"
    tool_name: str = ""  # the tool's own name for it, for messages
    command: str = ""  # shell only
    paths: tuple = ()  # read, search and edit; an edit can name several files
    operation: str = ""  # connector only: the call without the service it belongs to
    inputs: dict = {}
    answers: dict = {}  # after_question: question text to the user's choice
    typed: str = ""  # user_command: what followed the command's name; turn_start: the whole message
    busy: bool = False  # stop: agents are still working in the background
    models: tuple = ()  # agent_stop: every model the agent ran on, as far as the tool says
    agent_id: Optional[str] = None
    transcript: Optional[str] = None  # the session's or, in agent_stop, the agent's own record of its messages
    held_before: bool = False  # agent_stop: it was already sent back once
    only_planning: bool = False  # the user wants nothing changed for now

    @property
    def actor(self):
        """The subagent acting, or None for the main session."""
        return self.agent if self.from_agent else None

    @property
    def is_factory_agent(self):
        return self.from_agent and str(self.agent or "").startswith("factory-")
