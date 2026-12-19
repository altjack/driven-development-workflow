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

Se un check fallisce, il runner restituisce all'autore comando, exit code e percorsi
dei log, con al massimo due correzioni automatiche per gate, anche attraverso le
riprese. La review parte dopo il superamento dei check; esaurite le correzioni,
il workflow si ferma in `needs_user`. Ogni tentativo conserva log separati.
La validazione mantiene il divieto di modificare codice già accettato: se serve
una correzione applicativa, usare `reopen code` sul finding dopo l'arresto.
L'output e il ledger espongono `checks_status`: `passed`, `failed`,
`not_configured` (nessun check indipendente configurato) o `not_run`.

## Documentazione

- [Eseguire il workflow](docs/esecuzione.md): stato, prova senza provider, esecuzione, recovery e decisioni richieste.
- [Scegliere i modelli](docs/modelli.md): override nel progetto e flag al lancio.
- [Artifact e comportamento Git](docs/artifact-e-git.md): file prodotti, commit e regole sul working tree.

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
modelli, trigger duplicati e raggiungibilità dei fallback. Una route senza fallback
ferma il workflow in `needs_user`.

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
