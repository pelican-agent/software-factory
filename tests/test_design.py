# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Rahul Veer Singh
"""Nothing is planned or built until the user has approved that exact design."""
import json
import unittest

from support import FactoryTest

ORCHESTRATOR = "factory-orchestrator"
PRINCIPAL = "factory-principal-engineer"


def fix(change):
    return {"problem": f"No {change}.", "change": f"Add {change}.", "check": f"A test sees {change}."}


class DesignTest(FactoryTest):
    def setUp(self):
        super().setUp()
        self.start()
        self.factory("checks", "--baseline")

    def design_hash(self):
        return self.state()["design"]["checked"]

    def report(self):
        self.run_file("design-review/report.md", f"Design: {self.design_hash()}\nThe cache is not needed.\n")

    def review(self, verdict, *changes):
        self.report()
        if changes:
            self.run_file("design-review/fixes.json", {"fixes": [fix(change) for change in changes]})
        self.factory("record", "design-review", verdict, *(["--because", "wrong-option"] if verdict == "FAIL" else []))


class Approval(DesignTest):
    def test_plan_waits_for_approval(self):
        evals = str(self.run_dir / "evals.json")
        self.design()
        self.plan()
        self.refused("plan-ok", because="has not approved")
        self.assertFalse(self.allowed("Write", agent=ORCHESTRATOR, file_path=evals))
        self.answer_design()
        self.assertTrue(self.allowed("Write", agent=ORCHESTRATOR, file_path=evals))
        self.factory("plan-ok")

    def test_only_the_users_approve_counts(self):
        self.design()
        self.answer_design("Change it")
        self.answer_design("approve, but rename the table")
        self.answer_design(question="Approve lunch?")
        self.answer_design(session="another session")
        self.answer_design(agent="factory-worker")
        self.plan()
        self.refused("plan-ok", because="has not approved")

    def test_agents_cannot_forge_an_answer(self):
        self.assertFalse(self.allowed("Bash", command="python3 .factory/factory.py hook post < answer.json"))
        self.assertFalse(self.allowed("AskUserQuestion", questions=[], answers={"Approve this design?": "Approve"}))
        self.assertTrue(self.allowed("AskUserQuestion", questions=[]))

    def test_typed_approval(self):
        self.design()
        self.assertIn("type `/factory approve`", self.factory("design"))
        self.factory("needs-input", "approve the design")
        self.assertIn("approved design", self.type_command("Approve"))
        self.assertIsNone(self.state()["waiting"])
        self.assertIn("already approved", self.type_command("approve"))
        self.plan()
        self.factory("plan-ok")

    def test_typed_approval_counts_only_for_the_version_shown(self):
        self.design()
        self.assertIn("NOT approved", self.type_command("approve"))
        self.factory("design")
        self.design(reason="Changed after it was shown.")
        self.assertIn("NOT approved", self.type_command("approve"))
        self.assertIsNone(self.state()["design"]["approved"])
        self.factory("design")
        self.type_command("approve")
        self.assertTrue(self.state()["design"]["approved"])

    def test_approval_with_conditions_is_not_an_approval(self):
        self.design()
        self.factory("design")
        for typed in ("approve but rename the table", "approve the plan", "skip-logs please"):
            self.assertIn("Nothing was recorded", self.type_command(typed))
        self.assertIsNone(self.state()["design"]["approved"])
        self.assertFalse((self.repo / ".factory/runs/requests").exists() and any((self.repo / ".factory/runs/requests").iterdir()))

    def test_both_ways_are_offered(self):
        self.design()
        step = self.factory("next")
        self.assertIn("ask with AskUserQuestion", step)
        self.assertIn("by typing /factory approve", step)

    def test_changed_design_or_ask_needs_approval_again(self):
        self.approve()
        self.design(reason="A different reason.")
        self.plan()
        self.refused("plan-ok", because="has not approved")
        self.answer_design()
        self.run_file("requirements.md", "- AC1: app says new\n- AC2: other is untouched, and logged\n")
        self.refused("plan-ok", because="has not approved")

    def test_design_changed_after_the_code_blocks_the_pass(self):
        self.approve()
        self.plan()
        self.factory("plan-ok")
        self.factory("wave")
        self.write("src/app.txt", "new\n")
        self.factory("task-done", "T1")
        self.design(contracts="say(text) -> None")
        self.run_file("verifier/report.md", f"Code: {self.code()}\n")
        self.refused("record", "verifier", "PASS", because="has not approved")
        self.assertIn("Approve this design?", self.factory("next"))


class Review(DesignTest):
    def test_small_design_skips_the_principal_engineer(self):
        self.design()
        self.assertIn("Approve this design?", self.factory("next"))
        self.assertIn("Not run", self.factory("design"))

    def test_trigger_calls_the_principal_engineer_before_the_user(self):
        self.design(review_triggers=["data_migration"])
        self.assertIn(PRINCIPAL, self.factory("next"))
        self.hook("command", command_name="factory", command_args="approve")
        self.assertIsNone(self.state()["design"]["approved"])
        self.review("PASS")
        self.assertIn("## Principal engineer review\n\nPassed.", self.factory("design"))
        self.assertIn("schema or data migration", (self.run_dir / "design-details.md").read_text())
        self.answer_design()
        self.assertTrue(self.state()["design"]["approved"])

    def test_user_can_ask_for_a_review(self):
        self.design()
        self.assertIn(PRINCIPAL, self.factory("request-review"))

    def test_disagreement_reaches_the_user_after_one_answer(self):
        self.design(review_triggers=["security"])
        self.review("FAIL")
        self.assertIn(ORCHESTRATOR, self.factory("next"))
        self.design(review_triggers=["security"], reason="Kept, because reads are slow.")
        self.assertIn(PRINCIPAL, self.factory("next"))
        self.review("FAIL")
        self.assertIn("Approve this design?", self.factory("next"))
        self.assertIn("The cache is not needed.", self.factory("design"))

    def test_the_user_decides_after_two_reviews(self):
        risky = {"review_triggers": ["security"]}
        self.design(**risky)
        self.review("FAIL")
        self.design(**risky, reason="Two.")
        self.review("FAIL")
        self.answer_design("Change it")
        self.design(**risky, reason="Three.")
        self.assertIn("Approve this design?", self.factory("next"))
        self.assertIn("This version has not been reviewed", self.factory("design"))
        self.assertIn(PRINCIPAL, self.factory("request-review"))
        self.assertIn("block", self.hook("subagent-stop", agent=PRINCIPAL).stdout)
        self.review("PASS")
        self.assertEqual("", self.hook("subagent-stop", agent=PRINCIPAL).stdout)
        self.answer_design()
        self.design(**risky, reason="A repair needs another approach.")
        self.assertIn(PRINCIPAL, self.factory("next"), "approval starts a new count")

    def test_a_run_from_an_older_engine_does_not_start_over(self):
        self.design(review_triggers=["security"])
        state = self.state()
        state["design"] = {"checked": state["design"]["checked"], "review": {"design": "0", "verdict": "FAIL", "at": "x"},
                           "review_requested": False, "sent_back": 3, "shown": None, "approved": None}
        self.run_file("state.json", state)
        with open(self.run_dir / "events.jsonl", "a") as log:
            for _ in range(4):
                log.write(json.dumps({"at": "x", "event": "verdict", "who": "design-review", "verdict": "FAIL"}) + "\n")
        self.assertIn("Approve this design?", self.factory("next"))
        self.assertIn("has not been reviewed", self.factory("design"))
        self.assertIn("not been reviewed before", self.factory("design-changes"))
        self.design(review_triggers=["security"], reason="Changed by the new engine.")
        self.answer_design()
        self.assertTrue(self.state()["design"]["approved"])

    def test_another_review_of_the_same_version(self):
        self.design(review_triggers=["security"])
        self.review("PASS")
        self.assertIn(PRINCIPAL, self.factory("request-review"))
        self.assertIn("Not changed.", self.factory("design-changes"))
        self.review("PASS")
        self.assertIn("Approve this design?", self.factory("next"))

    def test_the_second_review_sees_what_changed(self):
        self.design(review_triggers=["security"], contracts="one\ntwo\nthree\nfour\nfive\nsix\nseven")
        self.assertIn("not been reviewed before", self.factory("design-changes"))
        self.review("FAIL")
        self.design(review_triggers=["security"], contracts="one\ntwo\nthree\nfour\nfive\nsix\nSEVEN")
        self.assertIn("what changed in the design since its last review", self.factory("next"))
        changes = self.factory("design-changes")
        self.assertIn("-seven\n+SEVEN", changes)
        self.assertNotIn("\n one", changes)
        self.assertIn("The cache is not needed.", (self.run_dir / "reviews/1/report.md").read_text())
        self.assertIsNone(self.state()["design"]["shown"], "a reviewer who looks has not shown it to the user")

    def test_a_fail_needs_a_reason_that_no_change_can_solve(self):
        self.design(review_triggers=["security"])
        self.report()
        self.refused("record", "design-review", "FAIL", because="record CHANGES")

    def test_review_of_an_earlier_design_does_not_count(self):
        self.design(review_triggers=["security"])
        self.run_file("design-review/report.md", f"Design: {self.design_hash()}\n")
        self.design(review_triggers=["security"], reason="Something else.")
        self.refused("record", "design-review", "PASS", because="not about the current state")

    def test_roles(self):
        report = str(self.run_dir / "design-review/report.md")
        self.assertTrue(self.allowed("Write", agent=PRINCIPAL, file_path=report))
        self.assertFalse(self.allowed("Write", agent=PRINCIPAL, file_path=str(self.run_dir / "design.json")))
        self.assertFalse(self.allowed("Write", agent=ORCHESTRATOR, file_path=report))
        self.assertFalse(self.allowed("Bash", agent=ORCHESTRATOR, command="python3 .factory/factory.py record design-review PASS"))
        self.assertTrue(self.allowed("Read", agent="factory-worker", file_path=str(self.run_dir / "design.json")))
        self.assertIn("block", self.hook("subagent-stop", agent=ORCHESTRATOR).stdout)
        self.design()
        self.assertEqual("", self.hook("subagent-stop", agent=ORCHESTRATOR).stdout)


class Changes(DesignTest):
    """A design that passes with changes goes to the user once they are in, and each change is tested."""

    def setUp(self):
        super().setUp()
        self.design(review_triggers=["security"])

    def with_changes(self, **more):
        return self.design(review_triggers=["security"], contracts="say(text), with a retry", **more)

    def test_goes_to_the_user_without_another_review(self):
        self.review("CHANGES", "retry")
        self.assertIn(f"{ORCHESTRATOR} to put the changes", self.factory("next"))
        self.factory("design")
        self.assertIn("not in this design yet", self.type_command("approve"))
        self.with_changes()
        self.with_changes(reason="The orchestrator corrects itself before anyone saw it.")
        self.assertIn("Approve this design?", self.factory("next"))
        page = self.factory("design")
        self.assertIn("Passed with changes, which are in this version", page)
        self.assertIn("Changes they asked for: 1. Each gets its own test.", page)
        self.assertNotIn("Add retry", page)
        self.assertIn("**F1:** No retry. Change: Add retry. Test: A test sees retry.", (self.run_dir / "design-details.md").read_text())
        self.answer_design()
        self.assertTrue(self.state()["design"]["approved"])

    def test_a_wish_of_the_user_is_reviewed(self):
        self.review("CHANGES", "retry")
        self.run_file("requirements.md", "- AC1: app says new\n- AC2: other is untouched\n- AC3: it sends an SMS\n")
        self.with_changes()
        self.assertIn(PRINCIPAL, self.factory("next"))

    def test_a_change_after_the_user_saw_it_is_reviewed(self):
        self.review("CHANGES", "retry")
        self.with_changes()
        self.factory("design")
        self.answer_design("Change it")
        self.with_changes(reason="Now also with an SMS.")
        self.assertIn(PRINCIPAL, self.factory("next"))

    def test_the_same_design_is_refused(self):
        self.review("CHANGES", "retry")
        self.refused("design-ok", because="the same as before the review")

    def test_every_change_needs_an_eval(self):
        self.review("CHANGES", "retry", "limit")
        self.with_changes()
        self.answer_design()
        self.plan()
        self.refused("plan-ok", because="F2 in fixes.json is not covered by any eval. Add one that shows: A test sees limit.")
        evals = json.loads((self.run_dir / "evals.json").read_text())
        evals["evals"][0]["covers"] += ["F1", "F2"]
        self.run_file("evals.json", evals)
        self.factory("plan-ok")
        self.write("src/app.txt", "new\n")
        self.factory("task-done", "T1")
        self.assertIn("passed by the principal engineer with changes: F1, F2", self.finish())

    def test_a_dropped_change_is_shown_and_needs_no_eval(self):
        self.review("CHANGES", "retry")
        design = json.loads((self.run_dir / "design.json").read_text())
        for dropped in ([{"id": "F1"}], [{"id": "F1", "why": " ", "short": "s"}], [{"id": "F1", "why": "x"}], "F1", {"F1": "x"},
                        [{"id": 1, "why": "x", "short": "s"}]):
            self.run_file("design.json", {**design, "dropped_fixes": dropped})
            self.refused("design-ok", because="must look like")
        self.run_file("design.json", {**design, "dropped_fixes": [{"id": "F9", "why": "x", "short": "s"}]})
        self.refused("design-ok", because="F9, which is not in fixes.json")
        self.design(review_triggers=["security"], dropped_fixes=[{"id": "F1", "why": "The user forbids retries.", "short": "There is no second try."}])
        page = self.factory("design")
        self.assertIn("**F1:** There is no second try.", page)
        self.assertNotIn("forbids", page)
        self.assertIn("**F1:** No retry. Not done, because: The user forbids retries.", (self.run_dir / "design-details.md").read_text())
        self.assertNotIn("Each gets its own test", page)
        self.answer_design()
        self.plan()
        self.factory("plan-ok")

    def test_a_corrected_change_is_reviewed_and_shown_with_both_versions(self):
        self.review("CHANGES", "retry", "limit")
        correction = {"id": "F1", "change": "Retry once.", "why": "Endless retries block the line.", "check": "A test sees 1 retry.",
                      "short": "It tries once more, not forever."}
        self.with_changes(corrected_fixes=[correction])
        self.assertIn("what changed in the design since its last review", self.factory("next"))
        changes = self.factory("design-changes")
        self.assertIn("- F1: Retry once. **Corrected by the orchestrator**, because: Endless retries block the line. "
                      "The principal engineer wrote: Add retry.", changes)
        self.assertNotIn("F2", changes)
        self.review("CHANGES", "log line")
        self.with_changes(corrected_fixes=[correction], reason="With a log line.")
        self.assertIn("Approve this design?", self.factory("next"))
        page = self.factory("design")
        self.assertIn("Passed with changes, which are in this version", page, "the review saw the correction")
        self.assertIn("- **F1:** It tries once more, not forever.\n", page)
        self.assertNotIn("Corrected by the orchestrator", page)
        self.assertIn("Change: Retry once. Test: A test sees 1 retry. **Corrected by the orchestrator**", (self.run_dir / "design-details.md").read_text())
        self.answer_design()
        self.plan()
        self.refused("plan-ok", because="F1 in fixes.json is not covered by any eval. Add one that shows: A test sees 1 retry.")

    def test_a_correction_after_the_last_review_goes_to_the_user_as_unreviewed(self):
        self.review("FAIL")
        self.with_changes()
        self.review("CHANGES", "limit")
        self.with_changes(corrected_fixes=[{"id": "F1", "change": "Limit of 3.", "why": "1 is too few.", "short": "Three tries."}])
        self.assertIn("Approve this design?", self.factory("next"))
        page = self.factory("design")
        self.assertIn("This version has not been reviewed", page)
        self.assertIn("- **F1:** Three tries.", page)

    def test_a_correction_added_later_is_reviewed_too(self):
        self.review("CHANGES", "retry")
        self.with_changes()
        self.assertIn("Approve this design?", self.factory("next"))
        self.with_changes(corrected_fixes=[{"id": "F1", "change": "Retry once.", "why": "Enough.", "short": "One retry."}])
        self.assertIn(PRINCIPAL, self.factory("next"))

    def test_malformed_corrections_are_refused(self):
        self.review("CHANGES", "retry")
        good = {"id": "F1", "change": "x", "why": "y", "short": "s"}
        for corrected, because in (([{"id": "F1", "why": "y"}], "must look like"), ([{**good, "check": ""}], "must look like"),
                                   ([{**good, "short": "word " * 26}], "`short` of F1 has more than 25 words"), ("F1", "must look like"),
                                   ([{**good, "id": "F9"}], "F9, which is not in fixes.json"), ([good, good], "only once")):
            self.run_file("design.json", {**json.loads((self.run_dir / "design.json").read_text()), "corrected_fixes": corrected})
            self.refused("design-ok", because=because)
        self.run_file("design.json", {**json.loads((self.run_dir / "design.json").read_text()), "corrected_fixes": [good],
                                      "dropped_fixes": [{"id": "F1", "why": "x", "short": "s"}]})
        self.refused("design-ok", because="only once")

    def test_long_corrections_leave_the_page_short(self):
        self.review("CHANGES", "retry", "limit")
        long = {"change": "rule " * 200, "why": "reason " * 200, "short": "It tries once more."}
        self.with_changes(corrected_fixes=[{"id": "F1", **long}, {"id": "F2", **long}])
        page = self.factory("design")
        self.assertLess(len(page.split()), 250)

    def test_changes_of_a_second_review_are_added(self):
        self.review("CHANGES", "retry")
        self.with_changes()
        self.factory("request-review")
        self.review("CHANGES", "limit")
        self.with_changes(reason="With a limit.")
        self.assertIn("Approve this design?", self.factory("next"))
        self.assertEqual(["F1", "F2"], [entry["id"] for entry in json.loads((self.run_dir / "fixes.json").read_text())["fixes"]])

    def test_records_that_contradict_themselves_are_refused(self):
        self.report()
        self.refused("record", "design-review", "CHANGES", because="needs")
        for wrong in ({"fixes": [{"problem": "x"}]}, {"fixes": "x"}, [], {"fixes": [{**fix("x"), "check": ""}]}, {"fixes": [1]}):
            self.run_file("design-review/fixes.json", wrong)
            self.refused("record", "design-review", "CHANGES", because="must look like")
        self.run_file("design-review/fixes.json", {"fixes": [fix("retry")]})
        self.refused("record", "design-review", "PASS", because="PASS refused")
        self.assertEqual(2, self.sh("python3", ".factory/factory.py", "record", "verifier", "CHANGES", ok=False).returncode)

    def test_only_the_principal_engineer_writes_changes(self):
        asked, numbered = str(self.run_dir / "design-review/fixes.json"), str(self.run_dir / "fixes.json")
        self.assertTrue(self.allowed("Write", agent=PRINCIPAL, file_path=asked))
        self.assertFalse(self.allowed("Write", agent=ORCHESTRATOR, file_path=asked))
        for agent in (PRINCIPAL, ORCHESTRATOR):
            self.assertFalse(self.allowed("Write", agent=agent, file_path=numbered))
            self.assertFalse(self.allowed("Write", agent=agent, file_path=str(self.run_dir / "reviews/1/report.md")))


class Page(DesignTest):
    """The user approves one short page; everything else is in a file beside it."""

    PAGE = {"builds": "Orders can be exported.", "why": "It reuses the list.", "accepts": ["Exports over 1 GB fail."],
            "could_fail": [{"how": "The list leaves out old orders.", "sign": "Totals differ from the accounts."}],
            "decisions": [{"question": "Who may export?", "recommended": "Only the owner.", "otherwise": "Staff see all prices."}]}

    def test_it_has_what_the_user_decides_on_and_nothing_else(self):
        self.design(page=self.PAGE, contracts="export(path) -> int", risks=["The disk can be full."])
        page = self.factory("design")
        for text in ("Orders can be exported.", "## Recommended: Edit in place\n\nIt reuses the list.", "- Exports over 1 GB fail.",
                     "- **Who may export?** Recommended: Only the owner. Otherwise: Staff see all prices.", "design-details.md. You approve them too."):
            self.assertIn(text, page)
        details = (self.run_dir / "design-details.md").read_text()
        for text in ("export(path) -> int", "The disk can be full.", "Read the text.", "meets the ask"):
            self.assertNotIn(text, page)
            self.assertIn(text, details)

    def test_a_long_or_incomplete_page_is_refused(self):
        self.design()
        design = json.loads((self.run_dir / "design.json").read_text())
        for page, because in ((None, "needs `page`"), ({**self.PAGE, "why": ""}, "needs `page`"), ({**self.PAGE, "accepts": "x"}, "`page.accepts`"),
                              ({**self.PAGE, "accepts": [""]}, "`page.accepts`"), ({**self.PAGE, "decisions": [{"question": "x"}]}, "`page.decisions`"),
                              ({**self.PAGE, "decisions": None}, "`page.decisions`"), ({**self.PAGE, "could_fail": []}, "was not examined"),
                              ({**self.PAGE, "could_fail": [{"how": "x"}]}, "was not examined"), ({**self.PAGE, "builds": "word " * 501}, "the limit is 500")):
            with self.subTest(because):
                self.run_file("design.json", {**design, "page": page})
                self.refused("design-ok", because=because)
        self.run_file("design.json", {**design, "page": {**self.PAGE, "builds": "word " * 470}})
        self.factory("design-ok")

    def test_the_page_argues_against_the_recommendation(self):
        self.design()
        first = json.loads((self.run_dir / "design.json").read_text())["options"][0]
        other = {**first, "name": "New service", "fails_when": "nobody operates it"}
        self.run_file("design.json", {**json.loads((self.run_dir / "design.json").read_text()), "options": [first, other], "page": self.PAGE})
        self.refused("design-ok", because="'New service' needs `better_if`")
        self.run_file("design.json", {**json.loads((self.run_dir / "design.json").read_text()), "options": [{**first, "fails_when": " "}]})
        self.refused("design-ok", because="'Edit in place' needs `fails_when`")
        self.design(options=[first, {**other, "better_if": "Ten teams need it."}], page=self.PAGE)
        page = self.factory("design")
        self.assertIn("## How this could fail\n\n- The list leaves out old orders. First sign: Totals differ from the accounts.", page)
        self.assertIn("## When another option would be better\n\n- **New service:** Ten teams need it.", page)
        self.assertIn("- **Fails when:** nobody operates it", (self.run_dir / "design-details.md").read_text())

    def test_a_design_from_an_older_engine_gets_a_page_first(self):
        self.design()
        design = json.loads((self.run_dir / "design.json").read_text())
        self.run_file("design.json", {key: value for key, value in design.items() if key != "page"})
        state = self.state()
        state["design"]["checked"] = self.hash_of_design()
        self.run_file("state.json", state)
        self.refused("design", because="to add `page` to design.json")

    def hash_of_design(self):
        import hashlib
        text = hashlib.sha256()
        for name in ("requirements.md", "design.json"):
            text.update(name.encode() + b"\0" + (self.run_dir / name).read_bytes() + b"\0")
        return text.hexdigest()[:12]

    def test_a_question_of_the_principal_engineer_reaches_the_user(self):
        self.design(review_triggers=["security"])
        self.run_file("design-review/report.md", f"Design: {self.design_hash()}\nGood.\n\n## For your decision\n\nAn export costs 1 cent.\n\n## Notes\n\nNone of it matters.\n")
        self.factory("record", "design-review", "PASS")
        page = self.factory("design")
        self.assertIn("**The principal engineer leaves this to you:**\n\nAn export costs 1 cent.\n", page)
        self.assertNotIn("None of it matters", page)
        self.run_file("requirements.md", "- AC1: app says new\n- AC2: other is untouched\n- AC3: an export may cost 1 cent\n")
        self.design(review_triggers=["security"], reason="As the user answered.")
        self.assertNotIn("leaves this to you", self.factory("design"))

    def test_the_second_reviewer_sees_changes_of_the_page(self):
        self.design(page=self.PAGE, review_triggers=["security"])
        self.review("FAIL")
        self.design(page={**self.PAGE, "accepts": ["Exports over 2 GB fail."]}, review_triggers=["security"])
        self.assertIn("-- Exports over 1 GB fail.\n+- Exports over 2 GB fail.", self.factory("design-changes"))


class Validation(DesignTest):
    def test_incomplete_designs_are_refused(self):
        option = {"name": "A", "summary": "s", "tradeoffs": {"correctness": "x"}}
        for changes, because in (({"reason": ""}, "`reason`"), ({"options": []}, "`options`"), ({"options": [option]}, "tradeoffs"),
                                 ({"recommended": "B"}, "`recommended`"), ({"single_option_reason": ""}, "single_option_reason"),
                                 ({"review_triggers": 1}, "list of strings"), ({"review_triggers": [{}]}, "list of strings"),
                                 ({"review_triggers": ["vibes"]}, "vibes"), ({"files": "src"}, "`files`")):
            with self.subTest(changes=changes):
                self.run_file("design.json", {**json.loads(self.design_text()), **changes})
                self.refused("design-ok", because=because)

    def design_text(self):
        self.design()
        return (self.run_dir / "design.json").read_text()


if __name__ == "__main__":
    unittest.main()
