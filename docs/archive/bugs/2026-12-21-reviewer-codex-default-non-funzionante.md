# Il reviewer Codex di default falliva a ogni chiamata

**Symptom**
La prima review reale con `xreview` (reviewer di default ereditato da `feature-flow`,
`codex/gpt-5.6-sol`) è terminata con `status: error`, `error: provider_exit_1`.

**Investigation**
Ho letto i log scritti dal tool sotto
`~/.local/state/xreview/d133ba1581ad/20261221T183020-bf01ca/`:
- `codex.stdout:4`: `The 'gpt-5.6-sol' model is not supported when using Codex with a ChatGPT account.`
- `codex.stderr:2-5`: `codex exec` gira in modo non interattivo e rifiuta subito le richieste di approvazione;
  il messaggio suggerisce `approval_policy="never"`.
- `~/.codex/config.toml` dell'utente usa `model = "gpt-5.6-luna"`.

**Root cause**
Due cause per lo stesso sintomo:
1. il modello di default (`feature_flow/workflow.json:6` nel runner precedente) non è disponibile
   per l'account ChatGPT con cui è autenticata la CLI `codex` 0.179.0;
2. la chiamata non impostava una policy di approvazione, quindi una richiesta di approvazione
   avrebbe fatto fallire il turno non interattivo.

Inferenza, non verificata: anche il vecchio runner avrebbe fallito con lo stesso default.

**Decisions**
- Ho impostato come default `codex/gpt-5.6-luna/high`, il modello configurato dall'utente.
  Ho scartato l'idea di eliminare `-m` e lasciar scegliere la config utente: la chiamata
  usa `--ignore-user-config` per restare riproducibile.
- `approval_policy="never"` è sicuro perché il reviewer gira con `-s read-only`.
- I nomi dei modelli non vengono validati a priori: un errore emerge come `error`, con i log.

**Fix**
- `xreview/config.py`: `DEFAULT_REVIEWER = "codex/gpt-5.6-luna/high"`.
- `xreview/providers.py`: aggiunto `-c approval_policy="never"` alla chiamata `codex exec`.

**Files touched**
- `xreview/config.py`: default del reviewer.
- `xreview/providers.py`: policy di approvazione Codex.
- `README.md`: default documentato e spiegazione dell'errore per un modello non disponibile.

**Evidence**
Dopo la correzione, tre esecuzioni reali `uv run xreview --reviewer codex/gpt-5.6-luna/medium --file …`
hanno restituito `status: needs_changes` con finding strutturati e hash coincidente
(run `20261221T183056-224f62`, `20261221T183341-594a26`, `20261221T183520-3168ad`).

**Regression coverage**
Nessun test automatico: il guasto dipende dall'account e dalla versione della CLI esterna.
`tests/test_xreview.py::test_provider_failure_is_an_error` copre invece il comportamento del tool:
un fallimento del provider produce `error` con exit 2, mai un'approvazione.
