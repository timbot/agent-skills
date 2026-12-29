---
name: skill-eval
description: >-
  Run hermetic, self-contained A/B evaluations and trigger precision/recall
  benchmarks for Antigravity skills and LLM models using run_workflow. Supports
  skill-vs-skill comparisons (e.g., git HEAD~1 vs HEAD, or no-skill vs
  with-skill), model-vs-model comparisons (Antigravity model tiers and local
  OpenAI-compatible/Ollama endpoints), deterministic checks, binary rubric
  grading, and blind randomized pairwise A/B judging. Activate whenever the user
  wants to test, benchmark, regression-check, or A/B-compare a skill or model.
---

# Skill Eval (Hermetic Skill & Model A/B Harness)

Measure whether a skill edit or model swap actually **improves, preserves, or
regresses** agent behavior — using zero external dependencies and zero side
effects on live tools or hardware.

- Workflow runner: [run_eval_workflow.py](./scripts/run_eval_workflow.py)
- Optional MLflow REST logger (zero-dependency): [mlflow_logger.py](./scripts/mlflow_logger.py)
- Eval suite file schema: [eval-schema.md](./references/eval-schema.md)

---

## Core Design Principles

1. **Hermetic by default:** Zero third-party Python packages, zero external
   SaaS services, and zero calls to live hardware/MCP servers during eval runs.
   All canned inputs, fixtures, and optional deterministic check helpers live
   inside the target skill's own `eval/` directory.
2. **Co-located eval assets:** Each evaluated skill owns its own suite under
   `<skill-dir>/eval/`:
   ```text
   <skill-dir>/
   ├── SKILL.md
   ├── references/
   └── eval/
       ├── cases.json       # Canned scenarios, fixtures, deterministic checks, binary rubric
       ├── triggers.json    # Optional: positive & near-miss negative trigger prompts
       └── checks.py        # Optional: pure-stdlib custom deterministic checks
   ```
3. **Two orthogonal A/B axes (or both at once):**
   - **Skill A/B:** Hold model constant, vary `skill_ref` (`"none"`, `"working"`,
     `"git:prev"` [previous commit that touched *this* skill dir — safe in monorepos],
     `"git:<rev>"`, or `"path:/abs/dir"`).
   - **Model A/B:** Hold skill constant, vary `model` (`"agy:inherit"`,
     `"agy:pro"`, `"agy:flash"`, `"agy:flash_lite"`, or
     `"openai:http://<host>:<port>/v1::<model>"` for local Ollama / vLLM /
     llama.cpp endpoints).
4. **Tiered, debiased grading:**
   - **Deterministic checks first** (0 variance): regex, numeric bounds, custom
     Python assertions from `eval/checks.py`.
   - **Binary rubric checklist** (`PASS`/`FAIL` + verbatim quote) graded
     blindly per variant.
   - **Blind pairwise A/B Comparator** with randomized order (or swapped dual
     order when `debiased: true`) to cancel position bias.
   - **Trigger Precision / Recall / F1** testing only YAML frontmatter
     (`name` + `description`) against a hermetic distractor catalog.

---

## Workflow

### 1. Resolve Target Skill & Inspect Its `eval/` Suite

1. Resolve the real path (follow symlinks!):
   ```bash
   realpath ~/.gemini/config/skills/<name>
   ```
2. Check whether `<skill-dir>/eval/cases.json` (and optionally `triggers.json`)
   exists.
   - If not, author a crisp starter suite following
     [eval-schema.md](./references/eval-schema.md), seeding cases directly from
     the skill's highest-stakes rules and any real-world failures found via
     `skill-tuner`.
   - Keep fixture data self-contained inside `cases.json` (e.g., canned tool
     library or workspace snapshots) so executors never need live MCP calls.

### 2. Choose Variants & Run `run_eval_workflow.py`

Invoke `run_workflow` pointing `ScriptPath` at the resolved path of
`~/.gemini/config/skills/skill-eval/scripts/run_eval_workflow.py` (resolve `~`
or symlinks to an absolute path first) with an `Args` JSON payload:

```json
{
  "skill_dir": "/abs/path/to/target-skill",
  "variant_a": {
    "label": "baseline (HEAD~1)",
    "skill_ref": "git:HEAD~1",
    "model": "agy:inherit"
  },
  "variant_b": {
    "label": "tuned (HEAD)",
    "skill_ref": "working",
    "model": "agy:inherit"
  },
  "trials": 1,
  "run_triggers": true,
  "judge_model": "flash",
  "debiased": true,
  "report_path": "/abs/path/to/artifact_or_scratch/eval_report.md"
}
```

#### Common Configurations
- **Verify a skill edit (`HEAD~1` vs. `working`):** `variant_a.skill_ref = "git:HEAD~1"`, `variant_b.skill_ref = "working"`.
- **Measure skill value-add (`no-skill` vs. `with-skill`):** `variant_a.skill_ref = "none"`, `variant_b.skill_ref = "working"`.
- **Model A/B (Antigravity tiers):** Keep `skill_ref: "working"` on both; set `variant_a.model = "agy:flash"` and `variant_b.model = "agy:pro"` (or `"agy:inherit"`).
- **Local vs. Cloud LLM:** Keep `skill_ref: "working"` on both; set `variant_a.model = "openai:http://localhost:11434/v1::qwen3:32b"` and `variant_b.model = "agy:inherit"`.
- **Consistency check (`pass^3`):** Set `"trials": 3` (recommended for safety-critical skills before committing or shipping).
- **Paired/stacked skill eval:** Pass `"extra_skill_dirs": ["/abs/path/to/generic-skill"]` (and optional `extra_skill_ref` per variant) when testing a personal overlay alongside its generic base skill.
- **Optional MLflow tracking (zero-dependency):** Pass `"mlflow_tracking_uri": "http://localhost:5000"` (or set `MLFLOW_TRACKING_URI`) to log params, metrics, `scorecard.md`, `results.json`, and an MLflow Evaluation table (`eval_results_table.json`) via stdlib HTTP REST (`--serve-artifacts` compatible). You can also backfill saved `.json` scorecards later with `python3 scripts/mlflow_logger.py --tracking-uri <url> <report.json>`.

### 3. Review the Scorecard & Regressions

1. Read the generated Markdown report (at `report_path`, or printed in the
   workflow output).
2. Present the user a crisp summary:
   - **Overall pass rate** (deterministic + rubric) for Variant A vs. Variant B
     (and `pass^k` when `trials > 1`)
   - **Blind A/B win / loss / tie** breakdown
   - **Trigger Precision / Recall / F1** (if `triggers.json` ran)
   - **Exact assertion diffs:** every improvement (`FAIL → PASS`) and every
     regression (`PASS → FAIL`)
   - **Actionable next step:** ship, tighten a regressed rule, or add a missing
     edge-case test.
3. Never leave runtime result files inside a git repository unless the user
   explicitly asks to snapshot benchmark reports there — write reports to the
   conversation's artifact or scratch directory by default.
