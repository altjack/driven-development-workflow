import unittest

import feature_flow
from routing_case import RoutingCase


class ArtifactCommitTest(RoutingCase):
    def run_docs(self):
        return feature_flow.run_docs(self.repo, feature_flow.run_fake)

    def fail_artifact_commit(self):
        """Drive the workflow to a failed artifact commit and return the blocking hook."""
        self.commit_base()
        feature_flow.git(self.repo, "config", "user.name", "Test")
        feature_flow.git(self.repo, "config", "user.email", "test@example.invalid")
        for _ in range(3):
            self.run_docs()
        feature_flow.resolve_finding(self.repo, "code_commit", "leave uncommitted")
        for _ in range(2):
            self.run_docs()
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

        feature_flow.resolve_finding(self.repo, "commit_artifacts", "commit")
        failed = self.run_docs()
        self.assertEqual(
            (failed["status"], failed["finding"]), ("needs_user", "commit_artifacts")
        )
        return hook

    def test_failed_artifact_commit_can_be_retried(self):
        hook = self.fail_artifact_commit()
        hook.unlink()
        feature_flow.resolve_finding(self.repo, "commit_artifacts", "commit")
        result = self.run_docs()

        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["artifact_commit"]["status"], "committed")
        self.assertEqual(
            feature_flow.git(self.repo, "status", "--porcelain", "--", str(self.feature_dir)),
            "",
        )

    def test_failed_artifact_commit_can_be_left_uncommitted(self):
        self.fail_artifact_commit()
        feature_flow.resolve_finding(self.repo, "commit_artifacts", "leave uncommitted")
        result = self.run_docs()

        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["artifact_commit"], {"status": "skipped"})

    def test_failed_code_commit_can_be_retried(self):
        self.commit_base()
        feature_flow.git(self.repo, "config", "user.name", "Test")
        feature_flow.git(self.repo, "config", "user.email", "test@example.invalid")
        for _ in range(3):
            self.run_docs()
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

        feature_flow.resolve_finding(self.repo, "code_commit", "commit")
        failed = self.run_docs()
        self.assertEqual((failed["status"], failed["finding"]), ("needs_user", "code_commit"))

        hook.unlink()
        feature_flow.resolve_finding(self.repo, "code_commit", "commit")
        result = self.run_docs()

        self.assertEqual(result["code_commit"]["status"], "committed")
        head = feature_flow.git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(
            (result["result_commit"], result["code_commit"]["commit"]), (head, head)
        )


if __name__ == "__main__":
    unittest.main()
