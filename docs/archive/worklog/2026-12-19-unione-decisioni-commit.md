# Unione delle due funzioni di decisione sui commit

## Obiettivo

Unire `decide_code_commit` e `decide_artifact_commit` in un'unica funzione parametrizzata, senza cambiare il comportamento. Conservati id dei finding, choices, fasi `code_commit_decision` e `artifact_decision` e il campo `result_commit`. Esclusi altri refactor.

## Risultati

- La duplicazione era ancora presente: due funzioni con la stessa struttura in `feature_flow/run_decisions.py`, con un solo chiamante in `feature_flow/runner.py`.
- L'albero conteneva già, non committata, la correzione del retry di `commit_artifacts`. È stata mantenuta.
- Il commit del codice fallito e poi ritentato non aveva un test.

## Modifiche

- [run_decisions.py](../../../feature_flow/run_decisions.py): le due funzioni sono sostituite da `decide_commit(run, phase)` (righe 44-61). La tabella `COMMIT_DECISIONS` (righe 33-41) associa a ogni fase id del finding, funzione di commit, chiave di stato e domanda di errore. `_commit_code` e `_commit_artifacts` (righe 23-30) uniformano le firme; la prima continua a scrivere `result_commit`.
- [runner.py](../../../feature_flow/runner.py): import (riga 15) e un solo ramo di chiamata (righe 139-141).
- [test_artifact_commit.py](../../../tests/test_artifact_commit.py): nuovo `test_failed_code_commit_can_be_retried` (riga 54).

Alternativa scartata: passare i cinque parametri direttamente da `runner.py`, che avrebbe dovuto importare anche le funzioni di `gitops` e i testi delle domande.

## Verifiche

| Comando | Momento | Esito |
|---|---|---|
| `python3 -m unittest discover -s tests` | codice precedente, con il nuovo test | 77 test, OK |
| `python3 -m unittest discover -s tests` | dopo l'unione | 77 test, OK |
| `git diff --check` | dopo l'unione | nessun errore |

Il nuovo test è di caratterizzazione: passa prima e dopo, e protegge il ramo di errore del commit del codice. Non è stato eseguito il workflow con provider reali.

## Punti aperti

- Nessun commit eseguito: le modifiche si sommano a quelle non committate già presenti.
- `build/lib` contiene ancora i nomi precedenti. È output di build e non è stato rigenerato.
