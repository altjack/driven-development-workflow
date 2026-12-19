# Override dei modelli Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** cambiare i modelli da `.feature-flow.json` o con `--author`/`--reviewer`, senza reinstallare il pacchetto.

**Architecture:** un nuovo modulo `feature_flow/routing.py` calcola le route effettive (flag, poi progetto, poi pacchetto). `runner`, `repo_inspect`, `reopen` e `resolve` lo usano al posto di `workflow_config`. Lo stato ricorda con `custom_routing` che il gate non deve usare i fallback.

**Tech Stack:** Python 3.11+, solo stdlib, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-19-override-modelli-design.md`

## Global Constraints

- Valore di una route: `provider/model[/effort]`; chiave: `<docs|code|e2e>.<author|reviewer>`.
- Sandbox Codex per le route sovrascritte: `workspace-write` (author), `read-only` (reviewer).
- Senza override il comportamento resta identico; i 53 test esistenti restano verdi.
- File sorgente e di test sotto le 300 righe; nessuna nuova dipendenza.
- **Nessun commit** senza richiesta dell'utente: il working tree contiene già un refactor non committato. Ogni task termina con la suite verde.
- Non ripristinare file modificati. In `README.md` aggiungere testo, senza riscrivere le modifiche non committate.
- `_repo`, `_files`, `_failure`: richiamarli come `test_feature_flow.FeatureFlowTest._repo(...)` dopo `import test_feature_flow`. Non assegnare la classe a un nome di modulo, altrimenti i 53 test girano due volte.
- Nei test che eseguono il runner, isolare lo stato con `mock.patch.dict(os.environ, {"HOME": home})`.

## Review Focus

Casi che lo spec non elenca e che colpirebbero più facilmente chi usa il tool; ognuno ha un test nel task indicato.

1. Chiave scritta `"model"` invece di `"models"`: errore su ogni gate, anche `docs` (Task 1). Oggi il file è controllato solo in `code` e `validation`.
2. `run --author` mentre il gate è in `needs_user`: la route va salvata, non persa in silenzio (Task 3).
3. `run --reviewer` con una review ancora da registrare: il ledger deve riportare il modello che ha davvero rivisto (Task 3).
4. Flag con lo stesso modello dell'altro ruolo: errore, stato su disco invariato (Task 3).
5. File del progetto modificato o rimosso a gate iniziato: route e blocco dei fallback restano (Task 2).

---

### Task 1: Calcolo delle route effettive

**Files:**
- Create: `feature_flow/routing.py`, `tests/test_routing.py`
- Modify: `feature_flow/config.py:257-260`, `feature_flow/process.py:229-239`, `feature_flow/__init__.py:9`

**Interfaces:**
- Produces in `config.py`: `workflow_name(unit: str) -> str` (`validation.md` → `e2e`, altri `.md` → `docs`, `code` → `code`), usata da `workflow_config`.
- Produces in `routing.py`:
  - `load_consumer_config(root: Path) -> dict`: `{}` se il file manca.
  - `parse_route(value: str, role: str, default_effort: str, source: str) -> dict`
  - `effective_workflow(root: Path, unit: str, config: dict, flags: dict[str, str] | None = None) -> tuple[dict, bool]`: copia del workflow del gate con gli override; il bool è vero se almeno un ruolo del gate è sovrascritto.
  - `set_routes(state: dict, workflow: dict, roles) -> None`

- [ ] **Step 1: Scrivere i test** in `tests/test_routing.py`. `config = feature_flow.load_config()`; il file `.feature-flow.json` va scritto in una directory temporanea.

```python
def test_no_file_keeps_package_routes(self):
    workflow, custom = feature_flow.effective_workflow(root, "code", config)
    self.assertEqual((workflow, custom), (config["code"], False))

def test_project_override_replaces_one_role(self):
    # models: {"code.reviewer": "claude/claude-opus-5"}
    workflow, custom = feature_flow.effective_workflow(root, "code", config)
    self.assertEqual(workflow["reviewer"], {"provider": "claude", "model": "claude-opus-5",
                     "effort": config["code"]["reviewer"]["effort"]})  # niente sandbox
    self.assertEqual(workflow["author"], config["code"]["author"])
    self.assertTrue(custom)
    self.assertFalse(feature_flow.effective_workflow(root, "plan.md", config)[1])

def test_flag_beats_project_and_sandbox_follows_role(self):
    # models: {"code.reviewer": "claude/from-file"}
    workflow, _ = feature_flow.effective_workflow(root, "code", config, {"reviewer": "codex/x/low"})
    self.assertEqual(workflow["reviewer"],
                     {"provider": "codex", "model": "x", "effort": "low", "sandbox": "read-only"})

def test_invalid_file_is_rejected_on_every_gate(self):
    for content in ({"model": {}}, {"models": []}, {"models": {"code.tester": "codex/x"}},
                    {"models": {"deploy.author": "codex/x"}}, {"models": {"code.author": "codex"}},
                    {"models": {"code.author": "openai/x"}}, {"models": {"code.author": "codex/x/turbo"}},
                    {"models": {"code.author": "codex/a/b/low"}}):
        with self.subTest(content=content), self.assertRaises(ValueError):
            feature_flow.effective_workflow(root, "requirements.md", config)

def test_checks_and_models_are_both_optional(self):
    # {"models": {}} poi {"checks": {}}
    self.assertEqual(feature_flow.consumer_checks(root, "code"), [])
    self.assertFalse(feature_flow.effective_workflow(root, "code", config)[1])
```

- [ ] **Step 2: Verificare che falliscano.** `uv run python -m unittest discover -s tests -p 'test_routing*.py' -v` → FAIL, `effective_workflow` non esiste.
- [ ] **Step 3: Implementare `routing.py`.**
  - `load_consumer_config`: oggetto JSON con sole chiavi `checks` e `models`, altrimenti `invalid .feature-flow.json: expected only checks and models`.
  - `effective_workflow` valida **tutte** le voci di `models`, non solo quelle del gate corrente. Non controlla la coppia: resta a `validate_runtime_pair`.
  - `parse_route` divide su `/` (2 o 3 parti) e riusa `validate_route`.
  - `set_routes`: copia route e `<role>_model` nello stato; azzera `<role>_session` solo se cambia `route_identity` (è la logica di `resolve.py:148-153`).
  - `__init__.py`: `from .routing import *` dopo `config`.
- [ ] **Step 4: `consumer_checks` usa `load_consumer_config`** e legge `config.get("checks", {})`. Le validazioni successive restano.
- [ ] **Step 5: Suite completa.** `uv run python -m unittest discover -s tests -v` → tutti verdi.

### Task 2: Il runner usa l'override del progetto

**Files:**
- Create: `tests/test_routing_flow.py`
- Modify: `feature_flow/runner.py:61-74`, `feature_flow/repo_inspect.py:99-100`, `feature_flow/reopen.py:40,122`, `feature_flow/fallback.py:136`, `feature_flow/resolve.py:146-153`, `feature_flow/constants.py` (`PORTABLE_STATE_FIELDS`)

**Interfaces:**
- Consumes: `effective_workflow` e `set_routes`, Task 1.
- Produces: `state["custom_routing"] = True` solo per i gate sovrascritti; la chiave è assente negli altri.

- [ ] **Step 1: Scrivere i test.** Il provider finto registra `(role, model)`; per simulare un errore restituisce `_failure("codex", model)`, altrimenti `feature_flow.run_fake(...)`.

```python
def test_override_drives_the_run_and_disables_fallbacks(self):
    # models: {"docs.author": "codex/my-author"}; l'autore fallisce
    self.assertEqual(calls, [("author", "my-author")])
    self.assertEqual(result["status"], "needs_user")
    self.assertTrue(state["custom_routing"])
    self.assertTrue(portable_state["custom_routing"])
    self.assertEqual(feature_flow.inspect_repo(repo)["routing"]["author"]["model"], "my-author")

def test_started_gate_keeps_routes_until_retry_primary(self):
    # dopo l'errore: il file passa a codex/other-author
    self.assertEqual(state_after_run["author_model"], "my-author")
    feature_flow.retry_provider(repo, primary=True)
    self.assertEqual(state_after_retry["author_model"], "other-author")
    # poi si elimina il file e l'autore fallisce ancora
    self.assertEqual(calls[-1], ("author", "other-author"))
    self.assertEqual(result["status"], "needs_user")

def test_reopen_requirements_uses_the_project_override(self):
    # requirements accettati con run_fake, poi reopen_requirements(repo, "cambio")
    self.assertEqual(state["author_model"], "my-author")
    self.assertTrue(state["custom_routing"])
```

- [ ] **Step 2: Verificare che falliscano** (stesso comando del Task 1): oggi il runner chiama il modello del pacchetto.
- [ ] **Step 3: Collegare i consumatori.**
  - `runner`, `repo_inspect`, `reopen`: `effective_workflow` al posto di `workflow_config`; in `runner` e `reopen` impostare `custom_routing` sugli stati nuovi.
  - `resolve`, ramo `--primary`: `effective_workflow` e `set_routes` sui due ruoli, poi impostare o rimuovere `custom_routing`. Calcolare il workflow **prima** di scrivere il backup.
  - `apply_fallback`: la condizione a riga 136 diventa `state.get("custom_routing") or category not in {...}`, così l'arresto finisce anche nel ledger.
  - Aggiungere `"custom_routing"` a `PORTABLE_STATE_FIELDS`: `read_state` rifiuta chiavi sconosciute.
- [ ] **Step 4: Suite completa** → tutti verdi.

### Task 3: Flag su `run` e `--dry-run`

**Files:**
- Modify: `feature_flow/cli.py:17-37,94-102`, `feature_flow/runner.py`, `feature_flow/repo_inspect.py`
- Test: `tests/test_routing_flow.py`

**Interfaces:**
- Produces: `flags: dict[str, str] | None` (chiavi `author`, `reviewer`) come ultimo parametro di `run_artifact`, `run_docs` e `inspect_repo`; opzioni CLI `--author`, `--reviewer`.

- [ ] **Step 1: Scrivere i test.**

```python
def test_dry_run_shows_flag_over_project_and_writes_nothing(self):
    # models: {"docs.author": "codex/from-file"}; main([..., "--dry-run", "--author", "codex/from-flag"])
    self.assertEqual(output["routing"]["author"]["model"], "from-flag")
    self.assertFalse(Path(output["state_dir"]).exists())

def test_flag_is_saved_while_needs_user_and_resets_only_that_session(self):
    # primo run: il reviewer fallisce, author_session è valorizzata
    feature_flow.run_artifact(repo, "requirements.md", provider, flags={"reviewer": "claude/new-reviewer"})
    self.assertEqual(state["reviewer_model"], "new-reviewer")
    self.assertIsNotNone(state["author_session"])
    feature_flow.run_artifact(repo, "requirements.md", provider, flags={"author": "codex/new-author"})
    self.assertIsNone(state["author_session"])
    self.assertTrue(state["custom_routing"])

def test_conflicting_flag_leaves_state_untouched(self):
    # flags={"author": "codex/" + modello del reviewer salvato}
    with self.assertRaisesRegex(ValueError, "different models"):
        ...
    self.assertEqual(state_file.read_bytes(), before)
    self.assertEqual(len(calls), calls_before)

def test_flag_does_not_relabel_a_pending_review(self):
    # interrompere come in test_pending_review_recovers_without_repeating_reviewer
    # (tests/test_feature_flow.py:1413), poi run con flags={"reviewer": "claude/new-reviewer"}
    self.assertNotIn("new-reviewer", ledger)
```

- [ ] **Step 2: Verificare che falliscano**: `unrecognized arguments` / `unexpected keyword argument 'flags'`.
- [ ] **Step 3: Implementare.**
  - `runner`: applicare i flag **dopo** il blocco `pending_review` (riga 101) e prima di `apply_commit_policy`: `set_routes`, `custom_routing`, `validate_runtime_pair`, `run.save()`, in quest'ordine.
  - `repo_inspect`: nel ramo operativo il ruolo con flag prende la route effettiva, l'altro quella salvata.
  - `cli`: costruire `flags` dalle opzioni e passarlo sia a `run_docs` sia a `inspect_repo` (dry-run).
- [ ] **Step 4: Suite completa** → tutti verdi.

### Task 4: Flag su `retry` e README

**Files:**
- Modify: `feature_flow/resolve.py:114-164`, `feature_flow/cli.py:42-45,79-80`, `README.md`
- Test: `tests/test_routing_flow.py`

**Interfaces:**
- Produces: `retry_provider(repo, primary=False, reason="manual retry", flags=None)`; nel record `routing` vale `override`, `primary` o `current`.

- [ ] **Step 1: Scrivere i test.** Il gate `code` si raggiunge con un commit base e due `run_docs(repo, feature_flow.run_fake)`, come in `tests/test_feature_flow.py:566-569`; poi l'autore `code` fallisce.

```python
def test_retry_author_flag_changes_route_without_touching_the_tree(self):
    before = application_files(repo)  # _files senza specs/
    self.assertEqual(feature_flow.main(["retry", "--repo", str(repo), "--author", "codex/new-author"]), 0)
    self.assertEqual(state["author_model"], "new-author")
    self.assertEqual(application_files(repo), before)
    self.assertIn("routing: override", ledger)

def test_invalid_retry_flag_changes_nothing(self):
    with self.assertRaises(ValueError):
        feature_flow.retry_provider(repo, flags={"author": "codex"})
    self.assertEqual(state_file.read_bytes(), before)
    self.assertFalse((state_file.parent / "backups").exists())

def test_retry_primary_without_override_restores_package_routes(self):
    # dopo un retry con flag
    feature_flow.retry_provider(repo, primary=True)  # dopo un nuovo errore del provider
    self.assertEqual(state["author_model"], config["code"]["author"]["model"])
    self.assertNotIn("custom_routing", state)
```

- [ ] **Step 2: Verificare che falliscano.**
- [ ] **Step 3: Implementare.** Passare `flags` a `effective_workflow`, sempre prima del backup. Con `--primary` resta il ramo del Task 2 (i flag sono già nel workflow e prevalgono). Con soli flag: `set_routes` sui ruoli indicati e `custom_routing = True`. Aggiungere le due opzioni al parser `retry`.
- [ ] **Step 4: README.** Sezione "Scegliere i modelli" dopo "Preparazione di un progetto": chiavi, formato, precedenza, niente fallback con override, gate già iniziati, `retry --author`. In "Recovery dei provider" precisare che `--primary` torna a progetto più pacchetto.
- [ ] **Step 5: Verifiche finali.**
  - `uv run python -m unittest discover -s tests -v` → tutti verdi.
  - `uv run feature-flow validate-config` → `"status":"valid"`.
  - `wc -l feature_flow/*.py tests/test_routing*.py` → ogni file sotto 300.
  - `git diff --check` → nessun output.
