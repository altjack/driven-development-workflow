"""Shared fixture for the routing tests: an isolated repo and a recording provider."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import feature_flow
import test_feature_flow


class RoutingCase(unittest.TestCase):
    def setUp(self):
        directory, home = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(home.cleanup)
        environment = mock.patch.dict(os.environ, {"HOME": home.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.repo, self.feature_dir = test_feature_flow.FeatureFlowTest._repo(directory.name)
        self.calls = []
        self.failing = set()

    def provider(self, model, effort, prompt, cwd, session_id=None):
        role = json.loads(prompt)["CONTROL"]["role"]
        self.calls.append((role, model))
        if role in self.failing:
            return test_feature_flow.FeatureFlowTest._failure("codex", model)
        return feature_flow.run_fake(model, effort, prompt, cwd, session_id)

    def models(self, **models):
        content = {key.replace("_", "."): value for key, value in models.items()}
        (self.repo / ".feature-flow.json").write_text(json.dumps({"models": content}))

    def run_requirements(self, **kwargs):
        return feature_flow.run_artifact(self.repo, "requirements.md", self.provider, **kwargs)

    def state_file(self) -> Path:
        return Path(feature_flow.inspect_repo(self.repo)["state_dir"]) / "state.json"

    def state(self) -> dict:
        return json.loads(self.state_file().read_text())

    def ledger(self) -> str:
        return (self.feature_dir / "review-ledger.md").read_text()

    def commit_base(self) -> str:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid")
        feature_flow.git(self.repo, *identity, "commit", "--allow-empty", "-m", "base")
        return feature_flow.git(self.repo, "rev-parse", "HEAD")

    def cli(self, *argv, code: int = 0) -> dict:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(feature_flow.main([*argv, "--repo", str(self.repo)]), code)
        return json.loads(output.getvalue())
