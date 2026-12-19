from __future__ import annotations

from pathlib import Path


CONFIG_PATH = Path(__file__).with_name("workflow.json")


PROMPTS_DIR = Path(__file__).with_name("prompts")


TEMPLATES_DIR = Path(__file__).with_name("templates")


MAIN_BRANCHES = {"main", "master"}


CONFIG_VERSION = 1


WORKFLOW_NAMES = ("docs", "code", "e2e")


ROLES = ("author", "reviewer")


PROVIDERS = {"claude", "codex"}


EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra"}


CODEX_SANDBOXES = {"read-only", "workspace-write", "danger-full-access"}


CONSUMER_CONFIG = ".feature-flow.json"


PORTABLE_STATE = Path(".feature-flow/state.json")


PROGRESS_INTERVAL_SECONDS = 10


CHECK_MAX_RETRIES = 2


BOOTSTRAP_STATE = Path("specs/.feature-flow-bootstrap.json")


PORTABLE_STATE_FIELDS = {
    "version",
    "branch",
    "unit",
    "status",
    "phase",
    "resume_phase",
    "review_round",
    "target_hash",
    "base_commit",
    "accepted_code_hash",
    "author_model",
    "reviewer_model",
    "author_route",
    "reviewer_route",
    "target_author_provider",
    "target_author_model",
    "findings",
    "finding",
    "resolutions",
    "fallbacks",
    "retries",
    "tests",
    "pending_review",
    "pending_artifact_commit",
    "reopened_from",
    "result_commit",
    "code_commit",
    "check_retries",
    "custom_routing",
}


class ProviderFailure(ValueError):
    def __init__(self, message: str, category: str = "provider_internal"):
        super().__init__(message)
        self.category = category
