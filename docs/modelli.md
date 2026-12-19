# Scegliere i modelli

I modelli di default stanno nel `workflow.json` del pacchetto. Per cambiarli in un
progetto, senza reinstallare, aggiungere `models` a `.feature-flow.json`:

```json
{
  "models": {
    "code.author": "claude/claude-sonnet-5",
    "code.reviewer": "claude/claude-opus-5/high"
  }
}
```

La chiave è `<gate>.<ruolo>`, con gate `docs` (requirements e plan), `code`, `e2e`
e ruolo `author` o `reviewer`. Il valore è `provider/model[/effort]`; senza effort
vale quello del pacchetto. Per Codex la sandbox dipende dal ruolo: l'autore scrive,
il reviewer legge soltanto. Autore e reviewer devono usare modelli diversi.

Per il solo gate in corso si possono usare i flag, che vincono sul file:

```bash
feature-flow run --repo . --author claude/claude-sonnet-5
feature-flow run --repo . --dry-run --reviewer codex/gpt-5.6-sol/xhigh
```

Da tenere presente:

- un gate con un ruolo sovrascritto non usa i fallback: a un errore del provider si
  ferma in `needs_user`;
- un gate già iniziato conserva i suoi modelli anche se il file cambia; per
  sostituirli usare i flag di `run` o `retry`, oppure `retry --primary`;
- un gate già accettato che torna in esecuzione, perché il suo target è cambiato,
  riparte dalla configurazione attuale;
- il nome del modello non viene verificato: un refuso emerge alla prima chiamata;
- `.feature-flow.json` fa parte del diff applicativo: modificarlo durante il gate
  `code` cambia il target sottoposto a review.
