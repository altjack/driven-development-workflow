# Un flag su un workflow completato riscriveva lo stato

## Symptom
`run --author X` a workflow completato restituiva `accepted` senza eseguire
nulla, ma salvava `X` come autore nello stato e nel checkpoint versionato.

## Investigation
Segnalato dal reviewer indipendente leggendo il codice, poi riprodotto con un
test che completa i quattro gate.

## Root cause
`run_artifact` applicava e salvava i flag prima di controllare se il gate era
già accettato e invariato.

## Decisions
In quel caso i flag vengono ignorati e lo stato non si tocca. Scartato
l'errore esplicito: cambierebbe l'esito di un `run` oggi innocuo.

## Fix
La condizione di salvataggio esclude il gate accettato con target invariato.

## Files touched
- `feature_flow/runner.py`: condizione sul salvataggio dei flag.
- `tests/test_routing_flow.py`: test di regressione.

## Evidence
Prima della correzione il test falliva (`too-late` nello stato). Dopo:
`uv run python -m unittest discover -s tests`, 72 test OK.

## Regression coverage
`test_flag_on_a_completed_workflow_changes_nothing`.
