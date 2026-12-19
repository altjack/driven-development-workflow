import contextlib
import copy
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import feature_flow


class FeatureFlowTest(unittest.TestCase):
    def test_bootstrap_creates_structure_and_requires_each_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
            (repo / "README.md").write_text("# Example\n")
            calls = []

            def provider(artifact, prompt):
                calls.append((artifact.name, prompt))
                artifact.write_text(f"# {artifact.stem}\n")

            mission = feature_flow.bootstrap_project(repo, provider=provider)
            self.assertEqual((mission["status"], mission["artifact"]), ("needs_user", "specs/mission.md"))
            self.assertTrue((repo / "specs" / "features").is_dir())
            self.assertIn("README.md", calls[0][1])
            self.assertNotIn("Fase", (repo / "specs" / "roadmap.md").read_text())
            self.assertEqual(feature_flow.bootstrap_project(repo)["status"], "needs_user")
            self.assertEqual(feature_flow.bootstrap_project(repo, approve=True)["status"], "approved")
            tech = feature_flow.bootstrap_project(repo, provider=provider)
            self.assertEqual((tech["status"], tech["artifact"]), ("needs_user", "specs/tech-stack.md"))
            self.assertEqual(feature_flow.bootstrap_project(repo, approve=True)["status"], "approved")
            self.assertEqual(feature_flow.bootstrap_project(repo)["status"], "ready")

    def test_safe_code_path_excludes_generated_next_output(self):
        self.assertFalse(feature_flow.safe_code_path("web/.next/dev/static/chunk.js"))
        self.assertFalse(feature_flow.safe_code_path(".cursor/debug.log"))
        self.assertFalse(feature_flow.safe_code_path("graphify-out/graph.json"))
        self.assertTrue(feature_flow.safe_code_path("web/app/page.tsx"))

    def test_requirements_state_machine_and_dry_run_are_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, feature_dir = self._repo(directory)

            before = self._files(repo)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(
                    feature_flow.main(["run", "--repo", str(repo), "--dry-run"]), 0
                )
            self.assertEqual(feature_flow.inspect_repo(repo)["next"]["action"], "author")
            self.assertEqual(before, self._files(repo))
            self.assertLess(len(output.getvalue().encode()), 1024)
            self.assertFalse(Path(json.loads(output.getvalue())["state_dir"]).exists())

            requirements = feature_dir / "requirements.md"
            requirements.write_text(
                "# Requirements\n## Problema\nTest\n## Scope\nTest\n"
                "## Decisioni di design\nTest\n"
                + "\n".join(f"Detail {number}" for number in range(20))
                + "\n"
            )
            review = feature_flow.inspect_repo(repo)
            self.assertEqual(review["next"]["action"], "reviewer")

            target_hash = feature_flow.sha256(requirements)
            (feature_dir / "review-ledger.md").write_text(
                "## requirements.md - round 1\n"
                "artifact: requirements.md\n"
                f"target_hash: {target_hash}\n"
                "### Decision\n"
                "status: accepted\n"
                f"accepted_hash: {target_hash}\n"
                "open_items: none\n"
            )
            self.assertEqual(
                feature_flow.inspect_repo(repo, "requirements.md")["state"],
                "requirements_accepted",
            )
            self.assertEqual(feature_flow.inspect_repo(repo)["state"], "plan_authoring")

    def test_plan_slice_uses_accepted_requirements_and_new_sessions(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            calls = []

            def provider(model, effort, prompt, cwd, session_id=None):
                request = json.loads(prompt)
                calls.append(
                    (request["CONTRACT"]["unit"], request["CONTROL"]["role"], session_id)
                )
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                requirements_result = feature_flow.run_docs(repo, provider)
                state_file = Path(requirements_result["state_dir"]) / "state.json"
                requirements_state = json.loads(state_file.read_text())
                next_step = feature_flow.inspect_repo(repo)
                plan_result = feature_flow.run_docs(repo, provider)
                plan_state = json.loads(state_file.read_text())

            self.assertEqual(requirements_result["unit"], "requirements.md")
            self.assertEqual(next_step["next"]["unit"], "plan.md")
            self.assertEqual((plan_result["status"], plan_result["unit"]), ("accepted", "plan.md"))
            self.assertTrue(feature_flow.has_real_plan(feature_dir / "plan.md"))
            self.assertEqual(
                calls,
                [
                    ("requirements.md", "author", None),
                    ("requirements.md", "reviewer", None),
                    ("plan.md", "author", None),
                    ("plan.md", "reviewer", None),
                ],
            )
            sessions = {
                requirements_state["author_session"],
                requirements_state["reviewer_session"],
                plan_state["author_session"],
                plan_state["reviewer_session"],
            }
            self.assertEqual(len(sessions), 4)
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertIn("## requirements.md - round 1", ledger)
            self.assertIn("## plan.md - round 1", ledger)

    def test_plan_cannot_start_before_requirements_are_accepted(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, _ = self._repo(directory)
            with self.assertRaisesRegex(ValueError, "requires accepted requirements"):
                feature_flow.run_artifact(repo, "plan.md", feature_flow.run_fake)
            with self.assertRaisesRegex(ValueError, "requires accepted code"):
                feature_flow.run_artifact(repo, "validation.md", feature_flow.run_fake)

    def test_code_and_e2e_slices_hash_targets_and_keep_new_sessions(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            config = feature_flow.load_config()
            code_config = config["code"]
            e2e_config = config["e2e"]
            (repo / "app.py").write_text("VALUE = 1\n")
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=Feature Flow Test",
                    "-c",
                    "user.email=test@example.invalid",
                    "commit",
                    "-m",
                    "base",
                ],
                check=True,
                capture_output=True,
            )
            base_commit = feature_flow.git(repo, "rev-parse", "HEAD")
            code_calls = []
            code_prompts = []
            e2e_calls = []
            e2e_prompts = []

            def provider(model, effort, prompt, cwd, session_id=None):
                request = json.loads(prompt)
                if request["CONTRACT"]["unit"] == "code":
                    code_calls.append((request["CONTROL"]["role"], model, effort, session_id))
                    code_prompts.append(prompt)
                    if request["CONTROL"]["role"] == "reviewer":
                        self.assertEqual(feature_flow.git(repo, "rev-parse", "HEAD"), base_commit)
                elif request["CONTRACT"]["unit"] == "validation.md":
                    e2e_calls.append((request["CONTROL"]["role"], model, effort, session_id))
                    e2e_prompts.append(prompt)
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                feature_flow.run_docs(repo, provider)
                plan_result = feature_flow.run_docs(repo, provider)
                plan_state = json.loads(
                    (Path(plan_result["state_dir"]) / "state.json").read_text()
                )
                (repo / ".env.local").write_text("SECRET=do-not-copy\n")
                next_step = feature_flow.inspect_repo(repo)
                pending_code_commit = feature_flow.run_docs(repo, provider)
                head_before_code_commit = feature_flow.git(repo, "rev-parse", "HEAD")
                staged_before_code_commit = feature_flow.git(repo, "diff", "--cached", "--name-only")
                pending_code_status = feature_flow.inspect_repo(repo)
                feature_flow.resolve_finding(repo, "code_commit", "commit")
                result = feature_flow.run_docs(repo, provider)
                state = json.loads((Path(result["state_dir"]) / "state.json").read_text())
                code_commit_files = feature_flow.git(
                    repo, "show", "--format=", "--name-only", "HEAD"
                ).splitlines()
                validation_step = feature_flow.inspect_repo(repo)
                validation_result = feature_flow.run_docs(repo, provider)
                validation_state = json.loads(
                    (Path(result["state_dir"]) / "state.json").read_text()
                )
                pending_commit_status = feature_flow.inspect_repo(repo)
                tracked_before_consent = set(
                    feature_flow.git(repo, "ls-files", "specs/features").splitlines()
                )
                feature_flow.resolve_finding(repo, "commit_artifacts", "commit")
                validation_result = feature_flow.run_docs(repo, provider)
                final_status = feature_flow.inspect_repo(repo)
                portable_relative = str(
                    (feature_dir / ".feature-flow" / "state.json").relative_to(repo)
                )
                committed_portable = json.loads(
                    feature_flow.git(repo, "show", f"HEAD:{portable_relative}")
                )
                artifact_status = feature_flow.git(
                    repo, "status", "--porcelain", "--", str(feature_dir.relative_to(repo))
                )
                fake_change = repo / "feature-flow-fake-change.txt"
                fake_change.write_text(fake_change.read_text() + "tampered\n")
                regressed_status = feature_flow.inspect_repo(repo)

            self.assertEqual(next_step["next"]["unit"], "code")
            self.assertEqual(
                next_step["routing"]["author"]["model"],
                code_config["author"]["model"],
            )
            self.assertEqual(
                (pending_code_commit["status"], pending_code_commit["finding"]),
                ("needs_user", "code_commit"),
            )
            self.assertEqual(head_before_code_commit, base_commit)
            self.assertEqual(staged_before_code_commit, "")
            self.assertEqual(pending_code_status["operational"]["finding"], "code_commit")
            self.assertEqual((result["status"], result["unit"], result["review_round"]), ("accepted", "code", 1))
            self.assertEqual(result["base_commit"], base_commit)
            self.assertNotEqual(result["result_commit"], base_commit)
            self.assertEqual(result["code_commit"]["status"], "committed")
            self.assertEqual(code_commit_files, ["feature-flow-fake-change.txt"])
            self.assertEqual(result["diff_hash"], state["target_hash"])
            self.assertEqual(result["tests_run"], 1)
            self.assertLess(len(json.dumps(result).encode()), 1024)
            self.assertEqual(
                code_calls,
                [
                    (
                        "author",
                        code_config["author"]["model"],
                        code_config["author"]["effort"],
                        None,
                    ),
                    (
                        "reviewer",
                        code_config["reviewer"]["model"],
                        code_config["reviewer"]["effort"],
                        None,
                    ),
                ],
            )
            self.assertNotIn("do-not-copy", "".join(code_prompts))
            self.assertNotIn(state["author_session"], {plan_state["author_session"], plan_state["reviewer_session"]})
            self.assertNotEqual(state["author_session"], state["reviewer_session"])
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertIn("## code - round 1", ledger)
            self.assertIn(f"base_commit: {base_commit}", ledger)
            self.assertIn(f"diff_hash: {result['diff_hash']}", ledger)
            self.assertIn("python3 -m unittest: passed", ledger)
            self.assertIn("artifact: workflow-code-commit", ledger)
            self.assertIn("answer: commit", ledger)
            self.assertEqual(validation_step["next"]["unit"], "validation.md")
            self.assertEqual(
                validation_step["routing"]["author"]["model"],
                e2e_config["author"]["model"],
            )
            self.assertEqual(
                (validation_result["status"], validation_result["unit"], validation_result["tests_run"]),
                ("accepted", "validation.md", 1),
            )
            self.assertEqual(pending_commit_status["state"], "needs_user")
            self.assertEqual(
                pending_commit_status["operational"]["finding"],
                "commit_artifacts",
            )
            self.assertEqual(tracked_before_consent, set())
            self.assertEqual(validation_result["artifact_commit"]["status"], "committed")
            self.assertEqual(
                feature_flow.git(repo, "show", "--format=", "--name-only", "HEAD").splitlines(),
                [
                    str(
                        (
                            feature_dir / ".feature-flow" / "state.json"
                        ).relative_to(repo)
                    ),
                    str((feature_dir / "plan.md").relative_to(repo)),
                    str((feature_dir / "requirements.md").relative_to(repo)),
                    str((feature_dir / "review-ledger.md").relative_to(repo)),
                    str((feature_dir / "validation.md").relative_to(repo)),
                ],
            )
            self.assertTrue(feature_flow.has_real_validation(feature_dir / "validation.md"))
            self.assertEqual(
                e2e_calls,
                [
                    (
                        "author",
                        e2e_config["author"]["model"],
                        e2e_config["author"]["effort"],
                        None,
                    ),
                    (
                        "reviewer",
                        e2e_config["reviewer"]["model"],
                        e2e_config["reviewer"]["effort"],
                        None,
                    ),
                ],
            )
            self.assertNotIn("do-not-copy", "".join(e2e_prompts))
            self.assertIn("accepted-code.diff", e2e_prompts[0])
            self.assertNotIn(
                validation_state["author_session"],
                {state["author_session"], state["reviewer_session"]},
            )
            self.assertNotEqual(
                validation_state["author_session"], validation_state["reviewer_session"]
            )
            self.assertEqual(final_status["state"], "completed")
            self.assertEqual(final_status["next"], {"action": "none"})
            self.assertEqual(
                (committed_portable["status"], committed_portable["phase"]),
                ("accepted", "closed"),
            )
            self.assertEqual(artifact_status, "")
            self.assertEqual(regressed_status["next"]["unit"], "code")
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertIn("## validation.md - round 1", ledger)
            self.assertLess(len(json.dumps(validation_result).encode()), 1024)

    def test_code_commit_can_be_left_uncommitted_after_consent(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)
            (repo / "app.py").write_text("VALUE = 1\n")
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "base"], check=True)

            with mock.patch.dict(os.environ, {"HOME": home}):
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.run_docs(repo, feature_flow.run_fake)
                pending = feature_flow.run_docs(repo, feature_flow.run_fake)
                head_before = feature_flow.git(repo, "rev-parse", "HEAD")
                staged_before = feature_flow.git(repo, "diff", "--cached", "--name-only")
                feature_flow.resolve_finding(repo, "code_commit", "leave uncommitted")
                accepted = feature_flow.run_docs(repo, feature_flow.run_fake)

            self.assertEqual((pending["status"], pending["finding"]), ("needs_user", "code_commit"))
            self.assertEqual(staged_before, "")
            self.assertEqual(feature_flow.git(repo, "rev-parse", "HEAD"), head_before)
            self.assertEqual(feature_flow.git(repo, "diff", "--cached", "--name-only"), "")
            self.assertEqual((accepted["status"], accepted["code_commit"]), ("accepted", {"status": "skipped"}))
            self.assertIn(
                "feature-flow-fake-change.txt",
                feature_flow.git(repo, "status", "--porcelain").split(),
            )

    def test_run_commit_auto_preauthorizes_code_and_artifact_commits(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            (repo / "app.py").write_text("VALUE = 1\n")
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "base"],
                check=True,
                capture_output=True,
            )
            base_commit = feature_flow.git(repo, "rev-parse", "HEAD")

            with mock.patch.dict(os.environ, {"HOME": home}):
                feature_flow.run_docs(repo, feature_flow.run_fake, commit_policy="auto")
                feature_flow.run_docs(repo, feature_flow.run_fake, commit_policy="auto")
                code_result = feature_flow.run_docs(
                    repo, feature_flow.run_fake, commit_policy="auto"
                )
                validation_result = feature_flow.run_docs(
                    repo, feature_flow.run_fake, commit_policy="auto"
                )
                final_status = feature_flow.inspect_repo(repo)
                portable_relative = str(
                    (feature_dir / ".feature-flow" / "state.json").relative_to(repo)
                )
                committed_portable = json.loads(
                    feature_flow.git(repo, "show", f"HEAD:{portable_relative}")
                )

            self.assertEqual(
                (code_result["status"], code_result["code_commit"]["status"]),
                ("accepted", "committed"),
            )
            self.assertNotEqual(code_result["result_commit"], base_commit)
            self.assertEqual(
                (validation_result["status"], validation_result["artifact_commit"]["status"]),
                ("accepted", "committed"),
            )
            self.assertEqual(final_status["state"], "completed")
            self.assertEqual(
                (committed_portable["status"], committed_portable["phase"]),
                ("accepted", "closed"),
            )
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertEqual(ledger.count("source: run --commit auto"), 2)
            self.assertIn("artifact: workflow-code-commit", ledger)
            self.assertIn("artifact: workflow-artifacts", ledger)

    def test_run_commit_auto_resumes_a_pending_commit_decision(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            (repo / "app.py").write_text("VALUE = 1\n")
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "base"],
                check=True,
                capture_output=True,
            )

            with mock.patch.dict(os.environ, {"HOME": home}):
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.run_docs(repo, feature_flow.run_fake)
                pending = feature_flow.run_docs(repo, feature_flow.run_fake)
                resumed = feature_flow.run_docs(
                    repo, feature_flow.run_fake, commit_policy="auto"
                )

            self.assertEqual(
                (pending["status"], pending["finding"]), ("needs_user", "code_commit")
            )
            self.assertEqual(
                (resumed["status"], resumed["code_commit"]["status"]),
                ("accepted", "committed"),
            )
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertEqual(ledger.count("source: run --commit auto"), 1)

    def test_fake_provider_resumes_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request = json.dumps(
                {
                    "CONTROL": {"role": "reviewer"},
                    "TARGET": {"path": "requirements.md", "hash": "sha256:test"},
                }
            )
            first = feature_flow.run_fake("fake-model", "high", request, root)
            resumed = feature_flow.run_fake(
                "fake-model", "high", request, root, first["session_id"]
            )
            self.assertEqual(resumed["session_id"], first["session_id"])

    def test_consumer_checks_are_executed_and_recorded(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            (repo / "app.py").write_text("VALUE = 1\n")
            (repo / ".feature-flow.json").write_text(
                json.dumps(
                    {
                        "checks": {
                            "code": [
                                {
                                    "name": "portable-check",
                                    "command": [sys.executable, "-c", "print('checked')"],
                                }
                            ]
                        }
                    }
                )
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "add", "app.py", ".feature-flow.json"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "base"],
                check=True,
                capture_output=True,
            )

            with mock.patch.dict(os.environ, {"HOME": home}):
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.resolve_finding(repo, "code_commit", "commit")
                result = feature_flow.run_docs(repo, feature_flow.run_fake)
                state = json.loads(
                    (Path(result["state_dir"]) / "state.json").read_text()
                )

            self.assertEqual(result["status"], "accepted")
            self.assertEqual(result["verified_checks"], 1)
            self.assertEqual(state["verified_checks"][0]["status"], "passed")
            self.assertEqual(
                Path(state["verified_checks"][0]["logs"]["stdout"]).read_text(),
                "checked\n",
            )
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertIn("declared_tests:", ledger)
            self.assertIn("verified_checks:", ledger)

            (repo / ".feature-flow.json").write_text(
                '{"checks":{"code":[{"name":"bad","command":"shell text"}]}}'
            )
            with self.assertRaisesRegex(ValueError, "check command"):
                feature_flow.consumer_checks(repo, "code")

    def test_failed_checks_retry_author_before_review_and_stop_at_limit(self):
        for unit in ("code", "validation.md"):
            for recovers in (True, False):
                with self.subTest(unit=unit, recovers=recovers), tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as state_home, mock.patch.object(Path, "home", return_value=Path(state_home)):
                    repo, feature_dir = self._repo(directory)
                    target = repo / "feature-flow-fake-change.txt" if unit == "code" else feature_dir / "validation.md"
                    command = [sys.executable, "-c", f"from pathlib import Path; import sys; print('check diagnostic'); sys.exit(0 if 'CHECK_FIXED' in Path({str(target)!r}).read_text() else 1)"]
                    (repo / ".feature-flow.json").write_text(json.dumps({"checks": {
                        "code" if unit == "code" else "validation": [{"name": "repair", "command": command}]
                    }}))
                    feature_flow.git(repo, "add", ".feature-flow.json")
                    feature_flow.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "base")
                    feature_flow.run_docs(repo, feature_flow.run_fake)
                    feature_flow.run_docs(repo, feature_flow.run_fake)
                    if unit == "validation.md":
                        feature_flow.run_docs(repo, feature_flow.run_fake)
                        feature_flow.resolve_finding(repo, "code_commit", "leave uncommitted")
                        result = feature_flow.run_docs(repo, feature_flow.run_fake)
                        self.assertEqual(result["checks_status"], "not_configured")
                    authors, reviewers = [], []

                    def provider(model, effort, prompt, cwd, session_id=None):
                        request = json.loads(prompt)
                        if request["CONTROL"]["role"] == "author":
                            authors.append(request)
                            if len(authors) > 1:
                                finding = request["OPEN FINDINGS"][-1]
                                self.assertEqual(finding["id"], "consumer_check_failed")
                                check = json.loads(finding["evidence"])[0]
                                self.assertEqual(check["command"], command)
                                self.assertEqual(check["exit_code"], 1)
                                self.assertEqual(Path(check["logs"]["stdout"]).read_text(), "check diagnostic\n")
                        else:
                            reviewers.append(request)
                            self.assertIn("CHECK_FIXED", target.read_text())
                        response = feature_flow.run_fake(model, effort, prompt, cwd, session_id)
                        if request["CONTROL"]["role"] == "author" and recovers and len(authors) == 2:
                            target.write_text(target.read_text() + "\nCHECK_FIXED\n")
                        return response

                    if not recovers:
                        def interrupted_provider(model, effort, prompt, cwd, session_id=None):
                            if json.loads(prompt)["CONTROL"]["role"] == "author" and len(authors) == 1:
                                raise KeyboardInterrupt
                            return provider(model, effort, prompt, cwd, session_id)

                        with self.assertRaises(KeyboardInterrupt):
                            feature_flow.run_docs(repo, interrupted_provider)
                        checkpoint = json.loads((feature_dir / feature_flow.PORTABLE_STATE).read_text())
                        self.assertEqual(checkpoint["check_retries"], 1)
                    result = feature_flow.run_docs(repo, provider)
                    state_path = Path(result["state_dir"]) / "state.json"
                    state = json.loads(state_path.read_text())
                    self.assertEqual(len(authors), 2 if recovers else 3)
                    self.assertEqual(len(reviewers), 1 if recovers else 0)
                    self.assertEqual(result["checks_status"], "passed" if recovers else "failed")
                    self.assertEqual(result["finding"], ("code_commit" if unit == "code" else "commit_artifacts") if recovers else "consumer_check_failed")
                    logs = [check["logs"]["stdout"] for check in state["verified_checks"]]
                    self.assertEqual(len(set(logs)), len(authors))
                    self.assertTrue(all(Path(log).read_text() == "check diagnostic\n" for log in logs))
                    portable = json.loads(feature_flow.portable_state_path(repo, state["branch"]).read_text())
                    self.assertEqual(portable["check_retries"], 1 if recovers else 2)
                    if not recovers:
                        feature_flow.run_docs(repo, provider)
                        self.assertEqual(len(authors), 3)
                        if unit == "validation.md":
                            reopened = feature_flow.reopen_code(repo, "consumer_check_failed")
                            self.assertEqual(reopened["unit"], "code")

    def test_failed_validation_check_that_changes_code_stops_without_retry(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as state_home, mock.patch.object(Path, "home", return_value=Path(state_home)):
            repo, _ = self._repo(directory)
            feature_flow.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "base")
            for _ in range(3):
                feature_flow.run_docs(repo, feature_flow.run_fake)
            feature_flow.resolve_finding(repo, "code_commit", "leave uncommitted")
            feature_flow.run_docs(repo, feature_flow.run_fake)

            def mutate_code(root, unit, run_dir):
                (root / "feature-flow-fake-change.txt").write_text("unexpected change\n")
                return [{"name": "mutating-check", "status": "failed"}]

            with mock.patch.object(feature_flow.run_author, "run_consumer_checks", side_effect=mutate_code) as checks:
                result = feature_flow.run_docs(repo, feature_flow.run_fake)
            self.assertEqual(result["finding"], "consumer_check_changed_code")
            self.assertEqual(result["review_round"], 0)
            self.assertEqual(checks.call_count, 1)

    def test_artifact_commit_can_be_skipped_after_consent(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            (repo / "app.py").write_text("VALUE = 1\n")
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "base"],
                check=True,
                capture_output=True,
            )

            with mock.patch.dict(os.environ, {"HOME": home}):
                for _ in range(3):
                    result = feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.resolve_finding(repo, "code_commit", "commit")
                feature_flow.run_docs(repo, feature_flow.run_fake)
                result = feature_flow.run_docs(repo, feature_flow.run_fake)
                self.assertEqual((result["status"], result["finding"]), ("needs_user", "commit_artifacts"))
                feature_flow.resolve_finding(
                    repo, "commit_artifacts", "leave uncommitted"
                )
                result = feature_flow.run_docs(repo, feature_flow.run_fake)

            self.assertEqual(result["status"], "accepted")
            self.assertEqual(result["artifact_commit"], {"status": "skipped"})
            self.assertEqual(
                feature_flow.git(repo, "ls-files", str(feature_dir.relative_to(repo))),
                "",
            )

    def test_fake_loop_persists_logs_and_accepts(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            completed = subprocess.run(
                [sys.executable, "-m", "feature_flow", "run", "--repo", str(repo), "--fake"],
                text=True,
                capture_output=True,
                env={**os.environ, "HOME": home},
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)

            result = json.loads(completed.stdout)
            requirements = feature_dir / "requirements.md"
            state_dir = Path(result["state_dir"])
            self.assertEqual((result["status"], result["review_round"]), ("accepted", 1))
            self.assertTrue(feature_flow.has_real_requirements(requirements))
            state = json.loads((state_dir / "state.json").read_text())
            self.assertNotEqual(state["author_session"], state["reviewer_session"])
            self.assertNotIn("session", completed.stdout)
            self.assertTrue(
                feature_flow.gate_accepted(
                    feature_dir / "review-ledger.md", requirements, feature_flow.sha256(requirements)
                )
            )
            self.assertEqual(len(list((state_dir / "runs" / result["run_id"]).glob("*.json"))), 2)
            self.assertLess(len(completed.stdout.encode()), 1024)
            with mock.patch.dict(os.environ, {"HOME": home}):
                resumed = feature_flow.run_artifact(repo, "requirements.md")
            self.assertEqual(
                (resumed["status"], resumed["review_round"], resumed["run_id"]),
                ("accepted", 1, result["run_id"]),
            )

    def test_three_reviews_stop_without_a_fourth(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)
            reviews = 0

            def provider(model, effort, prompt, cwd, session_id=None):
                nonlocal reviews
                request = json.loads(prompt)
                if request["CONTROL"]["role"] == "author":
                    return feature_flow.run_fake(model, effort, prompt, cwd, session_id)
                reviews += 1
                return {
                    "provider": "fake",
                    "model": model,
                    "effort": effort,
                    "session_id": session_id or "review-session",
                    "response": {
                        "status": "needs_changes",
                        "reviewed_hash": request["TARGET"]["hash"],
                        "findings": [{"id": "C1", "severity": "major", "issue": "revise"}],
                    },
                    "returncode": 0,
                }

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)
                status = feature_flow.inspect_repo(repo)
                with self.assertRaisesRegex(ValueError, "cannot be resumed"):
                    feature_flow.resolve_finding(repo, "C1", "Esegui una quarta review")
            self.assertEqual((result["status"], result["review_round"], reviews), ("needs_user", 3, 3))
            self.assertEqual(status["state"], "needs_user")

    def test_manual_code_resolution_resets_review_after_changed_diff(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            (repo / "app.py").write_text("before\n")
            subprocess.run(
                ["git", "-C", str(repo), "add", "."], check=True, capture_output=True
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=test",
                    "-c",
                    "user.email=test@example.com",
                    "commit",
                    "-m",
                    "base",
                ],
                check=True,
                capture_output=True,
            )
            base_commit = feature_flow.git(repo, "rev-parse", "HEAD")
            (repo / "app.py").write_text("after\n")

            with mock.patch.dict(os.environ, {"HOME": home}):
                state_dir = feature_flow.state_dir_for(
                    repo.resolve(), "16-07-2026_feature-flow"
                )
                state_dir.mkdir(parents=True)
                feature_flow.write_json(
                    state_dir / "state.json",
                    {
                        "version": 1,
                        "repo": str(repo),
                        "branch": "16-07-2026_feature-flow",
                        "unit": "code",
                        "status": "needs_user",
                        "phase": "stopped",
                        "review_round": 3,
                        "target_hash": "sha256:reviewed",
                        "base_commit": base_commit,
                        "finding": {
                            "id": "C1",
                            "choices": ["modifica manuale", "ferma workflow"],
                        },
                    },
                )
                result = feature_flow.resolve_finding(repo, "C1", "modifica manuale")
                state = json.loads((state_dir / "state.json").read_text())

            self.assertEqual((result["status"], state["phase"], state["review_round"]), (
                "resolved",
                "review_needed",
                0,
            ))
            self.assertNotEqual(state["target_hash"], "sha256:reviewed")
            self.assertIn("manual resolution", (feature_dir / "review-ledger.md").read_text())

    def test_minor_findings_accept_the_gate_and_stay_in_the_ledger(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            reviews = 0

            def provider(model, effort, prompt, cwd, session_id=None):
                nonlocal reviews
                request = json.loads(prompt)
                if request["CONTROL"]["role"] == "author":
                    return feature_flow.run_fake(model, effort, prompt, cwd, session_id)
                reviews += 1
                return {
                    "provider": "fake",
                    "model": model,
                    "effort": effort,
                    "session_id": session_id or "review-session",
                    "response": {
                        "status": "needs_changes",
                        "reviewed_artifact": request["TARGET"]["path"],
                        "reviewed_hash": request["TARGET"]["hash"],
                        "findings": [
                            {"id": "N1", "severity": "minor", "issue": "wording"},
                        ],
                    },
                    "returncode": 0,
                }

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)
                status = feature_flow.inspect_repo(repo, "requirements.md")
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertEqual((result["status"], result["review_round"], reviews), ("accepted", 1, 1))
            self.assertEqual(status["state"], "requirements_accepted")
            self.assertIn("N1 minor: wording", ledger)
            self.assertIn("open_items: none", ledger)

    def test_reviewer_output_without_findings_stops_resumably(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)

            def provider(model, effort, prompt, cwd, session_id=None):
                request = json.loads(prompt)
                if request["CONTROL"]["role"] == "author":
                    return feature_flow.run_fake(model, effort, prompt, cwd, session_id)
                return {
                    "provider": "fake",
                    "model": model,
                    "effort": effort,
                    "session_id": session_id or "review-session",
                    "response": {
                        "status": "needs_changes",
                        "reviewed_artifact": request["TARGET"]["path"],
                        "reviewed_hash": request["TARGET"]["hash"],
                        "findings": [],
                    },
                    "returncode": 0,
                }

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)
                resolved = feature_flow.resolve_finding(repo, "reviewer_output", "Riprova la review")
            self.assertEqual((result["status"], result["finding"]), ("needs_user", "reviewer_output"))
            self.assertIn("resume_command", result)
            self.assertEqual(resolved["status"], "resolved")

    def test_context_pack_uses_an_explicit_safe_allowlist(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, feature_dir = self._repo(directory)
            (repo / ".env").write_text("SECRET=do-not-copy\n")
            (repo / "specs" / "roadmap.md").write_text(
                "# Archived\n\n- [x] Other feature\n\nOLD_CONTEXT\n\n"
                "# Active\n\n- [~] Build feature flow\n\nACTIVE_CONTEXT\n"
            )
            pack = feature_flow.context_pack(
                repo, feature_dir / "requirements.md", "author", 0, None, []
            )
            self.assertNotIn("do-not-copy", pack)
            self.assertNotIn("OLD_CONTEXT", pack)
            self.assertIn("ACTIVE_CONTEXT", pack)
            self.assertIn("Modifica soltanto", pack)
            self.assertIn("{{FEATURE_NAME}}", pack)

            (repo / "CLAUDE.md").write_text("x" * 1001)
            config = copy.deepcopy(feature_flow.load_config())
            config["limits"].update(
                context_file_max_chars=1000, context_max_chars=10000
            )
            with mock.patch.object(feature_flow.context, "load_config", return_value=config):
                with self.assertRaisesRegex(ValueError, "context file budget exceeded"):
                    feature_flow.context_pack(
                        repo, feature_dir / "requirements.md", "author", 0, None, []
                    )

    def test_validation_context_allows_accepted_code_up_to_its_dedicated_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            repo, feature_dir = self._repo(directory)
            validation = feature_dir / "validation.md"
            (feature_dir / "requirements.md").write_text("# Requirements\n")
            (feature_dir / "plan.md").write_text("# Plan\n")
            config = copy.deepcopy(feature_flow.load_config())

            with mock.patch.object(feature_flow.context, "load_config", return_value=config), mock.patch.object(
                feature_flow.context, "code_snapshot", return_value="x" * 100001
            ):
                pack = feature_flow.context_pack(
                    repo, validation, "author", 0, None, [], "base"
                )
            self.assertIn("accepted-code.diff", pack)

            with mock.patch.object(feature_flow.context, "load_config", return_value=config), mock.patch.object(
                feature_flow.context, "code_snapshot", return_value="x" * 200001
            ):
                with self.assertRaisesRegex(
                    ValueError, "accepted-code.diff has 200001 chars, limit 200000"
                ):
                    feature_flow.context_pack(
                        repo, validation, "author", 0, None, [], "base"
                    )

    def test_roadmap_summary_parses_phase_status_only(self):
        with tempfile.TemporaryDirectory() as directory:
            roadmap = Path(directory) / "roadmap.md"
            roadmap.write_text(
                "# Roadmap\n\n"
                "## Fase 1 — Completed\n\n"
                "> **Stato**: `[x]` completata → branch `feature/one`\n\n"
                "- [ ] Internal checklist\n\n"
                "## Fase 2 — Active\n\n"
                "> **Stato**: `[~]` in corso → branch `feature/two`\n\n"
                "## Fase 3 - Also active\n\n"
                "> **Stato**: `[~]` in corso\n\n"
                "## Fase UI-0 — Missing status\n"
            )

            summary = feature_flow.roadmap_summary(roadmap)

            self.assertEqual(
                (summary["open"], summary["active"], summary["completed"], summary["unknown"]),
                (0, 2, 1, 1),
            )
            self.assertTrue(summary["ambiguous"])
            self.assertFalse(summary["valid"])
            self.assertEqual(summary["tasks"][1]["branch"], "feature/two")
            self.assertIn("multiple_active:2,3", summary["issues"])
            self.assertIn("missing_status:UI-0", summary["issues"])

    def test_start_opens_a_roadmap_task_without_committing_or_pushing(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", str(repo), "symbolic-ref", "HEAD", "refs/heads/main"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            (repo / "specs").mkdir()
            roadmap = repo / "specs" / "roadmap.md"
            roadmap.write_text(
                "# Roadmap\n\n"
                "## Fase 1 — Done\n\n"
                "> **Stato**: `[x]` completata → branch `feature/one`\n\n"
                "## Fase 2 — Next\n\n"
                "> **Stato**: `[ ]` da iniziare\n"
            )
            (repo / "app.py").write_text("VALUE = 1\n")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "base"],
                check=True,
                capture_output=True,
            )
            base = feature_flow.git(repo, "rev-parse", "HEAD")

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exit_code = feature_flow.main(
                        [
                            "start",
                            "--task",
                            "2",
                            "--branch",
                            "feature/two",
                            "--repo",
                            str(repo),
                        ]
                    )
                self.assertEqual(exit_code, 0, output.getvalue())
            result = json.loads(output.getvalue())
            summary = feature_flow.roadmap_summary(roadmap)
            next_step = feature_flow.inspect_repo(repo)

            self.assertEqual(result["status"], "started")
            self.assertEqual(feature_flow.git(repo, "symbolic-ref", "--short", "HEAD"), "feature/two")
            self.assertEqual(feature_flow.git(repo, "rev-parse", "HEAD"), base)
            self.assertTrue((repo / result["feature_dir"]).is_dir())
            self.assertEqual((summary["active"], summary["ambiguous"]), (1, False))
            self.assertEqual(summary["tasks"][1]["branch"], "feature/two")
            self.assertEqual(next_step["next"]["action"], "author")
            self.assertEqual(feature_flow.git(repo, "status", "--porcelain"), "M specs/roadmap.md")

    def test_every_configured_fallback_pair_prevents_auto_review(self):
        config = feature_flow.load_config()
        pairs = []
        for name in ("docs", "code", "e2e"):
            workflow = config[name]
            pairs.append((workflow["author"], workflow["reviewer"]))
            pairs.extend(
                (transition["to"]["author"], transition["to"]["reviewer"])
                for transition in workflow["fallbacks"]
                if "to" in transition
            )
        self.assertTrue(all(author["model"] != reviewer["model"] for author, reviewer in pairs))

    def test_model_matrix_matches_policy(self):
        config = feature_flow.load_config()
        self.assertEqual(
            {
                name: {
                    role: (
                        config[name][role]["provider"],
                        config[name][role]["model"],
                        config[name][role]["effort"],
                        config[name][role].get("sandbox"),
                    )
                    for role in ("author", "reviewer")
                }
                for name in ("docs", "code", "e2e")
            },
            {
                "docs": {
                    "author": ("codex", "gpt-5.6-sol", "xhigh", "workspace-write"),
                    "reviewer": ("claude", "claude-opus-5", "high", None),
                },
                "code": {
                    "author": ("codex", "gpt-5.6-terra", "xhigh", "workspace-write"),
                    "reviewer": ("codex", "gpt-5.6-sol", "high", "read-only"),
                },
                "e2e": {
                    "author": ("codex", "gpt-5.6-sol", "high", "workspace-write"),
                    "reviewer": ("claude", "claude-opus-5", "xhigh", None),
                },
            },
        )

    def test_review_limits_match_policy(self):
        config = feature_flow.load_config()
        self.assertEqual(config["version"], feature_flow.CONFIG_VERSION)
        self.assertEqual(
            (
                feature_flow.review_limit(config, "requirements.md"),
                feature_flow.review_limit(config, "code"),
                feature_flow.review_limit(config, "validation.md"),
            ),
            (3, 5, 3),
        )

    def test_config_validation_rejects_invalid_graphs_and_routes(self):
        config = feature_flow.load_config()

        duplicate = copy.deepcopy(config)
        duplicate["docs"]["fallbacks"].append(
            copy.deepcopy(duplicate["docs"]["fallbacks"][0])
        )
        with self.assertRaisesRegex(ValueError, "duplicate fallback trigger"):
            feature_flow.validate_config(duplicate)

        unreachable = copy.deepcopy(config)
        unreachable["docs"]["fallbacks"].append(
            copy.deepcopy(unreachable["docs"]["fallbacks"][0])
        )
        unreachable["docs"]["fallbacks"][-1]["on"]["model"] = "unreachable-model"
        with self.assertRaisesRegex(ValueError, "unreachable fallback trigger"):
            feature_flow.validate_config(unreachable)

        auto_review = copy.deepcopy(config)
        auto_review["code"]["reviewer"] = copy.deepcopy(
            auto_review["code"]["author"]
        )
        with self.assertRaisesRegex(ValueError, "must use different models"):
            feature_flow.validate_config(auto_review)

        missing_sandbox = copy.deepcopy(config)
        missing_sandbox["docs"]["author"].pop("sandbox")
        with self.assertRaisesRegex(ValueError, "is required for Codex"):
            feature_flow.validate_config(missing_sandbox)

        invalid_timeout = copy.deepcopy(config)
        invalid_timeout["limits"]["provider_timeout_seconds"] = 0
        with self.assertRaisesRegex(ValueError, "must be between 1 and 3600"):
            feature_flow.validate_config(invalid_timeout)

        invalid_code_reviews = copy.deepcopy(config)
        invalid_code_reviews["limits"]["code_max_reviews"] = 6
        with self.assertRaisesRegex(ValueError, "must be between 1 and 5"):
            feature_flow.validate_config(invalid_code_reviews)

        compatible = copy.deepcopy(config)
        compatible["limits"].pop("provider_timeout_seconds")
        self.assertEqual(
            feature_flow.validate_config(compatible)["limits"]["provider_timeout_seconds"],
            600,
        )

    def test_validate_config_command_reports_valid_and_invalid_files(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(feature_flow.main(["validate-config"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(
            (result["status"], result["version"], result["workflows"]),
            ("valid", 1, ["docs", "code", "e2e"]),
        )

        with tempfile.TemporaryDirectory() as directory:
            invalid = Path(directory) / "workflow.json"
            invalid.write_text('{"version": 1}\n')
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(
                    feature_flow.main(
                        ["validate-config", "--config", str(invalid)]
                    ),
                    2,
                )
            self.assertEqual(json.loads(output.getvalue())["status"], "error")

    def test_configured_providers_drive_the_requirements_loop(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)

            def author(model, effort, prompt, cwd, sandbox, session_id=None):
                result = feature_flow.run_fake(model, effort, prompt, cwd, session_id)
                result.update(ok=True, provider="codex")
                return result

            def reviewer(model, effort, prompt, cwd, session_id=None):
                request = json.loads(prompt)
                return {
                    "ok": True,
                    "provider": "claude",
                    "model": model,
                    "effort": effort,
                    "session_id": session_id or "codex-session",
                    "response": {
                        "status": "accepted",
                        "reviewed_artifact": request["TARGET"]["path"],
                        "reviewed_hash": request["TARGET"]["hash"],
                        "findings": [],
                    },
                    "returncode": 0,
                }

            with mock.patch.dict(os.environ, {"HOME": home}), mock.patch.object(
                feature_flow.fallback, "run_codex", side_effect=author
            ) as codex, mock.patch.object(feature_flow.fallback, "run_claude", side_effect=reviewer) as claude:
                result = feature_flow.run_artifact(repo, "requirements.md")

            self.assertEqual((result["status"], result["review_round"]), ("accepted", 1))
            self.assertEqual(claude.call_count, 1)
            self.assertEqual(codex.call_args.args[4], "workspace-write")

    def test_author_fallback_changes_both_roles_without_consuming_review(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            workflow = feature_flow.load_config()["docs"]
            primary = workflow["author"]
            fallback = next(
                transition["to"]
                for transition in workflow["fallbacks"]
                if transition["on"]
                == {
                    "role": "author",
                    "provider": primary["provider"],
                    "model": primary["model"],
                }
                and "to" in transition
            )
            calls = []

            def provider(model, effort, prompt, cwd, session_id=None):
                role = json.loads(prompt)["CONTROL"]["role"]
                calls.append((role, model))
                if model == primary["model"]:
                    return self._failure(primary["provider"], model)
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)
            state = json.loads((Path(result["state_dir"]) / "state.json").read_text())
            self.assertEqual(
                calls,
                [
                    ("author", primary["model"]),
                    ("author", fallback["author"]["model"]),
                    ("reviewer", fallback["reviewer"]["model"]),
                ],
            )
            self.assertEqual((result["status"], result["review_round"]), ("accepted", 1))
            self.assertNotEqual(state["author_model"], state["reviewer_model"])
            self.assertIn(
                f"failed_model: {primary['model']}",
                (feature_dir / "review-ledger.md").read_text(),
            )

    def test_reviewer_fallback_does_not_count_the_failed_attempt(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            workflow = feature_flow.load_config()["docs"]
            primary_author = workflow["author"]
            primary_reviewer = workflow["reviewer"]
            fallback = next(
                transition["to"]
                for transition in workflow["fallbacks"]
                if transition["on"]
                == {
                    "role": "reviewer",
                    "provider": primary_reviewer["provider"],
                    "model": primary_reviewer["model"],
                }
                and "to" in transition
            )
            calls = []

            def provider(model, effort, prompt, cwd, session_id=None):
                role = json.loads(prompt)["CONTROL"]["role"]
                calls.append((role, model))
                if role == "reviewer" and model == primary_reviewer["model"]:
                    return self._failure(primary_reviewer["provider"], model)
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)
            self.assertEqual(
                calls,
                [
                    ("author", primary_author["model"]),
                    ("reviewer", primary_reviewer["model"]),
                    ("reviewer", fallback["reviewer"]["model"]),
                ],
            )
            self.assertEqual((result["status"], result["review_round"]), ("accepted", 1))
            self.assertIn(
                f"author_model: {primary_author['model']}",
                (feature_dir / "review-ledger.md").read_text(),
            )

    def test_network_failure_does_not_consume_model_fallback(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            calls = []

            def provider(model, effort, prompt, cwd, session_id=None):
                role = json.loads(prompt)["CONTROL"]["role"]
                calls.append(role)
                if role == "reviewer":
                    return {
                        **self._failure("claude", model),
                        "error_category": "network",
                    }
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)

            self.assertEqual(calls, ["author", "reviewer"])
            self.assertEqual(result["finding"], "reviewer_provider_network")
            self.assertEqual(
                result["provider_error"],
                {"role": "reviewer", "category": "network"},
            )
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertIn("error_category: network", ledger)
            self.assertNotIn("status: fallback", ledger)

    def test_provider_retry_resumes_same_target_without_manual_state_edits(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            reviewer_attempts = 0

            def provider(model, effort, prompt, cwd, session_id=None):
                nonlocal reviewer_attempts
                role = json.loads(prompt)["CONTROL"]["role"]
                if role == "reviewer":
                    reviewer_attempts += 1
                    if reviewer_attempts == 1:
                        return {
                            **self._failure("claude", model),
                            "error_category": "network",
                        }
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                paused = feature_flow.run_artifact(repo, "requirements.md", provider)
                paused_state = json.loads(
                    (Path(paused["state_dir"]) / "state.json").read_text()
                )
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(
                        feature_flow.main(
                            [
                                "retry",
                                "--repo",
                                str(repo),
                                "--reason",
                                "network restored",
                            ]
                        ),
                        0,
                    )
                retry = json.loads(output.getvalue())
                resumed = feature_flow.run_artifact(repo, "requirements.md", provider)
                final_state = json.loads(
                    (Path(paused["state_dir"]) / "state.json").read_text()
                )

            self.assertEqual(retry["status"], "retry_ready")
            self.assertEqual(retry["target_hash"], paused["target_hash"])
            self.assertTrue(Path(retry["backup"]).is_file())
            self.assertEqual(resumed["status"], "accepted")
            self.assertEqual(resumed["target_hash"], paused["target_hash"])
            self.assertEqual(reviewer_attempts, 2)
            self.assertEqual(
                final_state["author_session"], paused_state["author_session"]
            )
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertIn("error_category: network", ledger)
            self.assertIn("reason: network restored", ledger)
            self.assertIn("status: retry", ledger)

    def test_runtime_state_rejects_auto_review(self):
        route = {
            "provider": "codex",
            "model": "same",
            "effort": "high",
            "sandbox": "workspace-write",
        }
        with self.assertRaisesRegex(ValueError, "author and reviewer"):
            feature_flow.validate_runtime_pair(
                {"author_route": route, "reviewer_route": route}
            )

    def test_interrupted_author_changes_require_explicit_retry(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)
            app = repo / "app.py"
            app.write_text("VALUE = 1\n")
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "base"],
                check=True,
                capture_output=True,
            )
            calls = 0

            def interrupted(model, effort, prompt, cwd, session_id=None):
                nonlocal calls
                calls += 1
                app.write_text("VALUE = 2\n")
                raise KeyboardInterrupt

            with mock.patch.dict(os.environ, {"HOME": home}):
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.run_docs(repo, feature_flow.run_fake)
                with self.assertRaises(KeyboardInterrupt):
                    feature_flow.run_docs(repo, interrupted)
                blocked = feature_flow.run_docs(repo, interrupted)
                with self.assertRaisesRegex(ValueError, "invalid answer"):
                    feature_flow.resolve_finding(repo, "orphan_author_changes", "continue")
                feature_flow.resolve_finding(
                    repo, "orphan_author_changes", "retry author"
                )
                state = json.loads(
                    (Path(blocked["state_dir"]) / "state.json").read_text()
                )

            self.assertEqual(calls, 1)
            self.assertEqual(
                (blocked["status"], blocked["finding"]),
                ("needs_user", "orphan_author_changes"),
            )
            self.assertEqual(state["phase"], "author_needed")

    def test_pending_review_recovers_without_repeating_reviewer(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            calls = []

            def provider(model, effort, prompt, cwd, session_id=None):
                request = json.loads(prompt)
                role = request["CONTROL"]["role"]
                calls.append(role)
                if role == "author":
                    return feature_flow.run_fake(model, effort, prompt, cwd, session_id)
                return {
                    "provider": "fake",
                    "model": model,
                    "effort": effort,
                    "session_id": session_id or "review-session",
                    "response": {
                        "status": "needs_user",
                        "reviewed_artifact": request["TARGET"]["path"],
                        "reviewed_hash": request["TARGET"]["hash"],
                        "findings": [
                            {
                                "id": "V1",
                                "severity": "major",
                                "owner": "user",
                                "issue": "Decisione richiesta",
                            }
                        ],
                    },
                    "returncode": 0,
                }

            real_write = feature_flow.write_json
            crashed = False

            def crash_before_final_state(path, value):
                nonlocal crashed
                if (
                    not crashed
                    and value.get("status") == "needs_user"
                    and value.get("finding", {}).get("id") == "V1"
                    and "pending_review" not in value
                ):
                    crashed = True
                    raise KeyboardInterrupt
                real_write(path, value)

            with mock.patch.dict(os.environ, {"HOME": home}), mock.patch.object(
                feature_flow.run_context, "write_json", side_effect=crash_before_final_state
            ):
                with self.assertRaises(KeyboardInterrupt):
                    feature_flow.run_artifact(repo, "requirements.md", provider)
                state_file = feature_flow.state_dir_for(
                    repo.resolve(), "16-07-2026_feature-flow"
                ) / "state.json"

            pending = json.loads(state_file.read_text())
            with mock.patch.dict(os.environ, {"HOME": home}):
                recovered = feature_flow.run_artifact(repo, "requirements.md", provider)
            state = json.loads(state_file.read_text())
            ledger = (feature_dir / "review-ledger.md").read_text()

            self.assertEqual(calls, ["author", "reviewer"])
            self.assertEqual(
                (recovered["status"], recovered["finding"]),
                ("needs_user", "V1"),
            )
            self.assertEqual(recovered["run_id"], pending["run_id"])
            self.assertEqual(state["target_hash"], pending["target_hash"])
            self.assertEqual(state["reviewer_session"], pending["reviewer_session"])
            self.assertNotIn("pending_review", state)
            self.assertEqual(ledger.count("## requirements.md - round 1"), 1)
            self.assertEqual(ledger.count("review_id:"), 1)

    def test_validation_finding_can_be_committed_pending_then_reopen_code(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as home,
            tempfile.TemporaryDirectory() as second_home,
        ):
            repo, feature_dir = self._repo(directory)
            (repo / "app.py").write_text("VALUE = 1\n")
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "base"],
                check=True,
                capture_output=True,
            )

            def provider(model, effort, prompt, cwd, session_id=None):
                request = json.loads(prompt)
                if (
                    request["CONTRACT"]["unit"] == "validation.md"
                    and request["CONTROL"]["role"] == "reviewer"
                ):
                    return {
                        "provider": "fake",
                        "model": model,
                        "effort": effort,
                        "session_id": session_id or "validation-review",
                        "response": {
                            "status": "needs_user",
                            "reviewed_artifact": request["TARGET"]["path"],
                            "reviewed_hash": request["TARGET"]["hash"],
                            "findings": [
                                {
                                    "id": "V1",
                                    "severity": "major",
                                    "owner": "user",
                                    "issue": "Il codice richiede una correzione",
                                }
                            ],
                        },
                        "returncode": 0,
                    }
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                for _ in range(3):
                    feature_flow.run_docs(repo, provider)
                feature_flow.resolve_finding(repo, "code_commit", "commit")
                feature_flow.run_docs(repo, provider)
                validation = feature_flow.run_docs(repo, provider)
                original_write_json = feature_flow.write_json

                def crash_after_commit(path, value):
                    if value.get("pending_artifact_commit", {}).get("status") == "committed":
                        raise KeyboardInterrupt
                    original_write_json(path, value)

                with mock.patch.object(
                    feature_flow.lifecycle, "write_json", side_effect=crash_after_commit
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        feature_flow.commit_pending_artifacts(repo)
                pending_output = io.StringIO()
                with contextlib.redirect_stdout(pending_output):
                    self.assertEqual(
                        feature_flow.main(
                            ["commit-artifacts", "--pending", "--repo", str(repo)]
                        ),
                        0,
                    )
                pending = json.loads(pending_output.getvalue())
                pending_again = feature_flow.commit_pending_artifacts(repo)
                portable_path = feature_dir / ".feature-flow" / "state.json"
                portable = json.loads(portable_path.read_text())
                state_file = Path(validation["state_dir"]) / "state.json"
                state_file.unlink()
                pending_paths = set(
                    feature_flow.git(
                        repo, "show", "--format=", "--name-only", pending["commit"]
                    ).splitlines()
                )
                with mock.patch.dict(os.environ, {"HOME": second_home}):
                    pending_status = feature_flow.inspect_repo(repo)
                    imported_state = Path(pending_status["state_dir"]) / "state.json"
                    self.assertFalse(imported_state.exists())
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(
                            feature_flow.main(
                                [
                                    "reopen",
                                    "code",
                                    "--finding",
                                    "V1",
                                    "--repo",
                                    str(repo),
                                ]
                            ),
                            0,
                        )
                    self.assertTrue(imported_state.exists())
                    reopened_step = feature_flow.inspect_repo(repo)
                    pending_code = feature_flow.run_docs(repo, feature_flow.run_fake)
                    feature_flow.resolve_finding(repo, "code_commit", "commit")
                    code = feature_flow.run_docs(repo, feature_flow.run_fake)
                    validation_step = feature_flow.inspect_repo(repo)

            self.assertEqual(
                (validation["status"], validation["finding"]),
                ("needs_user", "V1"),
            )
            self.assertEqual(pending["status"], "pending_committed")
            self.assertEqual(pending_again["commit"], pending["commit"])
            self.assertEqual(pending_status["state"], "needs_user")
            self.assertNotIn("repo", portable)
            self.assertNotIn("author_session", portable)
            self.assertNotIn("reviewer_session", portable)
            self.assertNotIn("verified_checks", portable)
            self.assertEqual(portable["pending_artifact_commit"]["status"], "prepared")
            self.assertEqual(
                pending_paths,
                {str(portable_path.relative_to(repo))}
                | {
                    str((feature_dir / name).relative_to(repo))
                    for name in (
                        "requirements.md",
                        "plan.md",
                        "validation.md",
                        "review-ledger.md",
                    )
                },
            )
            self.assertEqual(json.loads(output.getvalue())["status"], "reopened")
            self.assertEqual(reopened_step["next"]["unit"], "code")
            self.assertEqual(reopened_step["next"]["action"], "author")
            self.assertEqual((pending_code["status"], pending_code["finding"]), ("needs_user", "code_commit"))
            self.assertEqual(code["status"], "accepted")
            self.assertEqual(validation_step["next"]["unit"], "validation.md")
            self.assertEqual(validation_step["next"]["action"], "author")
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertEqual(ledger.count("status: pending"), 1)
            self.assertIn("open_items: V1", ledger)
            self.assertIn("finding: V1", ledger)
            self.assertIn("status: invalidated", ledger)

    def test_reopen_requirements_invalidates_plan_and_code_without_git_actions(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            (repo / "app.py").write_text("VALUE = 1\n")
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Feature Flow Test"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "base"], check=True)

            with mock.patch.dict(os.environ, {"HOME": home}):
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.run_docs(repo, feature_flow.run_fake)
                feature_flow.resolve_finding(repo, "code_commit", "commit")
                feature_flow.run_docs(repo, feature_flow.run_fake)
                requirements = feature_dir / "requirements.md"
                requirements.write_text(requirements.read_text() + "\n## Nuova decisione\n\nStorico GTM pinnato.\n")
                head_before = feature_flow.git(repo, "rev-parse", "HEAD")
                staged_before = feature_flow.git(repo, "diff", "--cached", "--name-only")
                output = io.StringIO()
                with mock.patch.object(feature_flow.run_author, "run_consumer_checks") as checks, contextlib.redirect_stdout(output):
                    self.assertEqual(
                        feature_flow.main(
                            [
                                "reopen",
                                "requirements",
                                "--reason",
                                "sostituisci live con storico GTM pinnato",
                                "--repo",
                                str(repo),
                            ]
                        ),
                        0,
                    )
                reopened = json.loads(output.getvalue())
                next_step = feature_flow.inspect_repo(repo)

            self.assertEqual((reopened["status"], reopened["unit"]), ("reopened", "requirements.md"))
            self.assertEqual(feature_flow.git(repo, "rev-parse", "HEAD"), head_before)
            self.assertEqual(feature_flow.git(repo, "diff", "--cached", "--name-only"), staged_before)
            checks.assert_not_called()
            self.assertEqual((next_step["next"]["unit"], next_step["next"]["action"]), ("requirements.md", "author"))
            ledger = feature_dir / "review-ledger.md"
            self.assertEqual(feature_flow.ledger_field(ledger, Path("plan.md"), "status"), "invalidated")
            self.assertEqual(feature_flow.ledger_field(ledger, Path("code"), "status"), "invalidated")

    def test_author_fallback_chain_stops_at_the_terminal_route(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)
            workflow = feature_flow.load_config()["docs"]
            primary = workflow["author"]
            fallback = next(
                transition["to"]["author"]
                for transition in workflow["fallbacks"]
                if transition["on"]
                == {
                    "role": "author",
                    "provider": primary["provider"],
                    "model": primary["model"],
                }
                and "to" in transition
            )
            calls = []

            def provider(model, effort, prompt, cwd, session_id=None):
                role = json.loads(prompt)["CONTROL"]["role"]
                calls.append((role, model))
                if role == "author":
                    provider_name = (
                        primary["provider"]
                        if model == primary["model"]
                        else fallback["provider"]
                    )
                    return self._failure(provider_name, model)
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)
            self.assertEqual(
                calls,
                [
                    ("author", primary["model"]),
                    ("author", fallback["model"]),
                ],
            )
            self.assertEqual((result["status"], result["review_round"]), ("needs_user", 0))

    def test_reviewer_fallback_chain_stops_at_the_terminal_route(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)
            workflow = feature_flow.load_config()["docs"]
            primary = workflow["reviewer"]
            fallback = next(
                transition["to"]["reviewer"]
                for transition in workflow["fallbacks"]
                if transition["on"]
                == {
                    "role": "reviewer",
                    "provider": primary["provider"],
                    "model": primary["model"],
                }
                and "to" in transition
            )
            calls = []

            def provider(model, effort, prompt, cwd, session_id=None):
                role = json.loads(prompt)["CONTROL"]["role"]
                calls.append((role, model))
                if role == "reviewer":
                    provider_name = (
                        primary["provider"]
                        if model == primary["model"]
                        else fallback["provider"]
                    )
                    return self._failure(provider_name, model)
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)
                status = feature_flow.inspect_repo(repo)
            self.assertEqual(result["status"], "needs_user")
            self.assertEqual(result["review_round"], 0)
            self.assertEqual(calls[-1], ("reviewer", fallback["model"]))
            self.assertEqual(calls.count(("reviewer", primary["model"])), 1)
            self.assertEqual(
                status["routing"]["reviewer"]["model"],
                fallback["model"],
            )

    def test_resolve_records_answer_and_resumes_both_sessions(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            reviewer_sessions = []
            reviewer_findings = []
            author_sessions = []
            reviews = 0

            def provider(model, effort, prompt, cwd, session_id=None):
                nonlocal reviews
                request = json.loads(prompt)
                if request["CONTROL"]["role"] == "author":
                    author_sessions.append(session_id)
                    return feature_flow.run_fake(model, effort, prompt, cwd, session_id)
                reviewer_sessions.append(session_id)
                reviewer_findings.append(request["OPEN FINDINGS"])
                reviews += 1
                status = "needs_user" if reviews == 1 else "accepted"
                findings = (
                    [
                        {
                            "id": "C2",
                            "severity": "major",
                            "owner": "user",
                            "evidence": "roadmap",
                            "issue": "Scegliere il comportamento mancante",
                            "required_change": "Registrare la scelta",
                            "why": "Il requisito e ambiguo",
                        }
                    ]
                    if reviews == 1
                    else []
                )
                return {
                    "provider": "fake",
                    "model": model,
                    "effort": effort,
                    "session_id": session_id or "review-session",
                    "response": {
                        "status": status,
                        "reviewed_artifact": request["TARGET"]["path"],
                        "reviewed_hash": request["TARGET"]["hash"],
                        "findings": findings,
                    },
                    "returncode": 0,
                }

            with mock.patch.dict(os.environ, {"HOME": home}):
                paused = feature_flow.run_artifact(repo, "requirements.md", provider)
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(
                        feature_flow.main(
                            [
                                "resolve",
                                "C2",
                                "--answer",
                                "Mantieni il comportamento fail-closed",
                                "--repo",
                                str(repo),
                            ]
                        ),
                        0,
                    )
                resumed = feature_flow.run_artifact(repo, "requirements.md", provider)

            self.assertEqual(paused["status"], "needs_user")
            self.assertIn("feature-flow resolve C2", paused["resume_command"])
            self.assertEqual(json.loads(output.getvalue())["status"], "resolved")
            self.assertLess(len(output.getvalue().encode()), 1024)
            self.assertEqual((resumed["status"], resumed["review_round"]), ("accepted", 2))
            self.assertEqual(reviewer_sessions, [None, "review-session"])
            self.assertEqual(
                reviewer_findings[1][0]["user_answer"],
                "Mantieni il comportamento fail-closed",
            )
            self.assertIsNone(author_sessions[0])
            self.assertIsNotNone(author_sessions[1])
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertIn("resolution C2", ledger)
            self.assertIn("Mantieni il comportamento fail-closed", ledger)

    def test_stale_review_is_discarded_without_consuming_round(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, feature_dir = self._repo(directory)
            reviews = 0

            def provider(model, effort, prompt, cwd, session_id=None):
                nonlocal reviews
                request = json.loads(prompt)
                if request["CONTROL"]["role"] == "author":
                    return feature_flow.run_fake(model, effort, prompt, cwd, session_id)
                reviews += 1
                if reviews == 1:
                    artifact = cwd / request["TARGET"]["path"]
                    artifact.write_text(artifact.read_text() + "\nConcurrent edit.\n")
                return {
                    "provider": "fake",
                    "model": model,
                    "effort": effort,
                    "session_id": session_id or "review-session",
                    "response": {
                        "status": "accepted",
                        "reviewed_hash": request["TARGET"]["hash"],
                        "findings": [],
                    },
                    "returncode": 0,
                }

            with mock.patch.dict(os.environ, {"HOME": home}):
                result = feature_flow.run_artifact(repo, "requirements.md", provider)
            ledger = (feature_dir / "review-ledger.md").read_text()
            self.assertEqual((result["status"], result["review_round"], reviews), ("accepted", 1, 2))
            self.assertEqual(ledger.count("## requirements.md - round"), 1)

    def test_lock_allows_only_one_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            state_dir = Path(directory)
            with feature_flow.workflow_lock(state_dir):
                with self.assertRaisesRegex(ValueError, "already running"):
                    with feature_flow.workflow_lock(state_dir):
                        pass

    def test_final_output_is_emitted_after_lock_release(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)
            output = []
            with mock.patch.dict(os.environ, {"HOME": home}):
                state_dir = feature_flow.state_dir_for(
                    repo.resolve(), "16-07-2026_feature-flow"
                )

                def print_after_unlock(value, *args, **kwargs):
                    if kwargs.get("file") is sys.stderr:
                        return
                    with feature_flow.workflow_lock(state_dir):
                        pass
                    output.append(value)

                with mock.patch("builtins.print", side_effect=print_after_unlock):
                    result = feature_flow.main(
                        ["run", "--repo", str(repo), "--fake"]
                    )

            self.assertEqual(result, 0)
            self.assertEqual(json.loads(output[0])["status"], "accepted")

    def test_run_progress_is_jsonl_on_stderr_only(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.dict(os.environ, {"HOME": home}), contextlib.redirect_stdout(
                stdout
            ), contextlib.redirect_stderr(stderr):
                self.assertEqual(
                    feature_flow.main(["run", "--repo", str(repo), "--fake"]),
                    0,
                )
                state_file = feature_flow.state_dir_for(
                    repo.resolve(), "16-07-2026_feature-flow"
                ) / "state.json"

            result = json.loads(stdout.getvalue())
            events = [json.loads(line) for line in stderr.getvalue().splitlines()]
            state = json.loads(state_file.read_text())
            self.assertEqual(result["status"], "accepted")
            self.assertEqual(
                [event["event"] for event in events],
                [
                    "run_started",
                    "context_ready",
                    "provider_started",
                    "provider_finished",
                    "context_ready",
                    "provider_started",
                    "provider_finished",
                    "run_finished",
                ],
            )
            self.assertEqual(state["last_event"]["event"], "run_finished")
            self.assertIn("started_at", state)
            self.assertIn("updated_at", state)

    def test_status_remains_available_while_provider_is_running(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as home:
            repo, _ = self._repo(directory)
            provider_started = threading.Event()
            release_provider = threading.Event()
            status_done = threading.Event()
            blocked_once = False
            errors = []
            observed = []

            def provider(model, effort, prompt, cwd, session_id=None):
                nonlocal blocked_once
                request = json.loads(prompt)
                if request["CONTROL"]["role"] == "author" and not blocked_once:
                    blocked_once = True
                    provider_started.set()
                    if not release_provider.wait(5):
                        raise AssertionError("provider release timed out")
                return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

            def run_workflow():
                try:
                    feature_flow.run_artifact(repo, "requirements.md", provider)
                except BaseException as error:
                    errors.append(error)

            def read_status():
                try:
                    observed.append(feature_flow.inspect_repo(repo))
                except BaseException as error:
                    errors.append(error)
                finally:
                    status_done.set()

            with mock.patch.dict(os.environ, {"HOME": home}):
                workflow = threading.Thread(target=run_workflow)
                workflow.start()
                try:
                    self.assertTrue(provider_started.wait(2))
                    status = threading.Thread(target=read_status)
                    status.start()
                    self.assertTrue(status_done.wait(2), "status waited for the workflow lock")
                    status.join(2)
                finally:
                    release_provider.set()
                    workflow.join(5)

            self.assertFalse(errors)
            self.assertFalse(workflow.is_alive())
            self.assertEqual(observed[0]["operational"]["phase"], "author_in_progress")
            self.assertEqual(observed[0]["next"]["action"], "author")

    def test_provider_logs_are_visible_before_process_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = root / "release"
            stdout = root / "stdout.log"
            stderr = root / "stderr.log"
            result = []
            errors = []
            command = [
                sys.executable,
                "-c",
                (
                    "import pathlib,sys,time\n"
                    "print('started', flush=True)\n"
                    "release = pathlib.Path(sys.argv[1])\n"
                    "while not release.exists(): time.sleep(0.01)\n"
                    "print('done', flush=True)\n"
                ),
                str(release),
            ]

            def execute():
                try:
                    result.append(
                        feature_flow.run_logged_process(
                            command, root, stdout, stderr, 5
                        )
                    )
                except BaseException as error:
                    errors.append(error)

            process = threading.Thread(target=execute)
            process.start()
            try:
                for _ in range(200):
                    if stdout.is_file() and "started" in stdout.read_text():
                        break
                    time.sleep(0.01)
                self.assertIn("started", stdout.read_text())
                self.assertTrue(process.is_alive())
            finally:
                release.write_text("continue\n")
                process.join(5)

            self.assertFalse(errors)
            self.assertFalse(process.is_alive())
            self.assertFalse(result[0][1])
            self.assertIn("done", stdout.read_text())

    def test_logged_process_reports_provider_activity_before_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            progress = []
            event = json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "reasoning", "text": "Mapping the ledger"},
                }
            )
            script = f"import time; print({event!r}, flush=True); time.sleep(0.05)"
            with mock.patch.object(feature_flow.process, "PROGRESS_INTERVAL_SECONDS", 0.01):
                feature_flow.run_logged_process(
                    [sys.executable, "-c", script],
                    root,
                    root / "stdout.log",
                    root / "stderr.log",
                    1,
                    lambda **activity: progress.append(activity),
                )
            self.assertTrue(progress)
            self.assertIn({"activity": "reasoning: Mapping the ledger"}, progress)
            self.assertEqual(
                [activity for activity in progress if activity].count(
                    {"activity": "reasoning: Mapping the ledger"}
                ),
                1,
            )

    def test_provider_activity_reads_thinking_from_both_providers(self):
        claude = "\n".join(
            [
                json.dumps({"type": "system", "subtype": "thinking_tokens", "estimated_tokens": 1200}),
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {
                                    "type": "tool_use",
                                    "name": "Grep",
                                    "input": {"pattern": "gate_accepted"},
                                }
                            ]
                        },
                    }
                ),
            ]
        )
        self.assertEqual(
            feature_flow.provider_activity(claude),
            {"thinking_tokens": 1200, "activity": "Grep(gate_accepted)"},
        )
        codex = json.dumps(
            {"type": "item.completed", "item": {"type": "reasoning", "text": "**Weighing the fallback**"}}
        )
        self.assertEqual(
            feature_flow.provider_activity(codex),
            {"activity": "reasoning: **Weighing the fallback**"},
        )
        self.assertEqual(feature_flow.provider_activity("not json\n"), {})

    def test_claude_provider_logs_and_normalizes_new_and_resumed_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "runs" / "run-1"
            run_dir.mkdir(parents=True)
            output = "\n".join(
                [
                    json.dumps({"type": "system", "subtype": "init", "session_id": "claude-session"}),
                    json.dumps(
                        {
                            "type": "assistant",
                            "message": {"content": [{"type": "text", "text": "secret transcript"}]},
                        }
                    ),
                    json.dumps(
                        {
                            "type": "result",
                            "session_id": "claude-session",
                            "result": "secret transcript",
                            "structured_output": {"status": "accepted"},
                        }
                    ),
                ]
            )
            def completed(command, cwd, stdout_path, stderr_path, timeout):
                stdout_path.write_text(output)
                stderr_path.write_text("secret stderr")
                return (
                    subprocess.CompletedProcess(
                        command, 0, stdout=output, stderr="secret stderr"
                    ),
                    False,
                )

            author_prompt = json.dumps({"CONTROL": {"role": "author"}})
            with mock.patch.object(feature_flow.state, "active_run_dir", return_value=run_dir), mock.patch.object(
                feature_flow.providers, "run_logged_process", side_effect=completed
            ) as execute:
                result = feature_flow.run_claude(
                    "claude-opus-5", "high", author_prompt, Path(directory)
                )
                resumed = feature_flow.run_claude(
                    "claude-opus-5",
                    "high",
                    author_prompt,
                    Path(directory),
                    "claude-session",
                )

            self.assertTrue(result["ok"])
            self.assertEqual(result["response"], {"status": "accepted"})
            self.assertNotIn("secret transcript", json.dumps(result))
            self.assertEqual(Path(result["logs"]["stdout"]).read_text(), output)
            self.assertEqual(Path(result["logs"]["stderr"]).read_text(), "secret stderr")
            self.assertNotIn("--resume", execute.call_args_list[0].args[0])
            self.assertIn("stream-json", execute.call_args_list[0].args[0])
            self.assertIn("acceptEdits", execute.call_args_list[0].args[0])
            self.assertIn("--resume", execute.call_args_list[1].args[0])
            self.assertEqual(resumed["session_id"], "claude-session")

    def test_provider_timeout_and_error_classification(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "runs" / "run-1"
            run_dir.mkdir(parents=True)
            def timeout(command, cwd, stdout_path, stderr_path, timeout_seconds):
                stdout_path.write_text("partial output")
                stderr_path.write_text("network stalled")
                return (
                    subprocess.CompletedProcess(
                        command, -signal.SIGTERM, "partial output", "network stalled"
                    ),
                    True,
                )

            prompt = json.dumps({"CONTROL": {"role": "reviewer"}})
            with mock.patch.object(
                feature_flow.state, "active_run_dir", return_value=run_dir
            ), mock.patch.object(feature_flow.providers, "run_logged_process", side_effect=timeout) as execute:
                result = feature_flow.run_claude(
                    "claude-opus-5", "high", prompt, Path(directory)
                )

            self.assertEqual(
                (result["error"], result["error_category"]),
                ("provider_timeout", "timeout"),
            )
            self.assertEqual(
                execute.call_args.args[4],
                feature_flow.load_config()["limits"]["provider_timeout_seconds"],
            )
            self.assertEqual(Path(result["logs"]["stdout"]).read_text(), "partial output")

            stderr = run_dir / "classification.stderr"
            cases = {
                "ENOTFOUND api.example.test": "network",
                "401 unauthorized api key": "authentication",
                "429 rate limit exceeded": "rate_limit",
                "unknown model requested": "model_unavailable",
                "unexpected provider crash": "provider_internal",
            }
            for message, category in cases.items():
                stderr.write_text(message)
                self.assertEqual(
                    feature_flow.classify_provider_failure(
                        {
                            "error": "process_failed",
                            "logs": {"stderr": str(stderr)},
                        }
                    ),
                    category,
                )
            self.assertEqual(
                feature_flow.classify_provider_failure({"error": "invalid_output"}),
                "invalid_output",
            )

    def test_codex_provider_logs_and_normalizes_new_and_resumed_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "runs" / "run-1"
            run_dir.mkdir(parents=True)

            def execute(command, cwd, stdout_path, stderr_path, timeout):
                response_path = Path(command[command.index("-o") + 1])
                response_path.write_text('{"status":"accepted"}')
                stdout = '{"type":"thread.started","thread_id":"codex-session"}\n'
                stdout_path.write_text(stdout)
                stderr_path.write_text("secret stderr")
                return (
                    subprocess.CompletedProcess(
                        command, 0, stdout=stdout, stderr="secret stderr"
                    ),
                    False,
                )

            with mock.patch.object(feature_flow.state, "active_run_dir", return_value=run_dir), mock.patch.object(
                feature_flow.providers, "run_logged_process", side_effect=execute
            ) as invoked:
                result = feature_flow.run_codex(
                    "gpt-5.6-sol", "xhigh", "prompt", Path(directory), "read-only"
                )
                resumed = feature_flow.run_codex(
                    "gpt-5.6-sol",
                    "xhigh",
                    "follow-up",
                    Path(directory),
                    "read-only",
                    "codex-session",
                )

            self.assertTrue(result["ok"])
            self.assertEqual(result["response"], {"status": "accepted"})
            self.assertNotIn("secret stderr", json.dumps(result))
            self.assertEqual(Path(result["logs"]["stderr"]).read_text(), "secret stderr")
            schema = json.loads((run_dir / "reviewer-schema.json").read_text())
            self.assertFalse(schema["additionalProperties"])
            self.assertFalse(schema["properties"]["findings"]["items"]["additionalProperties"])
            new_command = invoked.call_args_list[0].args[0]
            resume_command = invoked.call_args_list[1].args[0]
            self.assertIn("-s", new_command)
            self.assertIn("read-only", new_command)
            self.assertEqual(resume_command[:3], ["codex", "exec", "resume"])
            self.assertIn('sandbox_mode="read-only"', resume_command)
            self.assertEqual(resumed["session_id"], "codex-session")

    def test_provider_invalid_output_stays_out_of_stdout(self):
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "runs" / "run-1"
            run_dir.mkdir(parents=True)
            def completed(command, cwd, stdout_path, stderr_path, timeout):
                stdout_path.write_text("not json")
                stderr_path.write_text("details")
                return (
                    subprocess.CompletedProcess(
                        command, 0, stdout="not json", stderr="details"
                    ),
                    False,
                )

            with mock.patch.object(feature_flow.state, "active_run_dir", return_value=run_dir), mock.patch.object(
                feature_flow.providers, "run_logged_process", side_effect=completed
            ):
                result = feature_flow.run_claude("model", "high", "prompt", Path(directory))
            self.assertEqual((result["ok"], result["error"], result["response"]), (False, "invalid_output", None))
            self.assertNotIn("not json", json.dumps(result))

    @staticmethod
    def _files(repo: Path) -> dict[str, bytes]:
        return {
            str(path.relative_to(repo)): path.read_bytes()
            for path in repo.rglob("*")
            if path.is_file() and ".git" not in path.parts
        }

    @staticmethod
    def _repo(directory: str) -> tuple[Path, Path]:
        repo = Path(directory)
        branch = "16-07-2026_feature-flow"
        subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(repo), "symbolic-ref", "HEAD", f"refs/heads/{branch}"],
            check=True,
            capture_output=True,
        )
        feature_dir = repo / "specs" / "features" / branch
        feature_dir.mkdir(parents=True)
        (repo / "specs" / "roadmap.md").write_text("- [~] Build feature flow\n")
        return repo, feature_dir

    @staticmethod
    def _failure(provider: str, model: str) -> dict:
        return {
            "ok": False,
            "provider": provider,
            "model": model,
            "session_id": None,
            "response": None,
            "returncode": 1,
            "error": "process_failed",
        }


if __name__ == "__main__":
    unittest.main()
