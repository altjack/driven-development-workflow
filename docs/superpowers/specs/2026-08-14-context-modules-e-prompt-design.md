# Moduli di contesto e riscrittura dei prompt

Data: 2026-08-14
Stato: approvato in brainstorming, da pianificare

## Problema

Tre difetti osservati nelle run reali e nella lettura del codice:

1. **Nessuna memoria tra feature.** Il `review-ledger.md` muore nella cartella
   della feature. Un finding bloccante risolto nella feature 3 non impedisce lo
   stesso errore nella feature 12.
2. **Ping-pong di review.** Troppi round autore↔reviewer prima
   dell'accettazione. Ogni round costa una riscrittura completa dell'artifact.
3. **L'autore devia dal piano.** Tocca file che il piano non dichiara e applica
   soluzioni oltre il necessario. Il prompt lo vieta già; manca l'enforcement.

In più, i modelli non sanno nulla dell'area tecnica su cui stanno lavorando: le
convenzioni frontend, backend e database non arrivano mai nel contesto.

## Obiettivo

Portare nel contesto degli agenti due informazioni che oggi mancano — le regole
dell'area tecnica toccata e i finding bloccanti delle feature precedenti — e
riscrivere i prompt eliminando duplicazione e regole di solo tono.

## Non obiettivi

- Nessun catalogo esteso di regole. Si parte con tre aree e si cresce solo su
  necessità dimostrata.
- Nessun modello usato per selezionare aree o instradare: la selezione è
  deterministica e vive nel codice. Il modello interviene solo dove serve
  giudizio, cioè nel riscrivere un finding in lezione trasferibile.
- Nessuna modifica alla macchina a stati dei gate. Gli schemi di risposta
  esistenti restano intatti: si aggiunge soltanto un ramo per il nuovo ruolo
  `memory`.

## Architettura

### Composizione del contesto

`context_pack` (`feature_flow/__init__.py:913`) oggi produce il payload
`INSTRUCTIONS / CONTROL / CONTRACT / TARGET / EVIDENCE / OPEN FINDINGS /
OUTPUT SCHEMA`.

Due aggiunte:

- **`RULES`**: nuova chiave del payload, contiene i blocchi delle aree
  selezionate per il gate corrente. Assente quando nessuna area è dedotta.
- **`specs/learnings/<area>.md`**: entra in `EVIDENCE` accanto a `mission.md` e
  `tech-stack.md`, quindi eredita senza modifiche il budget per file
  (`context_file_max_chars`), il budget totale (`context_max_chars`) e
  l'allowlist esistente. Entrano solo i file delle aree dedotte per il gate,
  più `general.md` quando esiste.

### Deduzione dell'area

Un solo meccanismo: `path → glob → area`.

- Mappa di default nel package: `feature_flow/rules/areas.json`, formato
  `{"fe": ["**/*.tsx", "**/*.jsx", "**/*.css"], "be": [...], "db": [...]}`.
- Override nel repo consumer: chiave `areas` in `.feature-flow.json`, stesso
  formato. L'override **sostituisce** la mappa di default, non la fonde: una
  sola regola di precedenza.
- Un path può appartenere a più aree; le aree risultanti sono l'unione, in
  ordine alfabetico stabile.
- Un'area senza il file `feature_flow/rules/<area>.md` corrispondente è un
  errore di configurazione. Per la mappa di default lo verifica
  `validate-config`; per l'override del consumer lo verifica il caricamento di
  `.feature-flow.json`, che fallisce come già fa oggi sulle chiavi non valide.

Sorgente dei path per gate:

| Gate | Sorgente path | Aree |
|---|---|---|
| requirements (author, reviewer) | nessuna | nessuna |
| plan author | nessuna | nessuna |
| plan reviewer | campi `File:` del plan in TARGET | sì |
| code (author, reviewer) | `File:` del plan accettato ∪ path del diff | sì |
| e2e (author, reviewer) | path del diff accettato | sì |

I gate requirements e plan-author restano senza regole d'area: prima che
qualcosa sia scritto non esiste alcun path da cui dedurre, e requirements è il
gate di prodotto, dove le convenzioni tecniche pesano meno. Questa è una
conseguenza accettata della scelta di dedurre invece di dichiarare.

I `File:` sono un campo strutturato del template `templates/plan.md`, non testo
libero: l'estrazione è una regex su righe `^- File:` seguita da split dei path
citati tra backtick. Il parser è uno solo ed è usato in due punti: deduzione
dell'area e guardia di deviazione (sotto).

### Catalogo delle regole

`feature_flow/rules/<area>.md`, aree iniziali: `fe`, `be`, `db`.

Vincoli, da rispettare a ogni aggiunta:

- massimo circa 20 righe per file;
- solo regole che cambiano il comportamento del modello, mai spiegazioni o
  tutorial;
- una nuova area si aggiunge quando una feature reale ne ha avuto bisogno, non
  in previsione.

### Memoria tra feature

File nel repo consumer: `specs/learnings/<area>.md` per le lezioni con area
nota, `specs/learnings/general.md` per quelle nate su gate senza area
(requirements e plan-author). Un file di area entra in `EVIDENCE` solo quando
quell'area è dedotta per il gate corrente: una lezione frontend non raggiunge
mai una feature che tocca solo il database.

**Il problema che questo disegno risolve.** Un finding è contestuale per
costruzione: il reviewer lo scrive per quel diff, citando file, simboli e
requisiti di quella feature. Copiarlo così com'è produce voci che invecchiano
male, che si ripetono in varianti testuali diverse e che a un certo punto
descrivono codice non più esistente. Una voce obsoleta non è rumore: è contesto
falso che il modello tratta come vero. Riscrivere un finding in lezione
trasferibile è un giudizio, e per quello il modello è lo strumento giusto.

- **Cosa viene raccolto**: i finding `blocker` e `critical` a cui l'autore ha
  risposto, cioè quelli che hanno davvero bloccato un gate. `major` e `minor`
  non entrano: alzare la soglia riduce il volume alla fonte.
- **Quando**: i finding risolti si accumulano nello stato quando l'autore
  risponde (aggancio esistente: `append_author_response`, `__init__.py:1768`).
  All'accettazione del gate, se ce n'è almeno uno, parte la distillazione.
  Nessun parsing del ledger.
- **Distillazione**: una chiamata al provider riscrive i finding in lezioni
  trasferibili, scarta ciò che vale solo per quella feature e omette ciò che le
  voci già presenti nel file di destinazione coprono — è così che si deduplica
  per significato e non per testo.
  - *Route*: quella del reviewer del gate appena chiuso, riusando la sessione
    attiva quando c'è: ha appena letto i finding, quindi il prompt resta corto.
    Senza sessione disponibile, chiamata nuova sulla stessa route. Nessuna
    route nuova in `workflow.json`, nessun fallback in più.
  - *Payload*: `INSTRUCTIONS` da `prompts/learnings.txt`, `CONTROL.role` a
    `memory`, i finding risolti e le voci già presenti nel file di
    destinazione. Non passa da `context_pack`: è una funzione dedicata che
    costruisce un payload piccolo e riusa `call_provider`.
  - *Schema risposta*: nuovo ramo in `response_schema` (`__init__.py:1151`) per
    `role == "memory"`, `{"lessons": ["..."]}`, lista vuota ammessa e
    significativa ("niente di trasferibile"). `prompt_role` legge già
    `CONTROL.role` dal payload, quindi il ruolo nuovo non richiede altro.
  - *Divisione dei compiti*: il modello scrive solo il testo della lezione. Il
    file di destinazione lo sceglie il codice, dall'area già dedotta per il
    gate. Giudizio al modello, instradamento al codice.
- **Best-effort, mai bloccante**: qualsiasi errore di provider, timeout o
  output non valido non ferma il gate, che chiude comunque. Si registra
  l'evento e non si scrive alcuna voce. La memoria è un miglioramento, non un
  gate.
- **Formato**: una riga per voce, `- [<gate>] <lezione>`.
- **Dedup**: resta l'hash del testo normalizzato come rete di sicurezza sulle
  voci identiche, a costo zero. La deduplica per significato la fa la
  distillazione.
- **Cap**: 15 voci per file, FIFO. Con soglia alta, distillazione e
  partizionamento per area il volume è basso; se il cap risultasse stretto, la
  mossa successiva è far fondere le voci alla distillazione, non alzare il
  numero.
- **Autorità inferiore**: le voci entrano nel contesto etichettate come lezioni
  da feature precedenti, possibilmente obsolete, con codice e requirements come
  fonte di verità. Una riga nei blocchi condivisi dei prompt, che limita il
  danno di una voce invecchiata.
- **Versionamento**: `specs/learnings/` viene incluso nel commit degli artifact
  (`commit_artifacts`, `__init__.py:464`) quando è stato modificato. Senza
  questa aggiunta la memoria andrebbe persa al checkout successivo.

### Riscrittura dei prompt

Struttura a blocchi condivisi:

```
feature_flow/prompts/
├── _author.txt            contratto comune degli author
├── _reviewer.txt          contratto comune dei reviewer
├── requirements-author.txt    solo la parte specifica
├── requirements-reviewer.txt
├── plan-author.txt
├── plan-reviewer.txt
├── code-author.txt
├── code-reviewer.txt
├── validation-author.txt
├── validation-reviewer.txt
└── learnings.txt             istruzioni della distillazione (ruolo memory)
```

`INSTRUCTIONS` diventa la concatenazione del blocco condiviso del ruolo e del
file specifico. Lato codice cambia solo la riga che carica il prompt
(`__init__.py:982`).

Contenuto di `_reviewer.txt`: le cinque righe oggi duplicate in quattro file
(uso di `TARGET.hash`, campi obbligatori del finding, soglia di
`needs_changes`, uso di `needs_user`, divieto di transcript).
Contenuto di `_author.txt`: risposta agli OPEN FINDING nei round successivi e
divieto di transcript.

Due regole nuove in `_reviewer.txt`, entrambe verificabili dal modello su se
stesso, in sostituzione delle attuali indicazioni di tono:

1. **Nessun bloccante senza citazione.** Perché un finding sia bloccante, il
   campo `evidence` deve citare il requisito (`R3`) o il task del piano
   violato. Se la citazione non è possibile, la severity è `minor`. Riusa un
   campo già obbligatorio nello schema: nessuna modifica a `response_schema`
   (`__init__.py:1151`).
2. **Dal round 2, niente argomenti nuovi.** I finding bloccanti dei round
   successivi al primo possono riguardare solo finding aperti non risolti o
   regressioni introdotte dalla riscrittura.

Igiene, nello stesso intervento:

- accenti corretti in `requirements-author.txt`, `requirements-reviewer.txt` e
  `plan-author.txt`;
- la riga "feature-flow è l'unico orchestratore: non usare la skill `feature`",
  oggi presente solo nei due prompt requirements, si sposta nei due blocchi
  condivisi e vale per tutti i ruoli;
- "review Ponytail" aggiunta a `code-reviewer.txt`, dove finora mancava mentre
  era presente in plan e requirements.

I prompt restano in italiano, come il resto del progetto.

### Guardia di deviazione dal piano

Il prompt del code author vieta già di uscire dal piano; il problema è che
nessuno verifica. Il piano dichiara i `File:`, il diff dice quali file sono
stati toccati davvero: il confronto è deterministico e non richiede un modello.

Al termine del turno dell'author del gate `code`, i file del diff che non
compaiono tra i `File:` del piano accettato generano un finding sintetico
indirizzato all'author, con lo stesso meccanismo già usato per i check consumer
falliti (`__init__.py:2814-2828`). Superato il limite di round, si ricade su
`needs_user` come oggi.

## Impatti

| Area | Modifica |
|---|---|
| `context_pack` | chiave `RULES`, file `specs/learnings/` delle aree dedotte in `EVIDENCE` |
| `.feature-flow.json` | accetta la chiave `areas` oltre a `checks`, restando retrocompatibile con i file che contengono solo `checks` (`__init__.py:328`) |
| `response_schema` | ramo nuovo per `role == "memory"`, schemi esistenti intatti |
| distillazione | funzione dedicata che costruisce il payload e riusa `call_provider`, con fallimento silenzioso |
| `commit_artifacts` | include `specs/learnings/` se modificato |
| `validate-config` | verifica che ogni area della mappa di default abbia il file di regole |
| gate `code` | guardia di deviazione dal piano |
| prompts | due blocchi condivisi, otto file ridotti alla parte specifica |

## Testing

- **Deduzione area**: path noti → aree attese, incluse unione di aree e path che
  non mappano su nessuna area.
- **Parser `File:`**: estrazione dai piani validi; piano senza `File:` produce
  lista vuota, non un errore.
- **`context_pack`**: i test esistenti su allowlist e budget
  (`tests/test_feature_flow.py:691-715`) vanno estesi ai due nuovi ingressi, che
  devono rispettare gli stessi limiti e non aggirare l'allowlist.
- **Memoria, raccolta**: un finding `blocker` o `critical` risolto arriva alla
  distillazione; un `major` o `minor` no; senza finding raccolti non parte
  alcuna chiamata.
- **Memoria, scrittura**: la lezione restituita finisce nel file dell'area
  dedotta e in `general.md` quando il gate non ha area; la stessa voce due
  volte non duplica; oltre 15 voci le più vecchie escono; `lessons` vuoto non
  scrive nulla.
- **Memoria, degrado del provider**: se la chiamata di distillazione fallisce o
  restituisce output non valido, il gate risulta comunque accettato e nessun
  file viene scritto. È il test che protegge l'invariante "la memoria non
  blocca mai il workflow".
- **Memoria, iniezione selettiva**: in un gate di area `db` il file
  `learnings/fe.md` non compare in `EVIDENCE`.
- **Retrocompatibilità consumer**: un `.feature-flow.json` con solo `checks`
  continua a funzionare; uno con `areas` sostituisce la mappa di default.
- **Guardia di deviazione**: un diff che tocca un file fuori dal piano produce
  il finding sintetico; un diff conforme non produce nulla.

Ogni test deve poter fallire se la regola di business cambia: verificare che il
finding sintetico esista non basta, va verificato che indichi il file fuori
piano.

## Rischi

- **Il catalogo cresce senza controllo.** È il fallimento di ECC, 284 skill da
  mantenere. Mitigazione: i vincoli sul catalogo sono parte della spec, non una
  buona intenzione.
- **Le lezioni degradano.** Quattro modi, in ordine di gravità: voci obsolete
  che descrivono codice non più esistente (contesto falso, l'unico che fa
  danno); specificità morta; varianti testuali della stessa lezione;
  diluizione del segnale. Mitigazioni, nell'ordine: distillazione con
  esclusione di ciò che è già coperto, partizionamento per area, soglia
  `blocker`/`critical`, cap FIFO ed etichetta di autorità inferiore. Restano
  scoperte le voci che invecchiano dopo essere state scritte: il cap per area
  le fa uscire col tempo, ma non c'è un meccanismo che le invalidi. Se
  diventasse un problema reale, il rimedio è far rileggere le voci esistenti
  alla distillazione con facoltà di sostituirle.
- **La distillazione aggiunge una chiamata provider fuori dal ciclo
  autore/reviewer.** Mitigazione: parte solo se ci sono finding raccolti,
  riusa la sessione del reviewer quando c'è, e fallisce in silenzio.
- **Le regole d'area gonfiano il contesto.** Mitigazione: i budget esistenti
  sono già applicati e falliscono forte al superamento.

## Decisioni

- **D1 — Catalogo nel package invece che nel repo consumer.** Scelto per avere
  regole pronte all'uso su ogni progetto. Alternativa scartata: regole nel
  consumer, zero manutenzione ma ogni progetto se le riscrive.
- **D2 — Area dedotta dai path invece che dichiarata.** Scelto per non
  aggiungere input manuali. Costo accettato: nessuna regola d'area sui gate
  requirements e plan-author.
- **D3 — Deviazione dal piano trattata nel codice, non nel prompt.** Il prompt
  attuale già la vieta senza effetto; il confronto piano↔diff è deterministico.
- **D4 — Ancoraggio dei bloccanti su `evidence` invece che su un campo nuovo.**
  Evita di toccare la validazione delle risposte di author e reviewer.
- **D5 — Lezioni distillate da un modello invece che copiate dal finding.** Un
  finding è scritto per un diff specifico; una lezione deve valere altrove.
  Riscriverlo è giudizio, non trasformazione deterministica, quindi il modello
  è lo strumento corretto. Alternative scartate: append deterministico, che
  lascia voci contestuali e dedup solo testuale; approvazione manuale delle
  candidate, qualità massima ma attrito ricorrente nel workflow.
- **D6 — Lezioni partizionate per area invece che in un file unico.** Riusa la
  deduzione d'area già presente e impedisce che le lezioni di un'area diluiscano
  il contesto di un'altra.
- **D7 — Memoria best-effort.** Un fallimento della distillazione non deve
  poter bloccare un gate accettato: la memoria vale meno del workflow.

## Open question

- nessuna
