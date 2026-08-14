# Tech Stack

## Linguaggio e runtime

- Python >= 3.11, installato o gestibile tramite `uv`.
- Nessuna dipendenza runtime esterna (`dependencies = []` in `pyproject.toml`).

## Packaging e tool

- Build system: `setuptools>=75` (`build-backend = "setuptools.build_meta"`).
- Package name: `driven-development-workflow`; entry point CLI: `feature-flow`
  (`feature_flow:main`).
- Gestione ambienti, esecuzione e build tramite `uv`:
  - `uv tool install` / `uv tool install --reinstall` per installare la CLI;
  - `uv run feature-flow ...` per eseguire senza installazione globale;
  - `uv build` per generare source distribution e wheel.

## CLI e provider esterni

- Provider richiesti: CLI `codex` e `claude`, con autenticazione valida.
- I provider configurati sono definiti in `feature_flow/workflow.json`.

## Persistenza e formati

- Versionamento tramite Git; il runner richiede un repository Git con almeno
  un commit.
- Artifact di feature in Markdown (`requirements.md`, `plan.md`,
  `validation.md`, `review-ledger.md`).
- Checkpoint versionabile in JSON (`.feature-flow/state.json`), con schema
  descritto in `feature_flow/workflow.schema.json`.
- Configurazione opzionale dei check del progetto consumer in
  `.feature-flow.json` (JSON, comandi come array argv, senza shell).
- Output di `run`/`status` in JSON compatto su stdout; eventi di avanzamento
  come JSON Lines su stderr.
- Stato operativo completo, risposte raw dei provider e log conservati
  localmente sotto `~/.local/state/feature-flow/`.

## Test e validazione

- Test suite eseguita con `unittest`:
  `uv run python -m unittest discover -s tests -v`.
- Validazione della configurazione modelli/fallback:
  `uv run feature-flow validate-config [--config <path>]`.
