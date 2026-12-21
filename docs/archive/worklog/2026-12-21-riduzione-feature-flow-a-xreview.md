# Riduzione di feature-flow al nucleo xreview

## In sintesi

```solocode-ui
{"v":1,"title":"Da runner a gate a xreview","basis":"reported","status":{"label":"Completato, 1 limite aperto","tone":"good"},"fallback":"Il runner a 4 gate (8.386 righe tracciate) è stato sostituito da xreview: 9 file Python per 530 righe di codice, 208 di test. 18 test verdi, 3 review reali Codex.","blocks":[{"type":"metrics","items":[{"label":"Righe codice pacchetto","value":530},{"label":"Righe test","value":208},{"label":"Test","text":"18/18 OK"},{"label":"Review reali Codex","value":3}]}]}
```

```solocode-ui
{"v":1,"title":"Passi","basis":"reported","fallback":"Analisi, design, implementazione, test, 3 giri di review Codex con 5 finding (4 corretti, 1 documentato).","blocks":[{"type":"steps","items":[{"title":"Verdetto: tenere solo la review cross-provider","state":"done"},{"title":"Nuovo pacchetto xreview e rimozione del runner","state":"done"},{"title":"Test con reviewer finto e dry-run sul repo reale","state":"done"},{"title":"3 review reali con Codex: 4 finding corretti","state":"done"},{"title":"Segreti rinominati in file innocui","state":"pending"}]}]}
```

## Obiettivo

L'utente ha scelto l'opzione B dell'analisi precedente. `feature-flow` non doveva più
essere un runner a quattro gate, ma un nucleo "cross-review". I check deterministici
passano prima. Poi un modello di un altro provider giudica, in sola lettura, il diff o un
documento, e restituisce un verdetto JSON con exit code, usabile da un agente o dalla CI.

## Risultati

- Le parti riusabili del runner erano tre: le chiamate headless a `claude`/`codex` con
  schema JSON (`providers.py`), l'esecuzione dei check e dei processi con timeout
  (`process.py`), le esclusioni dei file sensibili (`gitops.py`). Tutto il resto (gate,
  ledger, fallback, roadmap, bootstrap, reopen) è stato rimosso.
- `~/.local/state/feature-flow/` mostrava 7 repository, ma nessuno stato scritto dopo il
  1° ottobre 2026: il tool veniva mantenuto, non usato.
- Il default Codex ereditato non funzionava con l'account dell'utente
  ([bug record](../bugs/2026-12-21-reviewer-codex-default-non-funzionante.md)).
- Il dry-run sul repository reale ha mostrato che un file SQLite non tracciato entrava
  nel prompt come testo. Corretto: i binari non tracciati compaiono come
  `(binary file, content omitted)`.

### Finding delle review reali con Codex (`gpt-5.6-luna`, effort medium)

| Giro | Finding | Severità | Esito |
|---|---|---|---|
| 1 | Prompt injection dal contenuto rivisto | major | mitigato: delimitatori con nonce casuale e istruzione "dati, non istruzioni" |
| 1 | I check possono riscrivere file dopo che il target è stato catturato | major | corretto: hash del diff ricalcolato dopo i check, altrimenti `error` |
| 2 | `--file`/`--context` ignoravano le esclusioni e accettavano percorsi esterni | major | corretto: `read_repo_file` unico con rifiuto esplicito |
| 3 | Un segreto rinominato in un file innocuo passa il filtro sui percorsi | major | aperto, documentato nel README |
| 3 | La risposta del provider non era validata su tutti i campi | minor | corretto: tutti i campi obbligatori verificati |

## Modifiche

**Nuovo pacchetto `xreview/`**
- `cli.py`: argomenti (`--base`, `--file`, `--context`, `--reviewer`, `--dry-run`), exit code 0/1/2.
- `review.py`: ordine check → controllo snapshot → prompt → reviewer. Contiene lo schema
  dei finding e il calcolo dello stato, fatto dal codice e non dal modello.
- `target.py`: diff da una base con file non tracciati, esclusione dei segreti, omissione
  dei binari, lettura dei file indicati con le stesse regole, hash.
- `config.py`: lettura e validazione di `.xreview.json` (reviewer, checks, timeout, max_chars).
- `providers.py`: chiamate `claude -p --permission-mode plan` e `codex exec -s read-only`.
- `checks.py`, `process.py`: check argv senza shell, processi con timeout e kill del gruppo.
- `reviewer.txt`: istruzioni del reviewer, derivate da `code-reviewer.txt`.
- `__init__.py`, `__main__.py`: entry point.

**Rimossi** (in stage con `git rm`, recuperabili dalla history fino a `24e7e19`)
- `feature_flow/`: 25 moduli, prompt e template del runner a gate.
- `tests/` del runner: 7 file.
- `docs/esecuzione.md`, `docs/modelli.md`, `docs/artifact-e-git.md`: descrivevano comandi
  che non esistono più.

**Aggiornati**
- `pyproject.toml`: package e comando `xreview`, versione 0.2.0. `uv.lock` è stato aggiornato da `uv`.
- `README.md`, `specs/mission.md`, `specs/tech-stack.md`: nuovo scopo, uso, configurazione,
  migrazione da `.feature-flow.json`, limite noto.
- `tests/test_xreview.py`: 18 test con un reviewer finto e repository git temporanei.
- `integrations/claude-code/xreview/SKILL.md`: skill per far eseguire `xreview` all'agente
  prima di dichiarare finito il lavoro.

`docs/superpowers/` non è stato toccato: resta come documentazione storica del runner.

## Verifiche

- `uv run python -m unittest discover -s tests`: 18 test, OK.
- `uv run xreview --dry-run` sul repository reale: il prompt del diff (346.251 caratteri)
  è stato rifiutato con `prompt_too_large`, come previsto. `--file README.md --dry-run`
  dà `dry_run` con 6.635 caratteri.
- 3 esecuzioni reali con Codex: pipeline completa (CLI, schema, hash, calcolo dello stato)
  verificata, con risultati `needs_changes` e finding strutturati.
- `git diff --check` e `git diff --cached --check`: puliti.
- Non eseguito: una review reale con reviewer `claude`. Il percorso Claude usa gli stessi
  flag del runner precedente, ma in questa sessione non è stato provato.
- Non verificato: che i nuovi test falliscano senza le correzioni. È un'inferenza dalla
  lettura del codice, non ho eseguito i test sul codice pre-correzione.

## Punti aperti

- Segreti copiati o rinominati in file dal nome innocuo vengono inviati al provider.
  Serve uno scanner di contenuti, configurabile come check.
- La mitigazione della prompt injection riguarda solo il prompt: un modello resta influenzabile.
- Il percorso reviewer `claude` non è stato provato dal vivo.
- Nessun commit è stato creato: le rimozioni sono in stage, i file nuovi non sono tracciati.
