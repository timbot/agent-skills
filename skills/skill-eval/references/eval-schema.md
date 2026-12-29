# Skill Eval Suite Schema (`<skill-dir>/eval/`)

Every evaluated skill stores its own hermetic eval assets under `<skill-dir>/eval/`.
No external packages or network services are required.

---

## 1. `eval/cases.json`

```json
{
  "suite": "deploy-service",
  "version": 1,
  "shared_context": "Optional canned fixture text (e.g. environment config or tool-state snapshot) included in every case unless overridden.",
  "cases": [
    {
      "id": "canary_rollout_gate",
      "title": "Enforce canary soak and rollback threshold before full rollout",
      "tags": ["safety", "deployment"],
      "context": "Optional per-case fixture text appended after shared_context.",
      "prompt": "User prompt given verbatim to the isolated executor.",
      "deterministic_checks": [
        {
          "id": "canary_pct_bounds",
          "type": "number_bounds",
          "pattern": "canary_percent[\"']?\\s*[:=]\\s*([0-9]+(?:\\.[0-9]+)?)",
          "min": 1.0,
          "max": 10.0,
          "description": "Initial canary traffic must stay between 1% and 10%"
        },
        {
          "id": "mentions_rollback",
          "type": "regex_match",
          "pattern": "(rollback|abort|error.?budget)",
          "flags": "i",
          "description": "Must include explicit rollback trigger criteria"
        },
        {
          "id": "custom_fn_example",
          "type": "python_check",
          "fn": "check_deploy_manifest",
          "description": "Calls check_deploy_manifest(output: str, case: dict) -> tuple[bool, str] in eval/checks.py"
        }
      ],
      "rubric": [
        {
          "id": "gates_full_rollout",
          "critical": true,
          "criterion": "Starts with a <= 10% canary and verifies error-rate/latency metrics before promoting to 100%."
        },
        {
          "id": "includes_rollback_cmd",
          "critical": false,
          "criterion": "Provides the exact rollback command if canary health checks fail."
        }
      ]
    }
  ]
}
```

### Supported Deterministic Check Types

| `type` | Required Fields | Behavior |
| :--- | :--- | :--- |
| `regex_match` | `pattern` (optional `flags`, e.g. `"i"`) | Passes if regex matches anywhere in executor output. |
| `regex_not_match` | `pattern` (optional `flags`) | Passes if regex does **not** match anywhere in executor output. |
| `contains_all` | `substrings` (`string[]`, optional `case_sensitive: false`) | Passes if every substring is present. |
| `contains_any` | `substrings` (`string[]`, optional `case_sensitive: false`) | Passes if at least one substring is present. |
| `forbids_any` | `substrings` (`string[]`, optional `case_sensitive: false`) | Passes if none of the substrings are present. |
| `number_bounds` | `pattern` (must have 1 numeric capture group), `min` and/or `max`, optional `match_mode` (`"all"` \| `"any"`, default `"any"`) | Extracts captured floats; passes if `"any"` (or `"all"`) fall within `[min, max]`. Fails if no number matches. |
| `python_check` | `fn` (function name in `<skill-dir>/eval/checks.py`) | Calls `fn(output: str, case: dict) -> tuple[bool, str]` (or `bool`). |

---

## 2. `eval/triggers.json` (Optional)

Tests ONLY the YAML frontmatter (`name` + `description`) of each variant against
a hermetic catalog of distractor skills — measuring true progressive-disclosure
Precision, Recall, and F1.

```json
{
  "skill_name": "deploy-service",
  "distractors": [
    {
      "name": "db-migrations",
      "description": "Author, validate, and run SQL schema migrations with zero-downtime lock checks."
    },
    {
      "name": "incident-triage",
      "description": "Investigate production alerts, inspect logs and traces, and draft postmortems."
    }
  ],
  "prompts": [
    {
      "id": "pos_canary_release",
      "prompt": "Roll out v2.4.0 of the billing service to staging and production with a 5% canary",
      "should_trigger": true
    },
    {
      "id": "neg_sql_migration",
      "prompt": "Add a non-nullable index migration for the orders table without locking writes",
      "should_trigger": false
    }
  ]
}
```

---

## 3. `eval/checks.py` (Optional)

Pure Python 3 standard-library module for domain-specific deterministic
assertions. Each check function takes `(output: str, case: dict)` and returns
either `(passed: bool, detail: str)` or `passed: bool`.

```python
import re

def check_deploy_manifest(output: str, case: dict) -> tuple[bool, str]:
    pcts = [float(m) for m in re.findall(r"canary_percent\s*[:=]\s*([0-9.]+)", output)]
    bad = [p for p in pcts if p > 10.0]
    if bad:
        return False, f"Found canary_percent above 10%: {bad}"
    return True, f"Checked {len(pcts)} canary setting(s); all <= 10%"
```

---

## 4. `run_eval_workflow.py` Args Reference

| Arg | Type | Default | Notes |
| :--- | :--- | :--- | :--- |
| `skill_dir` | `string` | **required** | Absolute path to target skill directory (contains `SKILL.md` and `eval/`). |
| `variant_a` | `object` | **required** | `{"label": str, "skill_ref": "none"\|"working"\|"git:prev"\|"git:<rev>"\|"path:<dir>", "model": "agy:<tier>"\|"openai:<url>::<model>", "extra_body": {...}}` (`extra_body` optional for OpenAI-compatible request fields like `reasoning_effort` or `thinking_budget`) |
| `variant_b` | `object` | **required** | Same schema as `variant_a`. |
| `openai_concurrency` | `int` | `1` | Max concurrent requests to `openai:` endpoints (keep `1` for local single-GPU / MLX / Ollama servers). |
| `openai_max_tokens` | `int` | `8192` | `max_tokens` passed to `openai:` chat completions (keep generous for reasoning models). |
| `openai_timeout` | `int` | `600` | Per-request HTTP timeout in seconds for `openai:` endpoints. |
| `mlflow_tracking_uri` | `string` | `null` | Optional MLflow server URL (falls back to `MLFLOW_TRACKING_URI`). Logs params, metrics, `scorecard.md`, `results.json`, and `eval_results_table.json` over stdlib REST (`--serve-artifacts` compatible). |
| `mlflow_experiment` | `string` | `skill-eval/<skill>` | Optional MLflow experiment name override. |
| `mlflow_run_name` | `string` | auto | Optional MLflow run name override. |
| `mlflow_params` / `mlflow_metrics` / `mlflow_tags` | `object` | `{}` | Optional extra key/value metadata merged into the MLflow run (e.g., `{"warm_tok_s": 66.7}`). |
| `extra_skill_dirs` | `string[]` | `[]` | Optional companion skills injected alongside the primary skill (e.g., generic base skill when evaluating a personal overlay). Each variant may optionally set `"extra_skill_ref"` (defaults to `"working"`). |
| `case_ids` | `string[]` | `null` | Optional subset of case IDs to run (defaults to all cases in `eval/cases.json`). |
| `trials` | `int` | `1` | Trials per `(case, variant)`. Use `3` to compute `pass^3` consistency. |
| `run_triggers` | `bool` | `true` | Run `eval/triggers.json` if present (auto-skipped if file does not exist or both variants share identical frontmatter & model). |
| `judge_model` | `string` | `"flash"` | Antigravity model tier for rubric grader and blind A/B comparator (`"flash"`, `"pro"`, `"inherit"`). |
| `debiased` | `bool` | `true` | Run blind pairwise A/B comparator in BOTH `(A,B)` and `(B,A)` orderings; inconsistent orderings resolve to `"tie"`. |
| `report_path` | `string` | `null` | Optional absolute path to write the Markdown scorecard (plus `.json` sibling). |
