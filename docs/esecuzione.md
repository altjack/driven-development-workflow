# Eseguire il workflow

## Controllo iniziale

Ispezionare lo stato senza modificare il repository:

```bash
feature-flow status --repo .
```

Simulare il comando `run` senza creare stato operativo o chiamare provider:

```bash
feature-flow run --repo . --dry-run
```

L'output è JSON compatto. Il campo `next` indica il gate corrente e il ruolo che
deve intervenire.

## Validazione senza provider reali

Prima del primo utilizzo è possibile verificare l'orchestrazione con il provider
deterministico integrato:

```bash
feature-flow run --repo . --fake
```

Ogni esecuzione completa un solo gate. Ripetere quindi il comando per attraversare
requirements, piano, codice e validazione:

```bash
feature-flow run --repo . --fake
feature-flow run --repo . --fake
feature-flow run --repo . --fake
feature-flow run --repo . --fake
```

La modalità fake modifica il repository e, durante il gate `code`, crea un
commit di prova. Va quindi utilizzata su un branch o repository sacrificabile.

## Esecuzione reale

Avviare il gate corrente:

```bash
feature-flow run --repo .
```

Il comando coordina autore e reviewer fino a quando il gate viene accettato,
richiede una decisione utente oppure raggiunge il limite massimo di review.
Dopo un gate accettato, eseguire nuovamente lo stesso comando per procedere:

```bash
# 1. requirements.md
feature-flow run --repo .

# 2. plan.md
feature-flow run --repo .

# 3. implementazione e review del codice
feature-flow run --repo .

# 4. validation.md
feature-flow run --repo .
```

Sul percorso felice il workflow si ferma comunque due volte per chiedere il
consenso ai commit (`code_commit` e `commit_artifacts`). Per anticipare
entrambi i consensi al momento del lancio:

```bash
feature-flow run --repo . --commit auto
```

La pre-autorizzazione vale solo per l'invocazione corrente, risponde anche a
una decisione di commit già pendente e viene registrata nel ledger con
`source: run --commit auto`. Ogni altro `needs_user` (finding, check ancora falliti dopo le correzioni,
errori provider) ferma il workflow come sempre; se il commit fallisce, il run
si ferma come in modalità interattiva.

È possibile controllare il progresso in qualsiasi momento:

```bash
feature-flow status --repo .
```

Durante `run`, gli eventi di avanzamento, incluso `provider_progress` ogni 10 secondi
durante una richiesta al provider, sono emessi come JSON Lines su stderr; il JSON finale
resta l'unico output su stdout. `status` espone `last_event`, timestamp e
`run_dir`, dove stdout e stderr del provider sono leggibili anche prima che la chiamata
termini.

`provider_progress` porta anche l'attività in corso del modello, letta dallo stream del
provider dall'ultimo evento: `activity` (per Codex il riassunto del ragionamento, per
Claude il tool in uso o il testo prodotto) e, solo per Claude, `thinking_tokens`
cumulativi. Il testo del thinking di Claude non è disponibile: l'API lo restituisce
redatto, quindi `thinking_tokens` è l'unica misura di quanto sta ragionando. Se in un
intervallo non è arrivato nulla dal provider, i due campi sono assenti.

## Recovery dei provider

Se un provider si ferma per rete, timeout, autenticazione o altro errore tipizzato,
riprovare senza modificare manualmente lo stato:

```bash
feature-flow retry --repo . --reason "network restored"
feature-flow run --repo .
```

Il retry verifica che il target non sia cambiato, conserva le sessioni compatibili,
crea un backup locale di `state.json` e registra l'operazione nel ledger. Per tornare
alle route configurate (progetto, poi pacchetto):

```bash
feature-flow retry --repo . --primary --reason "restore primary routing"
```

Per riprovare con un altro modello senza toccare il working tree:

```bash
feature-flow retry --repo . --author claude/claude-sonnet-5 --reason "switch model"
feature-flow run --repo .
```

## Decisioni richieste all'utente

Quando il workflow restituisce `status: needs_user`, l'output contiene:

- l'identificativo del finding;
- la domanda;
- le eventuali scelte;
- il comando da utilizzare per riprendere.

Registrare la decisione:

```bash
feature-flow resolve FINDING_ID \
  --answer "Decisione e motivazione" \
  --repo .
```

Poi riprendere il gate:

```bash
feature-flow run --repo .
```

Una code review accettata richiede sempre una scelta esplicita, interattiva
oppure anticipata al lancio con `run --commit auto`:

```bash
feature-flow resolve code_commit --answer "commit" --repo .
# oppure: --answer "leave uncommitted"
feature-flow run --repo .
```

Il commit, se scelto, aggiunge soltanto il diff applicativo sottoposto a review.

Se un finding della validation richiede modifiche al codice già accettato:

```bash
feature-flow reopen code --finding FINDING_ID --repo .
feature-flow run --repo .
```

La riapertura conserva il finding nel ledger e invalida la validation precedente.

Per correggere un requisito che invalida design e implementazione:

```bash
feature-flow reopen requirements --reason "usa storico GTM pinnato" --repo .
feature-flow run --repo .
```

Il comando riapre il gate dei requisiti e invalida plan e code, senza staging,
commit o esecuzione del consumer.
