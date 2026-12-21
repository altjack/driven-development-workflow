---
name: xreview
description: Before declaring a code change or a plan finished, get an independent review from a model of another provider with the `xreview` CLI and fix every blocking finding.
---

# xreview

Use this when you have finished a change (code, plan or spec) and before you tell the user it is done.

1. Run from the repository root:
   - code on a branch: `xreview --base main` (add `--context <plan file>` when a plan exists);
   - a plan or spec: `xreview --file <path> [--context <requirements>]`.
2. Read the JSON on stdout:
   - `accepted` (exit 0): report it, listing any `minor` findings as optional notes;
   - `checks_failed` (exit 1): fix the failing check (logs in `checks[].logs`), then rerun;
   - `needs_changes` (exit 1): fix each `blocker`/`critical`/`major` finding, then rerun;
   - `error` (exit 2): report `error` to the user; do not treat it as a pass.
3. If you disagree with a blocking finding, do not silently ignore it: tell the user which finding,
   why, and let them decide.
4. Stop after three review rounds that still return `needs_changes` and ask the user.

Never pass `--reviewer` with the same provider that wrote the change: the value of the review is
that a different model family looks at it.
