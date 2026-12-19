# Un gate accettato che ripartiva usava i modelli vecchi

## Symptom
Dopo un gate accettato, aggiungendo `models` e modificando l'artifact,
`run --dry-run` mostrava il modello nuovo ma `run` chiamava quello precedente.

## Investigation
Trovato rileggendo `runner.py` e `repo_inspect.py` dopo la review indipendente,
che non l'aveva segnalato. `inspect_repo` usa le route dello stato solo se è
`running` o `needs_user`; `run_artifact` le usava per qualunque stato dello
stesso gate, anche `accepted`.

## Root cause
Le due letture avevano criteri diversi per decidere quando un gate è "in corso".

## Decisions
Un gate accettato che riparte usa la configurazione attuale, ma solo se c'è un
override nel progetto o nello stato. Senza override il comportamento non cambia.
Scartato: far mostrare a `status` le route vecchie, che avrebbe reso il file del
progetto inefficace senza avviso.

## Fix
`run_artifact` ricalcola le route di entrambi i ruoli in quel caso.

## Files touched
- `feature_flow/runner.py`: ricalcolo delle route.
- `tests/test_routing_flow.py`: test di regressione.
- `docs/modelli.md` e spec dell'override: regola documentata.

## Evidence
Prima della correzione il test falliva con `claude-opus-5` al posto di
`my-reviewer`. Dopo: `uv run python -m unittest discover -s tests`, 72 test OK.
Provato solo con provider finti.

## Regression coverage
`test_accepted_gate_that_runs_again_uses_the_current_configuration`.
