# agent-skills

Zero-dependency, self-contained skills for [Google Antigravity](https://antigravity.google) focused on **closed-loop skill improvement and evaluation**.

## Included Skills

| Skill | What It Does | Key Assets |
| :--- | :--- | :--- |
| **[`skill-tuner`](./skills/skill-tuner/SKILL.md)** | Audits and improves Antigravity skills (including paired generic project + personal overlay stacks) by mining real local conversation transcripts (`transcript.jsonl` / `transcript_full.jsonl`) for user corrections, tool errors, retry clusters, violated rules, stale data, and missed triggers. | [`scripts/mine_transcripts.py`](./skills/skill-tuner/scripts/mine_transcripts.py), [`references/authoring-rubric.md`](./skills/skill-tuner/references/authoring-rubric.md) |
| **[`skill-eval`](./skills/skill-eval/SKILL.md)** | Runs hermetic, dependency-free **Skill A/B** (`git:prev` / `git:<rev>` / `none` vs. `working`), **Model A/B** (Antigravity model tiers or local OpenAI-compatible/Ollama endpoints), and **Trigger Precision/Recall/F1** benchmarks via Antigravity's `run_workflow`, with optional zero-dependency MLflow REST logging. | [`scripts/run_eval_workflow.py`](./skills/skill-eval/scripts/run_eval_workflow.py), [`scripts/mlflow_logger.py`](./skills/skill-eval/scripts/mlflow_logger.py), [`references/eval-schema.md`](./skills/skill-eval/references/eval-schema.md) |

## How They Work Together

1. **Mine & Tune (`skill-tuner`)**: After a real working session, mine the conversation transcript without blowing up context (`mine_transcripts.py find` / `digest` / `step`), route each lesson to the right layer (portable project skill vs. personal overlay vs. underlying code bug), and apply crisp, anti-bloat edits to `SKILL.md`.
2. **Verify & Benchmark (`skill-eval`)**: Store canned regression cases, trigger sets, and optional pure-Python checks right alongside each skill under `<skill-dir>/eval/`. Run isolated, hermetic A/B comparisons (`git:prev` vs. `working`, `no-skill` vs. `with-skill`, or model vs. model) with deterministic assertions, binary rubric grading, and dual-order debiased blind pairwise judging.

## Installation

Clone the repository and symlink the skills you want into your global Antigravity skills directory (`~/.gemini/config/skills/`):

```bash
git clone https://github.com/timbot/agent-skills.git
cd agent-skills

mkdir -p ~/.gemini/config/skills
ln -s "$(pwd)/skills/skill-tuner" ~/.gemini/config/skills/skill-tuner
ln -s "$(pwd)/skills/skill-eval" ~/.gemini/config/skills/skill-eval
```

No third-party Python packages, external services, or API keys are required — both skills run exclusively on Python 3's standard library and Antigravity's built-in tools.

## Quick Usage Examples

- **Tune a skill from recent conversations:**
  > `/skill-tuner tune deploy-service from yesterday's release conversations`
- **Verify a skill edit against its previous commit (`git:prev` vs. `working`):**
  > `/skill-eval compare deploy-service git:prev vs working`
- **Benchmark two models on the same skill (e.g., local Ollama vs. cloud):**
  > `/skill-eval compare openai:http://localhost:11434/v1::qwen3:32b vs agy:inherit on deploy-service`

## License

[MIT](./LICENSE)
