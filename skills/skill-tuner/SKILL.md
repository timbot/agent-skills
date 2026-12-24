---
name: skill-tuner
description: >-
  Audit and improve Antigravity skills (and paired generic + personal overlay
  skills) by mining real Antigravity conversation transcripts for user
  corrections, tool errors, retry clusters, violated rules, and missed skill
  triggers. Activate whenever the user wants to tune, tighten, debug, or
  update one or more SKILL.md files based on past conversations or completed
  runs.
---

# Skill Tuner (Transcript-Driven Skill Improvement)

Systematically improve Antigravity skills from real conversation transcripts
without bloating `SKILL.md` or leaking personal specifics into generic project
skills.

Helper script: [mine_transcripts.py](./scripts/mine_transcripts.py)
Rubric & layer-routing guide: [authoring-rubric.md](./references/authoring-rubric.md)

---

## 1. Resolve Target Skills & Layer Boundaries

Before looking at any transcript:

1. **Resolve exact source paths** (follow symlinks!). Many skills in
   `~/.gemini/config/skills/` or `~/.gemini/config/plugins/` are symlinks into
   git repositories. Always inspect and edit the real source files:
   ```bash
   realpath ~/.gemini/config/skills/<name>/SKILL.md
   ```
2. **Read every target `SKILL.md` in full** (plus any linked `references/` or
   `scripts/`) and check recent `git log -n 10 --oneline` in the target skill
   and underlying tool repos. You must know what is *already* written — and what
   code/skill fixes were already committed late in a long session — so you spot
   ignored rules, contradictions, and pruning opportunities instead of reporting
   already-fixed issues or appending duplicates.
3. **Establish the layer boundary** when tuning a paired stack (e.g., a
   portable project skill like `deploy-service` alongside a personal/team
   overlay like `my-infra`):
   - **Generic / project skill**: portable engineering rules, safety gates,
     tool-usage contracts, workflows valid for any user. Zero hostnames, LAN
     IPs, personal resource IDs, or local paths.
   - **Personal / overlay skill**: specific hosts/IPs, deployment commands,
     local environment quirks, empirical calibrations, personal preferences.
   - **Code / tool defect (not a skill edit)**: real bugs or missing guards in
     an MCP server, CLI, or script — track separately instead of papering over
     them permanently in `SKILL.md`.

See [authoring-rubric.md](./references/authoring-rubric.md) for the full
routing table.

---

## 2. Discover & Select Source Conversations

Use [mine_transcripts.py](./scripts/mine_transcripts.py) (and optionally the
`conversations` skill's `ListConversations` for user titles/tags) to pick
high-signal conversations:

```bash
MINER=~/.gemini/config/skills/skill-tuner/scripts/mine_transcripts.py

# Find conversations that loaded or mentioned a skill
python3 "$MINER" find --skill deploy-service --limit 15

# Find conversations that called specific MCP/CLI tools
python3 "$MINER" find --tool kubernetes --since 2026-12-01 --limit 15

# Find conversations where the topic came up WITHOUT loading the skill (trigger gaps!)
python3 "$MINER" find --skill deploy-service --missed-only --limit 10

# Regex search over user prompts & compaction checkpoints
python3 "$MINER" find --query "canary|rollback|staging" --limit 15
```

If the user named a specific run/task (e.g., "from yesterday's release run"),
confirm the matching conversation ID(s) first.

---

## 3. Mine Transcripts Without Flooding Context

> **Never read raw multi-MB `transcript.jsonl` files directly into context.**
> Always start with `digest`, then drill into specific `step_index` windows via
> `step` (which reads untruncated entries from `transcript_full.jsonl`).

1. **Generate a compact forensic digest** for each selected conversation:
   ```bash
   python3 "$MINER" digest <conversation_id>
   ```
   For very long sessions (100+ turns), slice by `--sections`
   (`summary,checkpoints`, then `user-turns`, then `errors,retries`) or by
   `--from-step` / `--to-step`.
2. **Parallelize across multiple conversations**:
   - For **1–2 conversations**: mine directly.
   - For **3–5 conversations**: launch parallel `research` subagents via
     `invoke_subagent`, each mining one conversation ID with `mine_transcripts.py`
     and returning structured evidence items.
   - For **6+ conversations**: consider `run_workflow` to fan out extraction
     and aggregate cross-conversation patterns.
3. **Inspect high-signal moments in full** (`transcript_full.jsonl`):
   Whenever the digest flags a `[FRICTION/CORRECTION]` user turn, a tool error,
   a retry cluster, or a pivotal checkpoint, pull the exact surrounding turns:
   ```bash
   python3 "$MINER" step <conversation_id> <step_index> --window 3
   ```

---

## 4. Synthesize Evidence-Backed Findings

Classify every finding using the 7-class taxonomy in
[authoring-rubric.md](./references/authoring-rubric.md):

1. **Trigger / discovery gap** (`description` frontmatter)
2. **Violated existing rule** (rule existed, still failed → sharpen/promote/add
   enforceable check)
3. **Missing hard constraint / gotcha** (new concrete rule with exact
   numbers/flags/checks)
4. **User correction / preference**
5. **Thrashing / retry cluster** (codify exact working invocation or helper)
6. **Stale / contradicted / duplicated line** (update or prune!)
7. **Tool / code bug** (separate follow-up list; do not bloat the skill)

Every finding **must** include:
- **Evidence citation**: clickable link `[<short label>](conversation://<id>)`
  plus exact `step_index`(es)
- **Target layer**: Generic skill vs. Personal overlay vs. Code/tool issue
- **Action**: `Add`, `Strengthen`, `Move`, `Prune`, or `File tool issue`

---

## 5. Present a Reviewable Proposal First

Unless the user explicitly asked to apply edits immediately, present a concise
**Skill Tuning Proposal** before editing files:

- Group proposals by target file (with clickable `file://` links to exact line
  ranges being modified or pruned).
- Separate **Code / Tool Follow-ups** into their own short list.
- Highlight any **layer-boundary judgment calls** (generic vs. personal) and
  any **pruning/consolidation** you recommend to keep the skill tight.
- Ask the user to approve or trim the list before applying edits.

---

## 6. Apply Edits & Validate

Once approved:

1. **Edit the resolved source files** cleanly — merge into existing sections,
   avoid one-off part stories, and move bulky reference material into
   `references/` if `SKILL.md` grows past ~250–300 lines.
2. **Verify quality & hygiene**:
   - Check `git diff` in each affected repo to confirm clean diffs and zero
     private/shop leakage into generic project skills.
   - If the skill lives inside a plugin, run `agy plugin validate <plugin-dir>`
     (when `agy` is installed) or verify valid YAML frontmatter (`name` matches
     directory name, concise `description`).
3. **Git discipline**: Do **not** commit or push automatically unless the user
   explicitly asks — summarize the exact diffs across repos and offer to commit
   once they've reviewed them.
