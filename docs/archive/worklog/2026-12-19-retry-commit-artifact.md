# Retry del commit artifact fallito

## Obiettivo

Dopo un commit degli artifact fallito l'utente deve poter rispondere `commit` o `leave uncommitted` e il workflow deve proseguire.

## Risultati

Il difetto era presente. Il ramo di errore apriva `artifact_commit_failed` senza fase di ripresa, che `feature_flow/resolve.py:37-38` rifiuta di risolvere. Dettagli nel [record del bug](../bugs/2026-12-19-retry-commit-artifact.md).

## Modifiche

- `feature_flow/run_decisions.py:61-69`: il ramo di errore riusa `commit_artifacts`, le scelte e la fase `artifact_decision`.
- `tests/test_artifact_commit.py`: nuovo, copre retry e rinuncia. È un file separato perché `tests/test_feature_flow.py` supera già il limite di 300 righe.
- Le due funzioni di decisione non sono state unite.

I file già modificati da altri lavori (`reopen.py`, `run_author.py`, `run_context.py`, `run_review.py`) non sono stati toccati.

## Verifiche

- Test del retry prima della correzione: FAIL per il finding sbagliato.
- `python3 -m unittest discover -s tests`: 76 test, OK.
- `git diff --check`: nessuna segnalazione.
- Il test `leave uncommitted` non è stato visto fallire sul codice precedente: la copia temporanea per farlo non è stata creata.

## Punti aperti

- Un run salvato altrove con `artifact_commit_failed` resterebbe bloccato. Su questa macchina non ne risultano nelle cartelle controllate.
- Dopo un commit fallito i file restano in stage (`feature_flow/gitops.py:129-132`), anche se poi si sceglie `leave uncommitted`. Il comportamento è precedente a questa modifica e non è stato cambiato.
