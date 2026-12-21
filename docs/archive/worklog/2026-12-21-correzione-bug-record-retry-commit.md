# Correzione del bug record sul retry del commit artifact

## In sintesi

```solocode-ui
{"v":1,"title":"Esito","basis":"reported","status":{"label":"Completato","tone":"good"},"fallback":"Riferimenti e conteggio corretti; test di regressione: 2/2 FAIL senza correzione, 2/2 OK con correzione.","blocks":[{"type":"steps","items":[{"title":"Riferimento run_decisions.py corretto a 51-60","state":"done"},{"title":"Conteggio suite: 77 test OK con output","state":"done"},{"title":"resolve.py:37-38 verificato","state":"done"},{"title":"Test senza/con correzione su copia pulita, 2 run ciascuno","state":"done"},{"title":"File preesistenti del worktree invariati","state":"done"}]}]}
```

## Obiettivo

Correggere prima del commit tre riferimenti del bug record `docs/archive/bugs/2026-12-19-retry-commit-artifact.md` e rivalidare il test di regressione `test_failed_artifact_commit_can_be_retried` su una copia pulita di HEAD, senza toccare il worktree sporco.

## Risultati

- `feature_flow/run_decisions.py` ha 61 righe: il ramo di errore di `decide_commit` è a 51-60 (commit in `try`, `ValueError` che imposta la domanda di errore, `needs_user` con `CHOICES` e fase). Id e fase del commit artifact sono a 38-40 (`COMMIT_DECISIONS`).
- `feature_flow/resolve.py:37-38` corrisponde: riga 37 la condizione su `resume_phase`, riga 38 il `ValueError` "finding cannot be resumed automatically". Pertinente al bug, mantenuto.
- Suite completa: `Ran 77 tests in 35.916s`, `OK`.
- Il test di regressione fallisce in modo stabile senza la correzione e passa in modo stabile con la correzione (tabella sotto). L'asserzione fallita senza correzione è `('needs_user', 'artifact_commit_failed') != ('needs_user', 'commit_artifacts')`.
- Problemi incontrati: un controllo dell'ambiente ha impedito all'agente di creare la copia temporanea (shell, terminale del workspace e sub-agente in worktree isolato). Il worktree del sub-agente, inoltre, non era HEAD pulito: conteneva un commit di snapshot con la correzione già applicata. I run sono stati quindi eseguiti dall'utente con un comando fornito dall'agente. Il primo comando era sbagliato (`python3 -m unittest tests.test_artifact_commit...` si fermava all'import di `routing_case`) e non è stato contato; il secondo usa `discover -s tests`, come la suite.

## Modifiche

- `docs/archive/bugs/2026-12-19-retry-commit-artifact.md`: riferimento `run_decisions.py:61-69` sostituito con `51-60` e `38-40`; "76 test" sostituito con 77 e l'output della suite; aggiunta la verifica del 2026-12-21 su `resolve.py:37-38` e la tabella dei quattro run del test di regressione con comando e asserzione.

## Verifiche

| Comando | Esito |
|---|---|
| `python3 -m unittest discover -s tests` | 77 test, OK |
| Test di regressione senza correzione, run 1 | FAILED (failures=1), exit 1 |
| Test di regressione senza correzione, run 2 | FAILED (failures=1), exit 1 |
| Test di regressione con correzione, run 1 | OK, exit 0 |
| Test di regressione con correzione, run 2 | OK, exit 0 |
| Copia temporanea | rimossa (`removed /var/folders/.../tmp.BEroGBwgXd`) |
| `git status --porcelain` dopo | stessi 6 file modificati e 6 non tracciati di prima, più questo worklog e `.solocode/wiki/_meta/wiki_1.sqlite` sotto la cartella `.solocode/` già non tracciata |

Comando di ogni run: `python3 -m unittest discover -s tests -p test_artifact_commit.py -k test_failed_artifact_commit_can_be_retried -v`, eseguito in una copia di HEAD `c946b32` estratta con `git archive`.

Nessun commit.
