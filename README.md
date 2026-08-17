# Driven Development Workflow

`feature-flow` è un runner deterministico per sviluppare una feature attraverso
quattro gate indipendenti:

1. definizione e review dei requirements;
2. definizione e review del piano;
3. implementazione e review del codice;
4. validazione E2E e review finale.

Il runner è implementato in Python, ma può essere utilizzato su repository
scritti in qualsiasi linguaggio. Opera tramite Git, file Markdown e processi
esterni, senza imporre uno stack applicativo al progetto consumer.

## Prerequisiti

Sulla macchina che esegue il workflow devono essere disponibili:

- [uv](https://docs.astral.sh/uv/);
- Git;
- Python 3.11 o successivo, installato o gestibile da `uv`;
- le CLI dei provider configurati in `feature_flow/workflow.json`;
- autenticazione valida per le CLI `codex` e `claude`.

Il progetto consumer deve essere un repository Git con almeno un commit. Prima
di iniziare è consigliato avere un working tree pulito: durante il gate `code`
il runner crea automaticamente un commit con le modifiche accettate.

## Installazione

Da un checkout di questo repository:

```bash
uv tool install /path/to/driven-development-workflow
```

Verificare che il comando sia disponibile:

```bash
feature-flow --help
```

Per aggiornare l'installazione dopo una nuova versione:

```bash
uv tool install --reinstall /path/to/driven-development-workflow
```

Il package non deve essere copiato o installato come dipendenza applicativa nel
progetto consumer: `feature-flow` è un tool globale e riceve il percorso del
repository tramite `--repo`.

## Preparazione di un progetto

Se `specs/` non esiste, inizializzalo prima del primo `start`:

```bash
feature-flow bootstrap --repo .
# leggi specs/mission.md e approva:
feature-flow bootstrap --approve --repo .
# genera e approva poi specs/tech-stack.md nello stesso modo
```

Il bootstrap crea `specs/features/` e un template di `specs/roadmap.md`, senza scegliere
task. Claude Sonnet 5 crea soltanto le bozze mancanti di mission e tech stack dopo aver
letto `CLAUDE.md` e/o `README.md` quando presenti.

Da `main` o `master`, con working tree pulito, aprire una task roadmap:

```bash
cd /path/to/project
feature-flow start --task 4.5 --branch feature/user-login --repo .
```

`start` richiede una task aperta e univoca, rifiuta altre task attive e collisioni,
crea il branch e `specs/features/<branch>/` e marca la task `[~]`. Non crea commit e
non esegue push. Il workflow operativo non viene eseguito direttamente su `main` o
`master`.

La struttura minima del progetto diventa:

```text
project/
├── .git/
├── specs/
│   └── features/
│       └── feature/
│           └── user-login/
└── ...
```

È possibile fornire ulteriore contesto ai modelli attraverso questi file
opzionali:

```text
AGENTS.md
CLAUDE.md
specs/mission.md
specs/tech-stack.md
specs/roadmap.md
```

`specs/roadmap.md` dovrebbe descrivere la task selezionata, mentre missione e
tech stack aiutano autori e reviewer a rispettare i contratti del progetto.
Il runner include soltanto la sezione roadmap attiva e rifiuta context pack oltre i
budget configurati in `workflow.json`.

Le task di roadmap riconosciute usano una sezione e una riga stato esplicite:

```markdown
## Fase 4.5 — UI upload token

> **Stato**: `[ ]` da iniziare → branch `feature/upload-token`
```

I marker supportati sono `[ ]`, `[~]` e `[x]`. Checkbox interne alla descrizione non
vengono contate; `status` segnala ID duplicati, stati mancanti e più fasi attive.

Per eseguire verifiche deterministiche dopo l'autore `code` o `validation`, aggiungere
al repository consumer una configurazione senza shell:

```json
{
  "checks": {
    "code": [
      {"name": "test", "command": ["npm", "test"], "timeout_seconds": 300}
    ],
    "validation": []
  }
}
```

I comandi di `.feature-flow.json` sono array argv portabili; exit code, durata e log
restano separati dai test dichiarati dal modello nel ledger.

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
`source: run --commit auto`. Ogni altro `needs_user` (finding, check falliti,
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
alle route iniziali configurate:

```bash
feature-flow retry --repo . --primary --reason "restore primary routing"
```

## Artifact prodotti

Per il branch `feature/user-login`, il workflow produce:

```text
specs/features/feature/user-login/
├── .feature-flow/
│   └── state.json
├── requirements.md
├── plan.md
├── validation.md
└── review-ledger.md
```

Il ledger registra hash, round di review, modelli utilizzati, decisioni e
commit del codice. Un artifact viene considerato accettato soltanto se il suo
hash corrente coincide con quello approvato nel ledger e non restano elementi
aperti.

Al termine della validation il workflow richiede un consenso esplicito prima di
committare i quattro artifact e il checkpoint sanitizzato (salvo pre-autorizzazione
con `run --commit auto`). Per autorizzare il commit:

```bash
feature-flow resolve commit_artifacts --answer "commit" --repo .
feature-flow run --repo .
```

Per chiudere il workflow lasciandoli nel working tree:

```bash
feature-flow resolve commit_artifacts \
  --answer "leave uncommitted" \
  --repo .
feature-flow run --repo .
```

Se la validation è ancora in `needs_user`, gli stessi file possono essere
versionati senza dichiarare completato il workflow:

```bash
feature-flow commit-artifacts --pending --repo .
```

Il comando registra hash e finding aperti nel ledger, mantiene il blocco della
validation ed è idempotente in caso di retry.

Il commit degli artifact è separato dal commit applicativo e include soltanto i file
elencati sopra. Dopo questa decisione, `status` restituisce lo stato terminale
`completed` con `next.action: none`.

Lo stato operativo completo, le risposte raw dei provider e i log non vengono aggiunti
al progetto. Sono conservati localmente sotto:

```text
~/.local/state/feature-flow/
```

Il checkpoint versionabile `.feature-flow/state.json` contiene soltanto stato di gate,
hash, route e finding: esclude metadati del run attivo, log e sessioni provider. Su un
nuovo checkout `status` lo legge senza scrivere file locali; il primo comando operativo
crea il nuovo stato locale e riparte con sessioni provider nuove.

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

## Comportamento Git

Il runner:

- rifiuta branch detached e non avvia feature su `main` o `master`;
- esclude `specs/` dal diff applicativo sottoposto alla code review;
- esclude file sensibili comuni, chiavi, `.env*` e `node_modules`;
- committa il codice accettato solo dopo consenso esplicito;
- rileva modifiche successive tramite hash e riapre il gate necessario;
- consente un solo writer concorrente per repository e branch.

Non iniziare un gate `code` con modifiche applicative non correlate nel working
tree: potrebbero entrare nel diff della feature.

## Utilizzo da un'altra directory

Non è necessario entrare nel repository consumer:

```bash
feature-flow status --repo /path/to/project
feature-flow run --repo /path/to/project
```

## Sviluppo del package

Validare la configurazione dei modelli e dei fallback:

```bash
uv run feature-flow validate-config
```

Per controllare un file candidato senza sostituire quello incluso nel package:

```bash
uv run feature-flow validate-config --config /path/to/workflow.json
```

La validazione controlla versione, campi richiesti, sandbox Codex, indipendenza dei
modelli, trigger duplicati, copertura delle route terminali e raggiungibilità dei
fallback.

Eseguire la suite:

```bash
uv run python -m unittest discover -s tests -v
```

Costruire source distribution e wheel:

```bash
uv build
```

Durante lo sviluppo, la CLI può essere eseguita senza installazione globale:

```bash
uv run feature-flow --help
```
