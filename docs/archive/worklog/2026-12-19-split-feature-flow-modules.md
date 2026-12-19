# Divisione di feature_flow/__init__.py in moduli a singola responsabilità

## Obiettivo

Separare il runner, contenuto in un unico `feature_flow/__init__.py` di 3176 righe, in moduli sotto le 300 righe ciascuno, senza cambiare il comportamento. Andavano mantenuti l'entry point `feature_flow:main` e le modifiche non committate sul retry dei check.

## Risultati

- Il problema era ancora presente: `__init__.py` contava 3176 righe e `run_artifact` da sola ne occupava 568.
- I test patchavano 9 simboli su `feature_flow`: `load_config`, `code_snapshot`, `active_run_dir`, `run_logged_process`, `run_claude`, `run_codex`, `run_consumer_checks`, `PROGRESS_INTERVAL_SECONDS` e `write_json`. Dopo lo split, ogni funzione legge i nomi dal proprio modulo, quindi questi patch andavano spostati sul modulo che usa davvero il simbolo.
- Lo split per intervalli ha prodotto due cicli di import: `gitops`↔`state` attraverso `portable_state_path`, e `state`↔`repo_inspect` attraverso `state_dir_for`. Li ho risolti spostando `portable_state_path` in `gitops` e `state_dir_for` in `state`.

## Modifiche

- `feature_flow/__init__.py`: contiene solo le riesportazioni (`from .x import *`). L'API pubblica e `feature_flow:main` restano invariati.
- Moduli spostati senza modificare il codice:
  - `constants.py`: costanti e `ProviderFailure`.
  - `gitops.py`: Git, hash e commit.
  - `config.py`: validazione e accesso alla configurazione.
  - `artifacts.py`: readiness degli artifact, ledger_field e roadmap_summary.
  - `repo_inspect.py`: `inspect_repo`.
  - `context.py`: context pack e `run_fake`.
  - `state.py`: stato portabile e eventi.
  - `process.py`: processi, schema delle risposte e consumer check; `consumer_checks` arriva qui da `config.py`.
  - `providers.py`: `run_claude` e `run_codex`.
  - `fallback.py`: lock, `call_provider` e fallback.
  - `ledger.py`: ledger e decisioni.
  - `resolve.py`, `lifecycle.py`, `reopen.py`: comandi utente.
  - `cli.py`: `run_docs`, parser e `main`.
- `run_artifact`, scomposta:
  - `run_context.py`: dataclass `Run` con `current_hash`, `save` e `apply_commit_policy`, più `initial_state`.
  - `run_decisions.py`: le due fasi di decisione sul commit.
  - `run_author.py`: `author_step` e `run_checks`, che contiene il retry dei check con `CHECK_MAX_RETRIES`, conservato.
  - `run_review.py`: `review_step`.
  - `runner.py`: orchestratore, con `accepted_shortcut` e il ciclo delle fasi.
- `tests/test_feature_flow.py`: cambiano solo i bersagli dei `mock.patch.object`, spostati sul modulo consumer, ad esempio `feature_flow.run_author.run_consumer_checks` e `feature_flow.run_context.write_json`. Nessuna asserzione è cambiata.

## Verifiche

- `uv run python -m unittest discover -s tests`: 53 test OK prima del lavoro, 53 OK dopo lo split meccanico, 53 OK dopo la scomposizione del runner.
- `uv run python -m feature_flow --help`: funziona. In `pyproject.toml` lo script resta `feature_flow:main` e il simbolo è richiamabile.
- `wc -l`: il modulo più grande è `process.py`, con 282 righe.
- `git diff --check`: pulito.

## Punti aperti

- `tests/test_feature_flow.py` ha 2342 righe. Era già oltre il limite prima di questo lavoro e qui ho cambiato solo i bersagli dei patch; dividerlo è un lavoro separato.
- I generatori temporanei e la patch in `/private/tmp` non fanno parte del repository. Non applicare `/private/tmp/ff-split-1.patch`: è stata rigenerata a partire dal nuovo `__init__.py` e non ha più senso.
