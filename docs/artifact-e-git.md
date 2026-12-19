# Artifact e comportamento Git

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
