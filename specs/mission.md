# Mission

## Cos'è

`feature-flow` è un runner deterministico per sviluppare una feature attraverso
quattro gate indipendenti:

1. definizione e review dei requirements;
2. definizione e review del piano;
3. implementazione e review del codice;
4. validazione E2E e review finale.

## Come funziona

Il runner è implementato in Python ma è utilizzabile su repository scritti in
qualsiasi linguaggio: opera tramite Git, file Markdown e processi esterni,
senza imporre uno stack applicativo al progetto consumer. Riceve il percorso
del repository consumer tramite `--repo` e non va installato come dipendenza
applicativa del progetto.

Coordina autore e reviewer fino a quando ogni gate viene accettato, richiede
una decisione utente oppure raggiunge il limite massimo di review. Un
artifact è considerato accettato solo se il suo hash corrente coincide con
quello approvato nel ledger e non restano elementi aperti.

## Artifact e stato

Per ogni feature branch produce, sotto `specs/features/<branch>/`:
`requirements.md`, `plan.md`, `validation.md`, `review-ledger.md` e un
checkpoint versionabile `.feature-flow/state.json` (solo stato di gate, hash,
route e finding). Il ledger registra hash, round di review, modelli
utilizzati, decisioni e commit del codice.

Lo stato operativo completo, le risposte raw dei provider e i log restano
locali sotto `~/.local/state/feature-flow/` e non vengono aggiunti al
progetto consumer.

## Comportamento rispetto a Git

Il runner:

- rifiuta branch detached e non avvia il workflow operativo su `main` o
  `master`;
- esclude `specs/` dal diff applicativo sottoposto alla code review;
- esclude file sensibili comuni, chiavi, `.env*` e `node_modules`;
- committa il codice accettato solo dopo consenso esplicito dell'utente,
  interattivo o anticipato al lancio con `run --commit auto`;
- rileva modifiche successive tramite hash e riapre il gate necessario;
- consente un solo writer concorrente per repository e branch.

Il commit degli artifact (requirements, plan, validation, ledger, checkpoint)
è separato dal commit applicativo del codice.

## Contesto opzionale per i modelli

Autori e reviewer possono ricevere contesto aggiuntivo da file opzionali del
progetto consumer: `AGENTS.md`, `CLAUDE.md`, `specs/mission.md`,
`specs/tech-stack.md`, `specs/roadmap.md`. Il runner include soltanto la
sezione roadmap attiva e rifiuta context pack oltre i budget configurati in
`workflow.json`.
