# Modello non valido accettato dove non gira alcun gate

## Symptom
Su `main`, `feature-flow run --repo . --dry-run --author pippo` usciva con 0 e
rispondeva `idle`, senza segnalare il valore sbagliato. Lo stesso valeva per
`run` senza `--dry-run` e per un `models` non valido in `.feature-flow.json`.

## Investigation
Scoperto controllando il comando reinstallato. In un primo momento sembrava un
limite del solo `--dry-run`; la lettura dei chiamanti ha mostrato che anche
`run_docs` e `run_artifact` chiamavano `inspect_repo` senza i flag.

## Root cause
Flag e `models` venivano letti solo da `effective_workflow`, che `inspect_repo`
chiamava dopo le due uscite anticipate (branch principale e cartella della
feature mancante). Senza un gate, nessuno li guardava.

## Decisions
La validazione sta in `inspect_repo`, prima delle uscite, perché è il passaggio
comune di `status`, `run` e `--dry-run`. Scartato un controllo separato nella
CLI: avrebbe duplicato il parsing e lasciato fuori `.feature-flow.json`.

Effetto voluto: anche `status` e `commit-artifacts` su `main` ora rifiutano un
`.feature-flow.json` non valido, come già accadeva su un branch di feature.

## Fix
`inspect_repo` chiama `effective_workflow` prima delle uscite anticipate;
`run_docs` e `run_artifact` gli passano i flag.

## Files touched
- `feature_flow/repo_inspect.py`: validazione prima delle uscite anticipate.
- `feature_flow/cli.py`: `run_docs` passa i flag a `inspect_repo`.
- `feature_flow/runner.py`: `run_artifact` passa i flag a `inspect_repo`.
- `tests/test_routing_flow.py`: test di regressione.

## Evidence
- Test nuovo fallito prima della correzione (dry-run, `--fake`, chiamata da
  codice), poi `uv run python -m unittest discover -s tests`: 73 test OK.
- Sul repository reale, con `uv run`: `--author pippo` esce con 2, un valore
  valido esce con 0. `git diff --check` senza segnalazioni.
- Non provato con provider reali né con il comando globale reinstallato dopo la
  correzione.

## Regression coverage
`test_invalid_model_is_rejected_even_where_no_gate_runs` in
`tests/test_routing_flow.py`.
