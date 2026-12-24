# agent-skills

Reusable, standalone Antigravity agent skills.

## Skills

- **[skill-tuner](./skills/skill-tuner/SKILL.md)** — Audit and improve Antigravity skills (including paired generic project + personal overlay skills) by mining real Antigravity conversation transcripts for user corrections, tool errors, retry clusters, violated rules, stale data, and missed skill triggers.
- **[skill-eval](./skills/skill-eval/SKILL.md)** — Run hermetic, zero-dependency Skill A/B (`HEAD~1` vs. `HEAD`, `no-skill` vs. `with-skill`), Model A/B (Antigravity tiers or local OpenAI-compatible/Ollama endpoints), and trigger precision/recall benchmarks against per-skill `eval/` suites.

## Local Installation (Symlink)

Symlink any skill into your global Antigravity skills directory:

```bash
ln -s "$(pwd)/skills/skill-tuner" ~/.gemini/config/skills/skill-tuner
ln -s "$(pwd)/skills/skill-eval" ~/.gemini/config/skills/skill-eval
```
