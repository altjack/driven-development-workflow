# Test di verifica del flusso xreview

## At a glance

```solocode-ui
{"v":1,"title":"Verifica flusso xreview","basis":"reported","status":{"label":"Verificato","tone":"good"},"fallback":"18/18 test unitari passati, 2/2 controlli dry-run riusciti","blocks":[{"type":"metrics","items":[{"label":"Test unitari","text":"18/18 passati"},{"label":"Dry-run manuali","text":"2/2 riusciti"},{"label":"Review reale con reviewer claude","text":"non eseguita"}]}]}
```

## Obiettivo

Lanciare test di verifica del flusso `xreview` (check deterministici, poi review di un provider esterno) dopo la riduzione di `feature-flow`.

## Risultati

- Suite `tests/test_xreview.py`: 18 test, tutti passati in 3,7 s, con provider simulato.
- `xreview --file README.md --dry-run`: `status: dry_run`, prompt di 6.635 caratteri.
- `xreview --file /etc/passwd --dry-run`: `status: error`, exit code 2 ("outside the repository").

## Modifiche

Nessun file del progetto modificato. Ho solo rimosso le cartelle `__pycache__` generate dai test.

## Verifiche

- Comando: `uv run python -m unittest discover -s tests -v`.
- Percorsi coperti: esiti `accepted`, `needs_changes`, `checks_failed` ed `error`; segreti e binari non inviati; delimitatore dati non chiudibile dal contenuto; hash non coerente, finding incompleto, errore del provider e prompt oltre il limite trattati come `error`.
- Limite: la route `claude/opus/high` è provata solo con il provider simulato. Nessuna chiamata reale a Codex o Claude in questo giro.

## Punti aperti

- Review reale con reviewer `claude` mai eseguita.
- Le esclusioni dei segreti si basano sul nome del file (limite già documentato nel README).
