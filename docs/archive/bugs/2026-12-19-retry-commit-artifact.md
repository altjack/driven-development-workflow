# Il commit artifact fallito non si poteva ritentare

## Symptom

Dopo un commit degli artifact fallito il workflow restava in `needs_user` con il finding `artifact_commit_failed`, senza scelte e senza modo di riprendere.

## Investigation

- `decide_artifact_commit` chiamava `needs_user` senza `resume_phase`.
- `feature_flow/resolve.py:37-38` rifiuta con «finding cannot be resumed automatically» ogni finding senza `resume_phase`: il problema era quindi più grave di una ripresa dalla fase sbagliata. Questo rifiuto è letto dal codice, non eseguito.
- Il percorso gemello `decide_code_commit` riusa id, scelte e fase e non ha il difetto.

## Root cause

Il ramo di errore creava un finding nuovo che nessun consumatore conosceva: `resolve_finding`, `apply_commit_policy`, `latest_answer` e il ledger riconoscono `commit_artifacts`.

## Decisions

- Riusare `commit_artifacts`, `CHOICES` e `artifact_decision`, come fa il commit del codice.
- Non unire le due funzioni di decisione: era facoltativo e non serve alla correzione.

## Fix

Il ramo di errore di `decide_artifact_commit` riapre `commit_artifacts` con le scelte `commit` / `leave uncommitted` e ripresa in `artifact_decision`. Di conseguenza, `run --commit auto` ritenta il commit al lancio successivo, come già avviene per il codice (`feature_flow/run_context.py:42-56`).

## Files touched

- `feature_flow/run_decisions.py:51-60`: ramo di errore di `decide_commit` (il `ValueError` del commit imposta la domanda di errore e `needs_user` riapre il finding con `CHOICES` e la fase di ripresa). Id e fase del commit artifact sono nella tabella `COMMIT_DECISIONS` a `feature_flow/run_decisions.py:38-40`.
- `tests/test_artifact_commit.py`: nuovo, due test con un hook `pre-commit` che fa fallire il commit.

## Evidence

- `python3 -m unittest discover -s tests -p 'test_artifact_commit.py'` prima della correzione: FAIL, `artifact_commit_failed` invece di `commit_artifacts`.
- `python3 -m unittest discover -s tests` dopo la correzione: 77 test, OK. Output rilevato il 2026-12-21 (ultime righe):

  ```text
  ----------------------------------------------------------------------
  Ran 77 tests in 35.916s

  OK
  ```

- `git diff --check`: nessuna segnalazione.
- Nessun run salvato con `artifact_commit_failed` in `~/.local/state/feature-flow` né negli snapshot sotto `~/Projects` e `~/SoloCode`.

## Regression coverage

`test_failed_artifact_commit_can_be_retried` è stato visto fallire senza la correzione. `test_failed_artifact_commit_can_be_left_uncommitted` è stato aggiunto dopo ed è stato eseguito solo con la correzione.

Verifica del 2026-12-21:

- `feature_flow/resolve.py:37-38` controllato sul file: la riga 37 è `if not state.get("resume_phase") and not is_manual_code_resolution:` e la 38 solleva `finding cannot be resumed automatically`. Il riferimento è corretto e pertinente.
- Rivalidazione su una copia pulita di HEAD `c946b32` estratta con `git archive` in una cartella `mktemp -d`, senza toccare il worktree sporco. Prima i due run senza correzione (solo il file di test copiato), poi i due run con i 6 file `feature_flow/*.py` della working copy copiati nella stessa cartella. La cartella è stata rimossa al termine. Comando per ogni run:

  ```bash
  python3 -m unittest discover -s tests -p test_artifact_commit.py -k test_failed_artifact_commit_can_be_retried -v
  ```

  | Variante | Run | Esito | Exit | Durata |
  |---|---|---|---|---|
  | Senza correzione | 1 | `FAILED (failures=1)` | 1 | 1.370s |
  | Senza correzione | 2 | `FAILED (failures=1)` | 1 | 1.159s |
  | Con correzione | 1 | `OK` | 0 | 1.447s |
  | Con correzione | 2 | `OK` | 0 | 1.394s |

  Asserzione fallita senza la correzione, identica nei due run (`tests/test_artifact_commit.py:28`, chiamata da riga 34):

  ```text
  AssertionError: Tuples differ: ('needs_user', 'artifact_commit_failed') != ('needs_user', 'commit_artifacts')
  ```

  L'esito è stabile in entrambe le varianti. Un primo tentativo con `python3 -m unittest tests.test_artifact_commit...` non aveva eseguito il test: si fermava all'import di `routing_case`, che è nel path solo con `discover -s tests`. Quel tentativo non è stato contato come prova.
