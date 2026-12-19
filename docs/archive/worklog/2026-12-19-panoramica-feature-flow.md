# Panoramica del progetto feature-flow

## Obiettivo

Dare una panoramica del progetto, in sola lettura.

## Risultati

- `feature-flow` (package `driven-development-workflow`, v0.1.0) è una CLI Python senza dipendenze runtime: autore e reviewer attraversano quattro gate (requirements, piano, codice, validazione E2E).
- Modelli, fallback e limiti stanno in [workflow.json](../../../feature_flow/workflow.json).
- Il runner è tutto in [`feature_flow/__init__.py`](../../../feature_flow/__init__.py) (3176 righe; `run_artifact` alle righe 2510-3077).
- [roadmap.md](../../../specs/roadmap.md) è ancora il template vuoto.
- Le modifiche non committate preesistenti aggiungono fino a 2 correzioni automatiche dei check falliti, il campo `checks_status`, il limite `accepted_code_max_chars` e l'esclusione dei file `.env`.
- La cartella `project-pluto` contiene solo `.git` e `.gitignore`.

## Modifiche

Nessuna modifica a codice o configurazione. L'unico file creato è questo work log. È stata proposta una card per dividere il file monolitico.

## Verifiche

- `uv run python -m unittest discover -s tests`: 53 test eseguiti, tutti passati, sullo stato con le modifiche non committate.
- Non letti: il corpo di `run_artifact` oltre alle parti toccate dal diff e la spec in `docs/superpowers/specs/`. La descrizione del comportamento viene soprattutto da README e configurazione.

## Punti aperti

- Dividere `feature_flow/__init__.py` in moduli (card proposta, non avviata).
