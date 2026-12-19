"""Deterministic feature workflow runner."""

from __future__ import annotations

import sys

from .constants import *  # noqa: F401,F403
from .gitops import *  # noqa: F401,F403
from .config import *  # noqa: F401,F403
from .routing import *  # noqa: F401,F403
from .artifacts import *  # noqa: F401,F403
from .repo_inspect import *  # noqa: F401,F403
from .context import *  # noqa: F401,F403
from .state import *  # noqa: F401,F403
from .process import *  # noqa: F401,F403
from .providers import *  # noqa: F401,F403
from .fallback import *  # noqa: F401,F403
from .ledger import *  # noqa: F401,F403
from .resolve import *  # noqa: F401,F403
from .lifecycle import *  # noqa: F401,F403
from .reopen import *  # noqa: F401,F403
from .runner import *  # noqa: F401,F403
from .cli import *  # noqa: F401,F403


if __name__ == "__main__":
    sys.exit(main())
