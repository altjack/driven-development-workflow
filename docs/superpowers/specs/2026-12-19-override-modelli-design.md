# Override dei modelli nel progetto e al lancio

Data: 2026-12-19
Stato: in attesa di approvazione

## Problema

Il runner legge solo il `workflow.json` del pacchetto (`constants.py`,
`load_config`). Per cambiare un modello bisogna modificare il pacchetto e
reinstallarlo, ripetendo il nome in route e fallback.

## Obiettivo

Cambiare il modello di un ruolo con una riga nel progetto consumer, o con un
flag per il gate in corso, senza reinstallare.

Fuori scopo: preset con nome, comando interattivo, override di sandbox, limiti o
fallback, elenco dei modelli validi.

Da evitare: lavorare con un modello diverso da quello chiesto senza saperlo.

## Uso

Nel `.feature-flow.json` del progetto:

```json
{
  "models": {
    "code.author": "codex/gpt-5.6-sol/xhigh",
    "docs.reviewer": "claude/claude-opus-5"
  },
  "checks": { "code": [] }
}
```

Al lancio, per il gate corrente:

```bash
feature-flow run --repo . --author codex/gpt-5.6-sol --reviewer claude/claude-opus-5
feature-flow retry --repo . --author codex/gpt-5.6-sol
```

## Regole

1. Chiave: `<gate>.<ruolo>`, con gate `docs`, `code`, `e2e` e ruolo `author`,
   `reviewer`. Valore: `provider/model[/effort]`.
2. Precedenza, per singolo ruolo: flag, poi progetto, poi pacchetto. L'override
   sostituisce la route, come l'override `areas` dello spec del 2026-08-14.
3. Effort omesso: vale quello del pacchetto per lo stesso gate e ruolo.
4. Sandbox Codex derivata dal ruolo: `workspace-write` per l'autore,
   `read-only` per il reviewer. Coincide con tutte le route Codex di oggi.
5. Autore e reviewer devono restare modelli diversi, altrimenti errore prima di
   chiamare i provider.
6. Un gate con almeno un ruolo sovrascritto non usa i fallback del pacchetto:
   a un errore del provider si ferma in `needs_user`. La regola vale per tutto
   il gate perché un fallback riscrive autore e reviewer insieme
   (`apply_fallback`) e cancellerebbe l'override.
7. `checks` e `models` sono entrambe facoltative; ogni altra chiave resta un
   errore.

## Gate già iniziati

- Le route salvate nello stato restano valide: modificare il file non cambia un
  gate in corso. Un gate già accettato che riparte perché il target è cambiato
  usa invece la configurazione attuale (aggiunto dopo la review).
- `run --author/--reviewer` e `retry --author/--reviewer` le sostituiscono,
  azzerano la sessione del ruolo cambiato e le salvano per il resto del gate.
- `retry --primary` torna alla configurazione del progetto più il pacchetto.
- `reopen` usa la configurazione del progetto.
- `status` e `run --dry-run` mostrano le route effettive.

I flag su `retry` servono perché `.feature-flow.json` fa parte del diff
applicativo (`safe_code_path`): correggerlo durante il gate `code` cambia
l'hash, e `retry` rifiuta un target cambiato. Resta nel diff apposta, così il
reviewer vede se qualcuno modifica modelli o check.

## Approcci considerati

| Approccio | Compromesso | Esito |
|---|---|---|
| Override breve e flag | Poco codice; i nomi vanno scritti a mano | Scelto |
| Preset con nome | Più facile; profili da mantenere | Rimandato |
| Comando interattivo | Più guidato; più codice, richiede comunque un file | Rimandato |

## Vincoli

- Un solo punto calcola le route effettive (nuovo `feature_flow/routing.py`),
  usato da `runner`, `repo_inspect`, `reopen` e `resolve`.
- Il marcatore "gate con override" va salvato nello stato e in
  `PORTABLE_STATE_FIELDS`, così vale anche dopo una ripresa senza flag.
- File sotto le 300 righe; nessuna nuova dipendenza.
- Senza override il comportamento resta identico.

## Verifiche attese

- Precedenza flag, progetto, pacchetto, ruolo per ruolo.
- Valori non validi e autore uguale al reviewer: errore senza chiamate.
- Gate con override e provider in errore: `needs_user`, route invariate.
- `retry --author` durante `code` senza toccare il working tree.
- `retry --primary` e `reopen` rispettano il file del progetto.
- File con soli `models`, con soli `checks`, con chiave sconosciuta.
- I 53 test esistenti restano verdi.

Aggiornare anche il README.

## Limite noto

Il nome del modello non è verificato: un refuso emerge alla prima chiamata. Per
la regola 6 ferma il gate invece di passare a un altro modello.
