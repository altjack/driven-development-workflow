# Primi tre tagli al flusso di feature-flow

## Obiettivo

Applicare i primi tre tagli proposti dall'analisi del flusso, senza perdere funzionalità:
voci `"stop"` nei fallback, funzioni di reopen con stato iniziale, chiamata al provider
duplicata tra autore e review.

## Risultati

- Senza le voci `"stop"`, `apply_fallback` sarebbe uscito senza scrivere il ledger quando
  nessuna transizione corrisponde. Ora quel caso viene registrato come `needs_user`.
- Il controllo del grafo faceva due cose: obbligava a coprire ogni route e rifiutava i
  trigger irraggiungibili. È stato tolto solo il primo; il secondo intercetta i refusi nei
  nomi dei modelli.
- Il risparmio è inferiore alla stima di circa 130 righe: nei tagli 2 e 3 il diff è
  109 righe aggiunte e 149 rimosse.

## Modifiche

Nel commit `c946b32` (insieme al lavoro non committato preesistente, su richiesta):

- `feature_flow/workflow.json`: rimosse le 6 voci `"stop"`.
- `feature_flow/config.py`: ogni transizione richiede `to`; nessun obbligo di copertura.
- `feature_flow/fallback.py`: un solo percorso `needs_user`.
- `feature_flow/run_context.py`: `fresh_state`, usato da `initial_state`.
- `tests/test_fallback_terminal.py` (nuovo), `tests/test_feature_flow.py`, `README.md`.

Non ancora committate:

- `feature_flow/reopen.py`: `restart_unit` comune a `reopen_code` e `reopen_requirements`
  (backup, rotte, stato nuovo).
- `feature_flow/run_context.py`: `call_role` e `stop_unless_fallback`.
- `feature_flow/run_author.py`, `feature_flow/run_review.py`: usano le due funzioni.

Effetto visibile: un `workflow.json` personalizzato con voci `"stop"` ora viene rifiutato.

## Verifiche

- `python3 -m unittest discover -s tests`: 74 test passati dopo l'ultima modifica
  (73 prima del lavoro).
- `validate-config` sulla configurazione inclusa: `valid`.
- `git diff --check`: nessuna segnalazione.
- Non eseguito: un run reale con i provider `claude` e `codex`.

## Punti aperti

- Commit artifact fallito: la domanda usa un id che non viene riletto
  (`feature_flow/run_decisions.py:63`). Proposto come task separato, non riprodotto.
- `tests/test_feature_flow.py` supera di molto il limite di 300 righe; non è stato diviso.
- Restano gli altri tagli proposti (ledger con un solo scrittore, fixture dei test e altri).
