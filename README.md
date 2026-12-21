# xreview

`xreview` fa giudicare il lavoro di un agente da un modello di un **altro provider**,
dopo che i check deterministici del progetto sono passati.

```text
diff o documento ──► check (.xreview.json) ──► reviewer read-only ──► JSON + exit code
                       │ falliti                (altro provider)
                       └──► checks_failed, nessuna chiamata al modello
```

Nasce come riduzione di `feature-flow`, il runner a quattro gate
(requirements → plan → code → validation) di questo repository. L'orchestrazione
(pianificare, scrivere, correggere) la fa l'agente in cui lavori. `xreview` fa solo il
giudice indipendente. Il runner precedente resta nella history git, fino al commit
`24e7e19`.

## Prerequisiti

- [uv](https://docs.astral.sh/uv/), Git, Python 3.11 o successivo.
- La CLI del provider reviewer (`codex` o `claude`), autenticata.

```bash
uv tool install /path/to/feature-flow
xreview --help
```

## Uso

```bash
xreview                                   # diff da HEAD, file non tracciati inclusi
xreview --base main                       # tutto il lavoro del branch rispetto a main
xreview --base main --context docs/plan.md  # diff confrontato con un piano
xreview --file docs/plan.md --context docs/requirements.md  # review di un documento
xreview --reviewer claude/claude-opus-5/high  # cambia reviewer per questa esecuzione
xreview --dry-run                         # costruisce target e prompt, non chiama nulla
```

Lo stdout è un oggetto JSON. Una riga su stderr indica il reviewer in uso.

| `status` | exit | Significato |
|---|---|---|
| `accepted` | 0 | nessun finding `blocker`, `critical` o `major` |
| `needs_changes` | 1 | almeno un finding bloccante (vedi `findings`) |
| `checks_failed` | 1 | un check è fallito: il modello non viene chiamato |
| `dry_run` | 0 | solo anteprima: `prompt_chars` indica la dimensione |
| `error` | 2 | errore di config, git, provider o hash (`error`) |

Lo stato lo calcola il codice a partire dalle severità, non lo dichiara il modello.
I finding `minor` sono note e non bloccano mai. Il reviewer deve restituire l'hash
del target che ha ricevuto: se non coincide l'esito è `error`, mai `accepted`.

Dal diff restano sempre esclusi i file `.env*`, chiavi (`.pem`, `.key`, …), credenziali,
`node_modules`, `.next`, `.cursor` e `graphify-out`. L'elenco compare in `target.excluded`.
Le stesse regole valgono per `--file` e `--context`: un file escluso o fuori dal repository
viene rifiutato, non letto. Il contenuto binario dei file non tracciati non viene inviato.

Limite noto: le esclusioni si basano sul percorso. Un segreto copiato o rinominato dentro
un file dal nome innocuo (es. `.env` → `config.txt`) viene inviato. Per questo caso serve
uno scanner di segreti, per esempio un check in `.xreview.json`.

Log, risposte raw e stdout/stderr dei check restano fuori dal repository, sotto
`$XDG_STATE_HOME/xreview/` (default `~/.local/state/xreview/`). Il percorso è in `run_dir`.

## Configurazione: `.xreview.json`

Facoltativa, nella root del repository consumer:

```json
{
  "reviewer": "codex/gpt-5.6-luna/high",
  "checks": [
    {"name": "test", "command": ["npm", "test"], "timeout_seconds": 300}
  ],
  "timeout_seconds": 1500,
  "max_chars": 250000
}
```

- `reviewer`: `provider/model[/effort]`, con provider `codex` o `claude`. Default
  `codex/gpt-5.6-luna/high`. Il nome del modello non viene verificato: un modello
  sbagliato o non disponibile per il tuo account emerge alla prima chiamata come
  `error` (vedi `provider_logs.stdout`). Scegli un provider diverso da quello dell'agente
  che ha scritto il codice.
- `checks`: comandi argv senza shell, eseguiti in ordine prima della review del diff.
  Non vengono eseguiti con `--file` né con `--dry-run`.
- `max_chars`: oltre questo limite il prompt viene rifiutato, mai troncato.

Migrazione da `.feature-flow.json`: copia in `checks` la lista che prima stava sotto
`checks.code`. Gli override `models` vanno sostituiti con `reviewer`.

## Integrazione

- **Agente (Claude Code, Codex, …):** chiedi all'agente di eseguire `xreview --base main`
  prima di dichiarare finito il lavoro e di correggere ogni finding bloccante.
  Una skill pronta è in
  [integrations/claude-code/xreview/SKILL.md](integrations/claude-code/xreview/SKILL.md).
- **CI:** esegui `xreview --base origin/main` come step della pipeline. L'exit code
  diverso da 0 blocca la PR.

## Sviluppo

```bash
uv run python -m unittest discover -s tests -v
uv run xreview --dry-run
uv build
```
