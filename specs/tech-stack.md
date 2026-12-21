# Tech Stack

## Linguaggio e runtime

- Python >= 3.11, installato o gestibile tramite `uv`.
- Nessuna dipendenza runtime esterna (`dependencies = []` in `pyproject.toml`).

## Packaging e tool

- Build system: `setuptools>=75`.
- Package `xreview`, entry point CLI `xreview` (`xreview:main`).
- `uv tool install` per installare la CLI, `uv run xreview ...` senza installazione,
  `uv build` per sdist e wheel.

## Provider esterni

- CLI `codex` (`codex exec -s read-only --output-schema`) o `claude`
  (`claude -p --permission-mode plan --json-schema`), autenticate.

## Formati

- Configurazione facoltativa `.xreview.json` nel repository consumer.
- Output: un oggetto JSON su stdout, exit code 0/1/2.
- Log e risposte raw sotto `$XDG_STATE_HOME/xreview/` (default `~/.local/state/xreview/`).

## Test

- `unittest`: `uv run python -m unittest discover -s tests -v`. Il provider viene
  sostituito da un reviewer finto e i repository sono Git temporanei.
