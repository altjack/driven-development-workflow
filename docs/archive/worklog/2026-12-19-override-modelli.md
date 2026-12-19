# Scelta dei modelli da progetto e da riga di comando

## Obiettivo
Poter cambiare il modello di autore e reviewer senza reinstallare il pacchetto,
con `models` in `.feature-flow.json` o con `--author` e `--reviewer`. Il tool non
deve usare in silenzio un modello diverso da quello chiesto.

Percorso: [design](../../superpowers/specs/2026-12-19-override-modelli-design.md),
[piano](../../superpowers/plans/2026-12-19-override-modelli.md), implementazione
diretta e un reviewer indipendente alla fine.

## Risultati
- Il runner leggeva solo il `workflow.json` del pacchetto; lo stesso modello era
  ripetuto tra route e fallback.
- Un fallback riscrive autore e reviewer insieme, quindi un gate con override
  non usa i fallback.
- L'autore di default di tutti i gate è Codex. L'utente non ha al momento un
  abbonamento Codex attivo: con l'override si può puntare a Claude.
- La review indipendente non ha trovato difetti critici. Un suo rilievo e uno
  trovato dopo sono stati corretti:
  [gate accettato con modelli vecchi](../bugs/2026-12-19-gate-accettato-modelli-vecchi.md)
  e [flag su workflow completato](../bugs/2026-12-19-flag-su-workflow-completato.md).
- Smentito il rilievo secondo cui `retry` non leggerebbe `.feature-flow.json`:
  lo legge tramite `inspect_repo`, e ora un'asserzione lo verifica.
- Dopo la consegna, `feature-flow run … --author` ha risposto
  `unrecognized arguments`: il comando globale è una copia separata (tool uv
  `driven-development-workflow`), installata da
  `/private/tmp/feature-flow-resume-260k`, cartella non più presente.
- Quella copia ha `context_max_chars` 265000, il repository 250000:
  reinstallando il limite scende. Nelle run salvate che ho elencato non ne
  risulta una in attesa di quel limite.
- Corretto su richiesta dell'utente: dove non gira alcun gate, un modello non
  valido passava senza errore, in `run` e in `--dry-run`. Vedi
  [modello non valido accettato](../bugs/2026-12-19-modello-non-valido-accettato-su-main.md).

## Modifiche
- `feature_flow/routing.py` (nuovo): flag, poi progetto, poi pacchetto.
- `runner.py`, `repo_inspect.py`, `reopen.py`, `resolve.py`: usano le route
  effettive; `run` e `retry` accettano i flag.
- `fallback.py`, `constants.py`: marcatore `custom_routing`, niente fallback.
- `process.py`: `consumer_checks` condivide il caricamento del file, che ora
  accetta `models`. Una chiave sconosciuta è un errore su ogni gate.
- `cli.py`, `config.py`, `__init__.py`: opzioni, `workflow_name`, export.
- Test: `tests/routing_case.py`, `test_routing.py`, `test_routing_flow.py`,
  `test_routing_retry.py`.
- `README.md` superava le 300 righe: sezioni spostate senza riscriverle in
  [esecuzione](../../esecuzione.md), [modelli](../../modelli.md) e
  [artifact e Git](../../artifact-e-git.md).
- `specs/tech-stack.md`: descrive anche l'override.

Nessun commit.

## Verifiche
- `uv run python -m unittest discover -s tests`: 53 test prima, 72 alla fine, OK.
- `uv run feature-flow validate-config`: `valid`.
- `git diff --check`: nessuna segnalazione. File di codice e nuovi test sotto le
  300 righe.
- CLI reale in un repository temporaneo con provider finto: override e flag in
  `--dry-run`, errori con codice 2, run completato. Eseguita prima delle due
  correzioni della review.
- Non eseguita alcuna prova con provider reali.
- Diagnosi del comando installato: `feature-flow run --help` non elenca
  `--author` né `--reviewer`; `uv run feature-flow run --repo . --dry-run
  --author claude/claude-sonnet-5` esce con 0, e anche con `--author pippo`.
- La reinstallazione non è stata provata in isolamento prima di eseguirla.
- Dopo la correzione sui modelli non validi: 73 test OK, `git diff --check`
  senza segnalazioni, `uv run … --author pippo` esce con 2.

## Punti aperti
- Comando globale aggiornato: l'utente ha eseguito la reinstallazione dal
  repository (exit 0). Dopo, `feature-flow run --help` elenca `--author` e
  `--reviewer`, il dry-run con `--author` esce con 0 e `validate-config` è
  `valid`. Vale come copia del momento: dopo altre modifiche va reinstallato.
- Il comando globale non contiene ancora l'ultima correzione: va reinstallato.
- Dalla lettura del codice, `--dry-run` non controlla che autore e reviewer
  usino modelli diversi: l'errore arriva solo avviando il gate.
- Claude come autore non è mai stato provato: con `acceptEdits` potrebbe non
  riuscire a lanciare i test nel gate `code` (deduzione).
- Il nome del modello non è verificato: un refuso emerge alla prima chiamata.
- Minori rimandati: `retry` con due ruoli sullo stesso modello lascia un backup
  inutile in `backups/`; `run_artifact` chiamata da codice su un artifact già
  accettato ignora i flag senza avviso.
- Proposta separata: un solo costruttore dello stato di un gate.
- `tests/test_feature_flow.py` resta oltre le 300 righe, come prima.
