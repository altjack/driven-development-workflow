import unittest

import feature_flow
import test_feature_flow
from routing_case import RoutingCase


class RoutingRetryTest(RoutingCase):
    def application_files(self) -> dict:
        files = test_feature_flow.FeatureFlowTest._files(self.repo)
        return {name: body for name, body in files.items() if not name.startswith("specs/")}

    def fail_author(self):
        self.failing = {"author"}
        self.assertEqual(self.run_requirements()["status"], "needs_user")

    def test_retry_author_flag_changes_route_without_touching_the_tree(self):
        self.commit_base()
        for _ in range(2):
            feature_flow.run_docs(self.repo, feature_flow.run_fake)
        self.failing = {"author"}
        result = feature_flow.run_docs(self.repo, self.provider)
        self.assertEqual((result["unit"], result["status"]), ("code", "needs_user"))
        before = self.application_files()
        self.cli("retry", "--author", "codex/new-author")
        self.assertEqual(self.state()["author_model"], "new-author")
        self.assertTrue(self.state()["custom_routing"])
        self.assertEqual(self.application_files(), before)
        self.assertIn("routing: override", self.ledger())

    def test_invalid_retry_flag_changes_nothing(self):
        self.fail_author()
        state_file = self.state_file()
        before = state_file.read_bytes()
        with self.assertRaises(ValueError):
            feature_flow.retry_provider(self.repo, flags={"author": "codex"})
        self.cli("retry", "--author", "", code=2)
        self.assertEqual(state_file.read_bytes(), before)
        self.assertFalse((state_file.parent / "backups").exists())
        (self.repo / ".feature-flow.json").write_text('{"model": {}}')
        with self.assertRaisesRegex(ValueError, "expected only"):
            feature_flow.retry_provider(self.repo)

    def test_retry_primary_without_override_restores_package_routes(self):
        self.fail_author()
        feature_flow.retry_provider(self.repo, flags={"author": "codex/new-author"})
        self.fail_author()
        self.assertEqual(self.calls[-1], ("author", "new-author"))
        feature_flow.retry_provider(self.repo, primary=True)
        package = feature_flow.load_config()["docs"]["author"]
        self.assertEqual(self.state()["author_route"], package)
        self.assertNotIn("custom_routing", self.state())


if __name__ == "__main__":
    unittest.main()
