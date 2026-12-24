# Skill Tuning Rubric & Layer-Routing Guide

Use this reference when turning raw conversation forensics into concrete, durable `SKILL.md` edits.

---

## 1. Signal Taxonomy (What to Mine From Transcripts)

| Signal Class | How to Spot It in a Transcript | Right Remedy |
| :--- | :--- | :--- |
| **1. Trigger / Discovery Gap** | Skill wasn't read (`Skills Loaded` omits it) despite matching user intent, OR it was read unnecessarily and added noise. | Refine YAML frontmatter `description` with concrete trigger nouns, tool/product names, and negative boundaries ("Don't use for..."). |
| **2. Ignored Existing Rule** | `SKILL.md` *already* had the rule, the skill was loaded, yet the agent still violated it. | Diagnose *why*: buried in prose, ambiguous threshold, or missing a concrete check. Promote into a bold hard rule, pre-flight checklist item, or runnable validation command — never just repeat the same sentence twice. |
| **3. Missing Hard Constraint / Gotcha** | Real failure, physical crash/alarm, bad output, wrong coordinate convention, or subtle API/tool trap discovered mid-run. | Add a concise, falsifiable rule with exact numbers, thresholds, or tool/flag names (e.g., `cycle: "deep"` rather than `"be careful with drilling"`). |
| **4. User Correction / Preference** | User pushed back, clarified expectations, changed workflow order, or specified a personal preference ("always show preview first", "don't auto-commit", "use fixture X"). | Capture the generalized preference in the appropriate layer (personal overlay if user-specific; generic skill if universally better). |
| **5. Thrashing / Retry Cluster** | Agent spent 4+ turns guessing tool schemas, CLI flags, file paths, or multi-step recipes before finding the working sequence. | Codify the exact working recipe, parameter pattern, or a tiny script in `scripts/`. |
| **6. Stale / Contradicted / Duplicated Rule** | Existing line in `SKILL.md` was disproven by newer empirical data, superseded by a tool/firmware update, or duplicated across two skills. | **Update or delete** the stale line. Tuning should prune as aggressively as it adds. |
| **7. Underlying Tool / Code Defect** | Friction came from an actual bug, missing guard, or poor error message in an MCP server, CLI, or daemon. | **Do not bury permanent workarounds in a skill.** Report it under a separate **Code / Tool Follow-ups** section. If an interim workaround is genuinely needed today, label it clearly with its removal condition. |

---

## 2. Layer Routing (Generic Project Skill vs. Personal Overlay Skill)

Many real setups pair a **generic/portable skill** (often checked into a tool's repository under `.agents/skills/` and symlinked globally) with a **personal/environment overlay skill** (e.g., inside a private personal or team plugin).

Route every finding through this decision table:

| Question | Route to **Generic / Project Skill** | Route to **Personal / Environment Overlay Skill** |
| :--- | :--- | :--- |
| Would another user with the same tool/hardware benefit from this? | **Yes** | No |
| Does it contain private IPs, hostnames, LAN paths, SSH/deploy commands, or personal account details? | **Never** | **Yes** |
| Is it about environment-specific quirks of *this specific* setup (private cluster names, local device IDs, empirical calibration snapshot, personal hardware settings)? | **No** (instead instruct: "query live MCP resource / inspect local config") | **Yes** |
| Is it a general safety gate, invariant, tool-usage contract, or portable workflow recipe? | **Yes** | **No** (don't duplicate; cross-reference the generic skill) |
| Is it a personal workflow/communication preference of this user? | Only if broadly good practice | **Yes** |

### Cross-layer Hygiene Checks
- **No leakage into public/generic repos**: Before finishing edits to a project skill, verify zero hostnames, LAN IPs, local `/Users/...` paths, or personal environment IDs slipped in.
- **No drift / duplication**: When a rule lives in the generic skill, don't restate it in the overlay skill; the overlay should only add environment-specific deltas or parameters.
- **Live state over static notes**: If an MCP server or CLI exposes live state (tool catalogs, calibrations, cluster/workspace state, inventory), instruct the agent to query it rather than hardcoding values that will go stale.

---

## 3. Anti-Bloat & Craft Rules

Skills are loaded into the agent's working context. Bloated skills degrade recall of *every* rule inside them.

1. **Distill the invariant, drop the story**: Never narrate a specific past task or ticket ("When we deployed v2.4 on Dec 18..."). Extract the general engineering rule ("Always verify canary error budgets before promoting traffic past 10%...").
2. **One crisp place per rule**: Merge new findings into existing sections rather than appending a "Lessons Learned" or "Misc Tips" junk drawer at the bottom.
3. **Prefer executable checks & thresholds over adjectives**:
   - Weak: `"Be careful about rolling out too fast or breaking migrations."`
   - Strong: `"Cap initial canary at <= 10% traffic for >= 10 min; require 0 schema lock warnings from dry-run before applying."`
4. **Progressive disclosure ceiling**: Aim to keep `SKILL.md` under **~250–300 lines**. If detailed reference tables, examples, or troubleshooting matrices grow past that, move them into `references/<topic>.md` and link from `SKILL.md`.
5. **Measure net delta**: In your tuning proposal, explicitly look for at least a few things to **tighten, merge, or prune** whenever adding new rules so the skill stays sharper over time, not just longer.
6. **Respect `frontmatter`**:
   - `name` must remain lowercase `kebab-case` and match the parent skill directory name.
   - `description` is the sole trigger surface for progressive disclosure — keep it dense with the exact situations, tools, and boundaries where the skill should activate.
