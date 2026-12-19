import json
import tempfile
import unittest
from pathlib import Path

import feature_flow


class RoutingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = feature_flow.load_config()

    def _write(self, content: dict) -> None:
        (self.root / ".feature-flow.json").write_text(json.dumps(content))

    def _workflow(self, unit: str, flags=None):
        return feature_flow.effective_workflow(self.root, unit, self.config, flags)

    def test_no_file_keeps_package_routes(self):
        self.assertEqual(self._workflow("code"), (self.config["code"], False))

    def test_project_override_replaces_one_role(self):
        self._write({"models": {"code.reviewer": "claude/claude-opus-5"}})
        workflow, custom = self._workflow("code")
        self.assertEqual(
            workflow["reviewer"],
            {
                "provider": "claude",
                "model": "claude-opus-5",
                "effort": self.config["code"]["reviewer"]["effort"],
            },
        )
        self.assertEqual(workflow["author"], self.config["code"]["author"])
        self.assertTrue(custom)
        self.assertFalse(self._workflow("plan.md")[1])

    def test_flag_beats_project_and_sandbox_follows_role(self):
        self._write({"models": {"code.reviewer": "claude/from-file"}})
        workflow, _ = self._workflow("code", {"reviewer": "codex/x/low"})
        self.assertEqual(
            workflow["reviewer"],
            {"provider": "codex", "model": "x", "effort": "low", "sandbox": "read-only"},
        )
        workflow, _ = self._workflow("validation.md", {"author": "codex/y"})
        self.assertEqual(workflow["author"]["sandbox"], "workspace-write")

    def test_invalid_file_is_rejected_on_every_gate(self):
        for content in (
            [],
            {"model": {}},
            {"models": []},
            {"models": {"code.tester": "codex/x"}},
            {"models": {"deploy.author": "codex/x"}},
            {"models": {"code.author": "codex"}},
            {"models": {"code.author": 7}},
            {"models": {"code.author": "openai/x"}},
            {"models": {"code.author": "codex/x/turbo"}},
            {"models": {"code.author": "codex/a/b/low"}},
        ):
            with self.subTest(content=content):
                self._write(content)
                with self.assertRaises(ValueError):
                    self._workflow("requirements.md")

    def test_checks_and_models_are_both_optional(self):
        self._write({"models": {}})
        self.assertEqual(feature_flow.consumer_checks(self.root, "code"), [])
        self._write({"checks": {}})
        self.assertFalse(self._workflow("code")[1])


if __name__ == "__main__":
    unittest.main()
