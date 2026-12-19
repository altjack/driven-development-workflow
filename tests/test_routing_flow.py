import json
import unittest
from pathlib import Path
from unittest import mock

import feature_flow
from routing_case import RoutingCase


class RoutingFlowTest(RoutingCase):
    """The runner must never call a model other than the one the user asked for."""

    def test_override_drives_the_run_and_disables_fallbacks(self):
        self.models(docs_author="codex/my-author")
        self.failing = {"author"}
        result = self.run_requirements()
        self.assertEqual(self.calls, [("author", "my-author")])
        self.assertEqual(result["status"], "needs_user")
        self.assertTrue(self.state()["custom_routing"])
        portable = self.feature_dir / ".feature-flow" / "state.json"
        self.assertTrue(json.loads(portable.read_text())["custom_routing"])
        routing = feature_flow.inspect_repo(self.repo)["routing"]
        self.assertEqual(routing["author"]["model"], "my-author")

    def test_started_gate_keeps_routes_until_retry_primary(self):
        self.models(docs_author="codex/my-author")
        self.failing = {"author"}
        self.run_requirements()
        self.models(docs_author="codex/other-author")
        self.run_requirements()
        self.assertEqual(self.state()["author_model"], "my-author")
        feature_flow.retry_provider(self.repo, primary=True)
        self.assertEqual(self.state()["author_model"], "other-author")
        (self.repo / ".feature-flow.json").unlink()
        result = self.run_requirements()
        self.assertEqual(self.calls[-1], ("author", "other-author"))
        self.assertEqual(result["status"], "needs_user")

    def test_reopen_requirements_uses_the_project_override(self):
        self.models(docs_author="codex/my-author")
        self.assertEqual(self.run_requirements()["status"], "accepted")
        feature_flow.reopen_requirements(self.repo, "cambio")
        self.assertEqual(self.state()["author_model"], "my-author")
        self.assertTrue(self.state()["custom_routing"])

    def test_reopen_code_uses_the_project_override(self):
        base = self.commit_base()
        self.models(code_author="codex/my-coder")
        state_file = self.state_file()
        observed = feature_flow.inspect_repo(self.repo)
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(
            json.dumps(
                {
                    "version": 1,
                    "repo": observed["repo"],
                    "branch": observed["branch"],
                    "unit": "validation.md",
                    "status": "needs_user",
                    "phase": "author_needed",
                    "base_commit": base,
                    "accepted_code_hash": feature_flow.code_hash(self.repo, base),
                    "findings": [{"id": "V1", "owner": "author", "issue": "x"}],
                }
            )
        )
        feature_flow.reopen_code(self.repo, "V1")
        self.assertEqual(self.state()["author_model"], "my-coder")
        self.assertTrue(self.state()["custom_routing"])

    def test_dry_run_shows_flag_over_project_and_writes_nothing(self):
        self.models(docs_author="codex/from-file")
        output = self.cli("run", "--dry-run", "--author", "codex/from-flag")
        self.assertEqual(output["routing"]["author"]["model"], "from-flag")
        self.assertEqual(output["next"]["model"], "from-flag")
        self.assertFalse(Path(output["state_dir"]).exists())

    def test_cli_run_flag_reaches_the_runner(self):
        self.cli("run", "--fake", "--author", "codex/from-flag")
        self.assertEqual(self.state()["author_model"], "from-flag")

    def test_flag_is_saved_while_needs_user_and_resets_only_that_session(self):
        self.models(docs_reviewer="claude/first-reviewer")
        self.failing = {"reviewer"}
        self.run_requirements()
        self.run_requirements(flags={"reviewer": "claude/new-reviewer"})
        self.assertEqual(self.state()["reviewer_model"], "new-reviewer")
        self.assertIsNotNone(self.state()["author_session"])
        routing = feature_flow.inspect_repo(self.repo, flags={"author": "codex/shown"})["routing"]
        self.assertEqual(
            (routing["author"]["model"], routing["reviewer"]["model"]),
            ("shown", "new-reviewer"),
        )
        self.run_requirements(flags={"author": "codex/new-author"})
        self.assertIsNone(self.state()["author_session"])
        self.assertTrue(self.state()["custom_routing"])

    def test_conflicting_flag_leaves_state_untouched(self):
        self.models(docs_reviewer="claude/first-reviewer")
        self.failing = {"reviewer"}
        self.run_requirements()
        state_file = self.state_file()
        before, calls = state_file.read_bytes(), list(self.calls)
        with self.assertRaisesRegex(ValueError, "different models"):
            self.run_requirements(flags={"author": "codex/first-reviewer"})
        self.assertEqual(state_file.read_bytes(), before)
        self.assertEqual(self.calls, calls)

    def test_flag_does_not_relabel_a_pending_review(self):
        def needs_decision(model, effort, prompt, cwd, session_id=None):
            request = json.loads(prompt)
            if request["CONTROL"]["role"] == "author":
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)
            finding = {"id": "V1", "severity": "major", "owner": "user", "issue": "Decidi"}
            return {
                "session_id": "review-session",
                "response": {
                    "status": "needs_user",
                    "reviewed_hash": request["TARGET"]["hash"],
                    "findings": [finding],
                },
            }

        real_write = feature_flow.write_json

        def crash_before_final_state(path, value):
            if value.get("finding", {}).get("id") == "V1" and "pending_review" not in value:
                raise KeyboardInterrupt
            real_write(path, value)

        with mock.patch.object(
            feature_flow.run_context, "write_json", side_effect=crash_before_final_state
        ), self.assertRaises(KeyboardInterrupt):
            feature_flow.run_artifact(self.repo, "requirements.md", needs_decision)
        reviewer = self.state()["reviewer_model"]
        feature_flow.run_artifact(
            self.repo, "requirements.md", needs_decision,
            flags={"reviewer": "claude/new-reviewer"},
        )
        ledger = (self.feature_dir / "review-ledger.md").read_text()
        self.assertIn(f"reviewer_model: {reviewer}", ledger)
        self.assertNotIn("new-reviewer", ledger)
        self.assertEqual(self.state()["reviewer_model"], "new-reviewer")

    def test_accepted_gate_that_runs_again_uses_the_current_configuration(self):
        self.assertEqual(self.run_requirements()["status"], "accepted")
        self.models(docs_reviewer="claude/my-reviewer")
        requirements = self.feature_dir / "requirements.md"
        requirements.write_text(requirements.read_text() + "\nUna riga in più.\n")
        shown = self.cli("run", "--dry-run")["routing"]["reviewer"]["model"]
        self.calls.clear()
        self.run_requirements()
        self.assertEqual((shown, self.calls[0]), ("my-reviewer", ("reviewer", "my-reviewer")))
        self.assertTrue(self.state()["custom_routing"])

    def test_flag_on_a_completed_workflow_changes_nothing(self):
        self.commit_base()
        for _ in range(3):
            feature_flow.run_docs(self.repo, feature_flow.run_fake)
        feature_flow.resolve_finding(self.repo, "code_commit", "leave uncommitted")
        for _ in range(2):
            feature_flow.run_docs(self.repo, feature_flow.run_fake)
        feature_flow.resolve_finding(self.repo, "commit_artifacts", "leave uncommitted")
        feature_flow.run_docs(self.repo, feature_flow.run_fake)
        self.assertEqual(feature_flow.inspect_repo(self.repo)["state"], "completed")
        before = self.state_file().read_bytes()
        self.cli("run", "--fake", "--author", "codex/too-late")
        self.assertEqual(self.state_file().read_bytes(), before)

    def test_invalid_model_is_rejected_even_where_no_gate_runs(self):
        feature_flow.git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        for mode in ("--dry-run", "--fake"):
            with self.subTest(mode=mode):
                self.cli("run", mode, "--author", "pippo", code=2)
        with self.assertRaisesRegex(ValueError, "--author"):
            self.run_requirements(flags={"author": "pippo"})
        self.assertEqual(self.cli("run", "--dry-run", "--author", "codex/x")["state"], "idle")
        self.models(docs_author="pippo")
        self.cli("run", "--dry-run", code=2)


if __name__ == "__main__":
    unittest.main()
