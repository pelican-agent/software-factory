# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""For the shell suites: write a small design for the active run and approve it the way a user's click does."""
import json
import re
import subprocess
from pathlib import Path

FACTORY = ["python3", ".factory/factory.py"]
SMALL_DESIGN = {
    "page": {"builds": "The app says the right thing.", "why": "It is one line.", "accepts": [], "decisions": [],
             "could_fail": [{"how": "Another file holds the same text.", "sign": "The old text still shows; change it there too."}]},
    "problem": "The app says the wrong thing.",
    "options": [{"name": "Edit in place", "summary": "Change the text.", "tradeoffs": {
        "correctness": "meets the ask", "simplicity": "no new concepts", "maintainability": "nothing to maintain",
        "scalability": "not affected", "cost": "minutes"}, "fails_when": "the text is built somewhere else"}],
    "single_option_reason": "it is one line", "recommended": "Edit in place", "reason": "Nothing else is needed.",
    "contracts": "none", "files": ["src/app.txt"], "risks": [], "test_approach": "Read the text.", "ai_decisions": [], "review_triggers": []}


def answer(question, choice, session):
    """The event Claude Code sends once a person has answered."""
    return json.dumps({"session_id": session, "tool_name": "AskUserQuestion", "tool_input": {},
                       "tool_response": {"questions": [], "answers": {question: choice}}})


def question_in(next_step):
    return re.search(r'the question "([^"]+)"', next_step).group(1)


if __name__ == "__main__":
    run_dir = Path(".factory/runs") / Path(".factory/runs/ACTIVE").read_text()
    (run_dir / "design.json").write_text(json.dumps(SMALL_DESIGN))
    subprocess.run([*FACTORY, "design-ok"], check=True)
    step = subprocess.run([*FACTORY, "next"], check=True, capture_output=True, text=True).stdout
    subprocess.run([*FACTORY, "hook", "post"], check=True, text=True, input=answer(question_in(step), "Approve", "S"))
