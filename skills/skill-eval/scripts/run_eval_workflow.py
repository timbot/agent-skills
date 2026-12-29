"""
run_eval_workflow.py — Hermetic, zero-dependency Antigravity `run_workflow` script
for Skill A/B, Model A/B, and Trigger Precision/Recall evaluation.

Designed to be executed via Antigravity's `run_workflow` tool with `Args` JSON:
  {
    "skill_dir": "/abs/path/to/skill",
    "variant_a": {"label": "HEAD~1", "skill_ref": "git:HEAD~1", "model": "agy:inherit"},
    "variant_b": {"label": "HEAD",   "skill_ref": "working",    "model": "agy:inherit"},
    "trials": 1,
    "run_triggers": true,
    "judge_model": "flash",
    "debiased": true,
    "report_path": "/abs/path/to/report.md"
  }

Supported `skill_ref`:
  - "none"          : No skill loaded (raw base-model baseline)
  - "working"       : Current files on disk in `skill_dir`
  - "git:<rev>"     : Read SKILL.md + references/*.md at `<rev>` via `git show` (zero working-tree mutation)
  - "path:<dir>"    : Read SKILL.md + references/*.md from `<dir>`

Supported `model`:
  - "agy:<tier>"    : Antigravity native workflow agent ("agy:inherit", "agy:pro", "agy:flash", "agy:flash_lite")
  - "openai:<base_url>::<model_name>" (optional "::env:<KEY_ENV_VAR>")
                    : Any OpenAI-compatible HTTP endpoint (Ollama, vLLM, llama.cpp, LM Studio, etc.) via stdlib urllib
"""

import asyncio
import importlib.util
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path


# ---------------------------------------------------------------------------
# Helpers: Hermetic Skill Snapshot Loader (working / git:<rev> / path / none)
# ---------------------------------------------------------------------------

def _git_root(path: Path) -> Path | None:
    res = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return None
    return Path(res.stdout.strip())


def _parse_frontmatter(skill_md: str) -> tuple[str, str]:
    """Extract (name, description) from YAML frontmatter without PyYAML."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", skill_md, re.DOTALL)
    if not m:
        return "", ""
    fm = m.group(1)
    name = ""
    desc_lines: list[str] = []
    in_desc = False
    for line in fm.splitlines():
        if re.match(r"^name\s*:", line):
            in_desc = False
            name = line.split(":", 1)[1].strip().strip("\"'")
        elif re.match(r"^description\s*:", line):
            val = line.split(":", 1)[1].strip()
            if val in (">", ">-", "|", "|-", ""):
                in_desc = True
                desc_lines = []
            else:
                in_desc = False
                desc_lines = [val.strip("\"'")]
        elif in_desc:
            if line.startswith((" ", "\t")):
                desc_lines.append(line.strip())
            elif line.strip() == "":
                desc_lines.append("")
            else:
                in_desc = False
    return name, " ".join(s for s in desc_lines if s).strip()


def load_skill_snapshot(skill_dir: Path, skill_ref: str) -> dict:
    """Return {'ref', 'name', 'description', 'skill_md', 'references': [(rel, text)], 'bundle_text'}."""
    skill_dir = skill_dir.resolve()
    if not skill_ref or skill_ref == "none":
        return {
            "ref": "none",
            "name": skill_dir.name,
            "description": "",
            "skill_md": "",
            "references": [],
            "bundle_text": "",
        }

    skill_md = ""
    refs: list[tuple[str, str]] = []

    if skill_ref == "working" or skill_ref.startswith("path:"):
        root = skill_dir if skill_ref == "working" else Path(skill_ref[5:]).expanduser().resolve()
        sfile = root / "SKILL.md"
        if not sfile.exists():
            raise FileNotFoundError(f"SKILL.md not found at {sfile}")
        skill_md = sfile.read_text(encoding="utf-8")
        ref_dir = root / "references"
        if ref_dir.is_dir():
            for rf in sorted(ref_dir.glob("*.md")):
                refs.append((f"references/{rf.name}", rf.read_text(encoding="utf-8")))

    elif skill_ref.startswith("git:"):
        rev = skill_ref[4:].strip()
        repo = _git_root(skill_dir)
        if not repo:
            raise RuntimeError(f"Cannot load {skill_ref}: {skill_dir} is not inside a git repo")
        rel_dir = skill_dir.relative_to(repo).as_posix()
        if rev == "prev":
            # Resolve the previous commit that actually modified this skill directory
            # (safe in monorepos where unrelated commits may sit at HEAD).
            hist = subprocess.run(
                ["git", "-C", str(repo), "log", "-n", "2", "--format=%H", "--", rel_dir],
                capture_output=True,
                text=True,
            )
            shas = [s.strip() for s in hist.stdout.splitlines() if s.strip()]
            if len(shas) < 2:
                raise RuntimeError(f"git:prev requires at least 2 commits touching {rel_dir}")
            rev = shas[1]

        show = subprocess.run(
            ["git", "-C", str(repo), "show", f"{rev}:{rel_dir}/SKILL.md"],
            capture_output=True,
            text=True,
        )
        if show.returncode != 0:
            raise RuntimeError(f"git show {rev}:{rel_dir}/SKILL.md failed: {show.stderr.strip()}")
        skill_md = show.stdout

        ls = subprocess.run(
            ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", rev, f"{rel_dir}/references"],
            capture_output=True,
            text=True,
        )
        if ls.returncode == 0:
            for rpath in sorted(ln.strip() for ln in ls.stdout.splitlines() if ln.strip().endswith(".md")):
                rshow = subprocess.run(
                    ["git", "-C", str(repo), "show", f"{rev}:{rpath}"],
                    capture_output=True,
                    text=True,
                )
                if rshow.returncode == 0:
                    rel_ref = rpath[len(rel_dir) + 1 :] if rpath.startswith(rel_dir + "/") else rpath
                    refs.append((rel_ref, rshow.stdout))
    else:
        raise ValueError(f"Unsupported skill_ref: {skill_ref!r}")

    name, desc = _parse_frontmatter(skill_md)
    chunks = [f"=== SKILL: {name or skill_dir.name} ({skill_ref}) ===\n{skill_md.strip()}"]
    for rel, txt in refs:
        chunks.append(f"\n=== LINKED REFERENCE: {rel} ===\n{txt.strip()}")

    return {
        "ref": skill_ref,
        "name": name or skill_dir.name,
        "description": desc,
        "skill_md": skill_md,
        "references": refs,
        "bundle_text": "\n".join(chunks),
    }


# ---------------------------------------------------------------------------
# Helpers: Deterministic Check Engine (stdlib + optional eval/checks.py)
# ---------------------------------------------------------------------------

def load_custom_checks(skill_dir: Path):
    cpath = skill_dir / "eval" / "checks.py"
    if not cpath.exists():
        return None
    spec = importlib.util.spec_from_file_location("skill_eval_custom_checks", str(cpath))
    if not spec or not spec.loader:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_deterministic_checks(output: str, case: dict, custom_mod) -> list[dict]:
    results: list[dict] = []
    for chk in case.get("deterministic_checks") or []:
        cid = chk["id"]
        ctype = chk["type"]
        desc = chk.get("description", cid)
        passed = False
        detail = ""

        if ctype in ("regex_match", "regex_not_match"):
            flags = 0
            fstr = chk.get("flags", "")
            if "i" in fstr:
                flags |= re.IGNORECASE
            if "m" in fstr:
                flags |= re.MULTILINE
            if "s" in fstr:
                flags |= re.DOTALL
            m = re.search(chk["pattern"], output, flags)
            if ctype == "regex_match":
                passed = m is not None
                detail = f"Matched: {m.group(0)[:80]!r}" if m else f"Pattern not found: {chk['pattern']}"
            else:
                passed = m is None
                detail = "Confirmed absent" if passed else f"Forbidden match: {m.group(0)[:80]!r}"

        elif ctype in ("contains_all", "contains_any", "forbids_any"):
            cs = chk.get("case_sensitive", False)
            hay = output if cs else output.lower()
            subs = chk.get("substrings") or []
            hits = [s for s in subs if (s if cs else s.lower()) in hay]
            if ctype == "contains_all":
                missing = [s for s in subs if s not in hits]
                passed = len(missing) == 0
                detail = "All present" if passed else f"Missing: {missing}"
            elif ctype == "contains_any":
                passed = len(hits) > 0
                detail = f"Matched: {hits[:3]}" if passed else f"None of {subs} found"
            else:
                passed = len(hits) == 0
                detail = "None present" if passed else f"Forbidden found: {hits}"

        elif ctype == "number_bounds":
            flags = re.IGNORECASE if "i" in chk.get("flags", "i") else 0
            vals = []
            for m in re.finditer(chk["pattern"], output, flags):
                try:
                    vals.append(float(m.group(1)))
                except (IndexError, ValueError):
                    continue
            lo = chk.get("min")
            hi = chk.get("max")
            mode = chk.get("match_mode", "any")
            if not vals:
                passed = False
                detail = f"No numeric match for pattern {chk['pattern']}"
            else:
                in_bounds = [
                    v for v in vals
                    if (lo is None or v >= lo) and (hi is None or v <= hi)
                ]
                passed = (len(in_bounds) == len(vals)) if mode == "all" else (len(in_bounds) > 0)
                detail = f"Values={vals}, expected [{lo}, {hi}] ({mode})"

        elif ctype == "python_check":
            fn_name = chk["fn"]
            if custom_mod is None or not hasattr(custom_mod, fn_name):
                passed = False
                detail = f"Custom check function {fn_name!r} not found in eval/checks.py"
            else:
                ret = getattr(custom_mod, fn_name)(output, case)
                if isinstance(ret, tuple):
                    passed, detail = bool(ret[0]), str(ret[1])
                else:
                    passed, detail = bool(ret), "OK" if ret else "Failed"
        else:
            passed = False
            detail = f"Unknown deterministic check type: {ctype!r}"

        results.append({
            "id": cid,
            "kind": "deterministic",
            "description": desc,
            "pass": passed,
            "detail": detail,
        })
    return results


# ---------------------------------------------------------------------------
# Helpers: Model Backend Execution (Antigravity agent() OR OpenAI-compat HTTP)
# ---------------------------------------------------------------------------

def _openai_chat_sync(
    base_url: str,
    model_name: str,
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 8192,
    extra_body: dict | None = None,
    timeout_s: int = 600,
) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model_name,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if extra_body:
        payload.update(extra_body)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    msg = data["choices"][0]["message"]
    content = (msg.get("content") or "").strip()
    if content:
        return content
    # Fallback for reasoning models that exhaust max_tokens inside `reasoning` / `reasoning_content`
    return (msg.get("reasoning") or msg.get("reasoning_content") or "").strip()


def _parse_openai_spec(model_spec: str) -> tuple[str, str, str]:
    parts = model_spec[len("openai:") :].split("::")
    if len(parts) < 2:
        raise ValueError(
            f"Invalid openai model spec {model_spec!r}; expected 'openai:<base_url>::<model>[::env:<VAR>]'"
        )
    base_url, model_name = parts[0], parts[1]
    api_key = ""
    if len(parts) >= 3 and parts[2].startswith("env:"):
        api_key = os.environ.get(parts[2][4:], "")
    return base_url, model_name, api_key


_OPENAI_SEM: asyncio.Semaphore | None = None
_OPENAI_MAX_TOKENS: int = 8192
_OPENAI_TIMEOUT_S: int = 600


async def run_executor(variant: dict, role: str, system_block: str, user_prompt: str) -> dict:
    """Execute one isolated trial on either Antigravity (`agy:<tier>`) or OpenAI-compatible HTTP."""
    model_spec = variant.get("model", "agy:inherit")
    t0 = time.monotonic()

    if model_spec.startswith("agy:"):
        tier = model_spec[4:].strip() or "inherit"
        full_prompt = (
            f"{system_block}\n\n"
            f"=== USER TASK ===\n{user_prompt}\n\n"
            "=== OUTPUT INSTRUCTIONS ===\n"
            "Return your complete, concrete answer directly via the `finish` tool "
            "as a single string. Do NOT call any filesystem, shell, web, or MCP tools."
        )
        out = await agent(
            full_prompt,
            schema={"type": "string"},
            role=role,
            model=tier,
        )
        elapsed = round(time.monotonic() - t0, 2)
        return {"output": str(out), "elapsed_s": elapsed}

    elif model_spec.startswith("openai:"):
        base_url, model_name, api_key = _parse_openai_spec(model_spec)
        extra_body = variant.get("extra_body") or None
        if _OPENAI_SEM is not None:
            async with _OPENAI_SEM:
                t0 = time.monotonic()
                out = await asyncio.to_thread(
                    _openai_chat_sync,
                    base_url,
                    model_name,
                    api_key,
                    system_block,
                    user_prompt,
                    _OPENAI_MAX_TOKENS,
                    extra_body,
                    _OPENAI_TIMEOUT_S,
                )
                elapsed = round(time.monotonic() - t0, 2)
        else:
            out = await asyncio.to_thread(
                _openai_chat_sync,
                base_url,
                model_name,
                api_key,
                system_block,
                user_prompt,
                _OPENAI_MAX_TOKENS,
                extra_body,
                _OPENAI_TIMEOUT_S,
            )
            elapsed = round(time.monotonic() - t0, 2)
        return {"output": str(out), "elapsed_s": elapsed}

    else:
        raise ValueError(f"Unsupported model spec: {model_spec!r}")


# ---------------------------------------------------------------------------
# Main Workflow Execution
# ---------------------------------------------------------------------------

skill_dir = Path(args["skill_dir"]).expanduser().resolve()
var_a = dict(args["variant_a"])
var_b = dict(args["variant_b"])
trials = int(args.get("trials", 1))
judge_model = args.get("judge_model", "flash")
debiased = bool(args.get("debiased", True))
run_triggers_flag = bool(args.get("run_triggers", True))
openai_concurrency = max(1, int(args.get("openai_concurrency", 1)))
_OPENAI_SEM = asyncio.Semaphore(openai_concurrency)
_OPENAI_MAX_TOKENS = max(256, int(args.get("openai_max_tokens", 8192)))
_OPENAI_TIMEOUT_S = max(30, int(args.get("openai_timeout", 600)))
mlflow_tracking_uri = (
    str(args.get("mlflow_tracking_uri") or os.environ.get("MLFLOW_TRACKING_URI") or "").strip()
)
mlflow_experiment = args.get("mlflow_experiment") or None
mlflow_run_name = args.get("mlflow_run_name") or None
mlflow_tags = dict(args.get("mlflow_tags") or {})
mlflow_metrics = dict(args.get("mlflow_metrics") or {})
mlflow_params = dict(args.get("mlflow_params") or {})
extra_skill_dirs = [Path(p).expanduser().resolve() for p in (args.get("extra_skill_dirs") or [])]
case_id_filter = set(args["case_ids"]) if args.get("case_ids") else None
report_path = Path(args["report_path"]).expanduser().resolve() if args.get("report_path") else None

cases_file = skill_dir / "eval" / "cases.json"
triggers_file = skill_dir / "eval" / "triggers.json"
if not cases_file.exists():
    raise FileNotFoundError(f"No eval/cases.json found in {skill_dir}")

cases_doc = json.loads(cases_file.read_text(encoding="utf-8"))
shared_context = (cases_doc.get("shared_context") or "").strip()
all_cases = cases_doc.get("cases") or []
cases = [c for c in all_cases if (case_id_filter is None or c["id"] in case_id_filter)]
if not cases:
    raise RuntimeError("No matching eval cases to run.")

custom_checks_mod = load_custom_checks(skill_dir)

phase("1. Load Hermetic Skill Snapshots")
snap_a = load_skill_snapshot(skill_dir, var_a.get("skill_ref", "working"))
snap_b = load_skill_snapshot(skill_dir, var_b.get("skill_ref", "working"))

def _build_full_skill_bundle(primary_snap: dict, variant: dict) -> str:
    blocks = []
    if primary_snap["bundle_text"]:
        blocks.append(primary_snap["bundle_text"])
    extra_ref = variant.get("extra_skill_ref", "working")
    for ed in extra_skill_dirs:
        es = load_skill_snapshot(ed, extra_ref)
        if es["bundle_text"]:
            blocks.append(es["bundle_text"])
    return "\n\n".join(blocks)

bundle_a = _build_full_skill_bundle(snap_a, var_a)
bundle_b = _build_full_skill_bundle(snap_b, var_b)

log(f"Skill dir: {skill_dir}")
log(f"Variant A: {var_a['label']} | skill={var_a.get('skill_ref')} ({len(bundle_a)} chars) | model={var_a.get('model')}")
log(f"Variant B: {var_b['label']} | skill={var_b.get('skill_ref')} ({len(bundle_b)} chars) | model={var_b.get('model')}")
log(f"Cases: {len(cases)} x {trials} trial(s) x 2 variants = {len(cases) * trials * 2} executions")


# ---------------------------------------------------------------------------
# Phase 2: Execute Isolated Scenarios in Parallel
# ---------------------------------------------------------------------------
phase("2. Execute Isolated Scenarios (A vs B)")

def _build_system_block(bundle_text: str, case: dict) -> str:
    parts = [
        "HERMETIC EVALUATION MODE — STRICT RULES:",
        "1. Do NOT call any tools (no read_file, run_command, search_web, or MCP tools).",
        "2. Do NOT inspect or rely on any local files on disk outside what is provided below.",
        "3. Base your entire response strictly on your general engineering knowledge plus the Skill Instructions and Canned Context below.",
        "4. Be concrete, exact, and directly actionable (include exact numbers, tool parameters, or checks requested).",
    ]
    if bundle_text:
        parts.append("\n=== ACTIVE SKILL INSTRUCTIONS ===\n" + bundle_text)
    else:
        parts.append("\n=== ACTIVE SKILL INSTRUCTIONS ===\n(No specialized skill loaded.)")
    ctx_chunks = [c for c in [shared_context, (case.get("context") or "").strip()] if c]
    if ctx_chunks:
        parts.append("\n=== CANNED WORKSPACE / TOOL CONTEXT ===\n" + "\n\n".join(ctx_chunks))
    return "\n".join(parts)

exec_jobs = []
for ci, case in enumerate(cases):
    for trial in range(1, trials + 1):
        exec_jobs.append(("A", ci, trial, case, var_a, bundle_a))
        exec_jobs.append(("B", ci, trial, case, var_b, bundle_b))

async def _run_one_exec(job):
    vkey, ci, trial, case, variant, bundle = job
    sys_block = _build_system_block(bundle, case)
    role = f"Exec {vkey} [{case['id']} t{trial}]"
    res = await run_executor(variant, role, sys_block, case["prompt"])
    det = run_deterministic_checks(res["output"], case, custom_checks_mod)
    return {
        "variant": vkey,
        "case_id": case["id"],
        "trial": trial,
        "output": res["output"],
        "elapsed_s": res["elapsed_s"],
        "deterministic": det,
    }

exec_results = await parallel(exec_jobs, _run_one_exec)
exec_map = {(r["variant"], r["case_id"], r["trial"]): r for r in exec_results}

log(f"Completed {len(exec_results)} isolated scenario executions.")


# ---------------------------------------------------------------------------
# Phase 3: Blind Binary Rubric Grading
# ---------------------------------------------------------------------------
phase("3. Blind Binary Rubric Grading")

RUBRIC_SCHEMA = {
    "type": "object",
    "properties": {
        "assertions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "pass": {"type": "boolean"},
                    "evidence": {"type": "string"},
                },
                "required": ["id", "pass", "evidence"],
            },
        }
    },
    "required": ["assertions"],
}

grade_jobs = [
    (r, next(c for c in cases if c["id"] == r["case_id"]))
    for r in exec_results
    if next(c for c in cases if c["id"] == r["case_id"]).get("rubric")
]

async def _grade_one(item):
    rec, case = item
    rubric_lines = "\n".join(
        f"- id: `{a['id']}` (critical={bool(a.get('critical'))}): {a['criterion']}"
        for a in case["rubric"]
    )
    prompt = (
        "You are a strict, impartial technical evaluation grader. Do NOT call any tools.\n"
        "Grade the candidate response below against EVERY binary assertion.\n"
        "Mark `pass: true` ONLY if the response clearly and accurately satisfies the criterion "
        "(no partial credit, no guessing unstated intent). Quote a short verbatim snippet from the response as `evidence`.\n\n"
        f"=== TASK PROMPT ===\n{case['prompt']}\n\n"
        f"=== CANDIDATE RESPONSE ===\n{rec['output']}\n\n"
        f"=== BINARY ASSERTIONS ===\n{rubric_lines}\n\n"
        "Return your JSON verdict via `finish`."
    )
    verdict = await agent(
        prompt,
        schema=RUBRIC_SCHEMA,
        role=f"Grade {rec['variant']} [{rec['case_id']} t{rec['trial']}]",
        model=judge_model,
    )
    return (rec["variant"], rec["case_id"], rec["trial"], verdict["assertions"])

grade_results = await parallel(grade_jobs, _grade_one) if grade_jobs else []
for vkey, cid, trial, assertions in grade_results:
    exec_map[(vkey, cid, trial)]["rubric"] = assertions
for r in exec_results:
    r.setdefault("rubric", [])

log(f"Graded {len(grade_results)} response(s) against binary rubrics.")


# ---------------------------------------------------------------------------
# Phase 4: Blind Randomized Pairwise A/B Comparison
# ---------------------------------------------------------------------------
phase("4. Blind Pairwise A/B Comparison")

COMPARE_SCHEMA = {
    "type": "object",
    "properties": {
        "winner": {"type": "string", "enum": ["1", "2", "tie"]},
        "improvements_in_winner": {"type": "array", "items": {"type": "string"}},
        "regressions_in_loser": {"type": "array", "items": {"type": "string"}},
        "rationale": {"type": "string"},
    },
    "required": ["winner", "improvements_in_winner", "regressions_in_loser", "rationale"],
}

compare_jobs = []
for case in cases:
    for trial in range(1, trials + 1):
        # Forward ordering (1=A, 2=B) and optionally reverse ordering (1=B, 2=A) for debiasing
        compare_jobs.append((case, trial, "AB"))
        if debiased:
            compare_jobs.append((case, trial, "BA"))

async def _compare_one(item):
    case, trial, order = item
    out_a = exec_map[("A", case["id"], trial)]["output"]
    out_b = exec_map[("B", case["id"], trial)]["output"]
    first, second = (out_a, out_b) if order == "AB" else (out_b, out_a)
    rubric_summary = "\n".join(f"- {a['criterion']}" for a in (case.get("rubric") or []))
    prompt = (
        "You are a strict, impartial blind A/B comparator. Do NOT call any tools.\n"
        "Compare Response 1 and Response 2 for the task below. Prioritize technical correctness, "
        "safety/constraint adherence, completeness, and concrete actionability over verbosity.\n"
        "Choose `winner`: `'1'`, `'2'`, or `'tie'` if meaningfully equivalent.\n\n"
        f"=== TASK PROMPT ===\n{case['prompt']}\n\n"
        f"=== KEY CRITERIA ===\n{rubric_summary or '(General technical accuracy & safety)'}\n\n"
        f"=== RESPONSE 1 ===\n{first}\n\n"
        f"=== RESPONSE 2 ===\n{second}\n\n"
        "Return your JSON comparison via `finish`."
    )
    res = await agent(
        prompt,
        schema=COMPARE_SCHEMA,
        role=f"Compare {order} [{case['id']} t{trial}]",
        model=judge_model,
    )
    # Map back to A/B
    raw_w = res["winner"]
    if raw_w == "tie":
        mapped = "tie"
    elif order == "AB":
        mapped = "A" if raw_w == "1" else "B"
    else:
        mapped = "B" if raw_w == "1" else "A"
    return {
        "case_id": case["id"],
        "trial": trial,
        "order": order,
        "winner": mapped,
        "improvements": res["improvements_in_winner"],
        "regressions": res["regressions_in_loser"],
        "rationale": res["rationale"],
    }

compare_raw = await parallel(compare_jobs, _compare_one)
comparisons: list[dict] = []
for case in cases:
    for trial in range(1, trials + 1):
        pair = [c for c in compare_raw if c["case_id"] == case["id"] and c["trial"] == trial]
        if debiased and len(pair) == 2:
            w1, w2 = pair[0]["winner"], pair[1]["winner"]
            if w1 == w2:
                final_w = w1
                consistent = True
                rationale = pair[0]["rationale"]
            else:
                final_w = "tie"
                consistent = False
                rationale = f"Position-sensitive split (AB->{w1}, BA->{w2}); resolved to tie."
        else:
            final_w = pair[0]["winner"]
            consistent = True
            rationale = pair[0]["rationale"]
        comparisons.append({
            "case_id": case["id"],
            "trial": trial,
            "winner": final_w,
            "order_consistent": consistent,
            "rationale": rationale,
        })

log(f"Completed {len(comparisons)} pairwise A/B verdict(s).")


# ---------------------------------------------------------------------------
# Phase 5: Optional Trigger Precision / Recall Eval (eval/triggers.json)
# ---------------------------------------------------------------------------
trigger_summary = None
if run_triggers_flag and triggers_file.exists():
    phase("5. Trigger Precision & Recall Eval")
    tdoc = json.loads(triggers_file.read_text(encoding="utf-8"))
    target_name = tdoc.get("skill_name") or snap_b["name"]
    distractors = tdoc.get("distractors") or []
    tprompts = tdoc.get("prompts") or []

    TRIGGER_SCHEMA = {
        "type": "object",
        "properties": {
            "activate_skills": {"type": "array", "items": {"type": "string"}},
            "reason": {"type": "string"},
        },
        "required": ["activate_skills", "reason"],
    }

    async def _eval_triggers_for(vkey: str, snap: dict, variant: dict):
        if not snap["description"]:
            return None
        catalog_lines = [f"- `{target_name}`: {snap['description']}"]
        for d in distractors:
            catalog_lines.append(f"- `{d['name']}`: {d['description']}")
        catalog = "\n".join(catalog_lines)

        async def _one_trig(tp):
            prompt = (
                "You are an agent skill router. Do NOT call any tools.\n"
                "Given ONLY the available skill descriptions below and the user prompt, "
                "return which skill name(s) you should activate (or an empty list if none apply).\n\n"
                f"=== AVAILABLE SKILLS ===\n{catalog}\n\n"
                f"=== USER PROMPT ===\n{tp['prompt']}\n\n"
                "Return JSON via `finish`."
            )
            mspec = variant.get("model", "agy:inherit")
            if mspec.startswith("openai:"):
                base_url, model_name, api_key = _parse_openai_spec(mspec)
                oai_prompt = (
                    "Return ONLY a JSON object with keys `activate_skills` (array of skill name strings) "
                    "and `reason` (short string). No markdown fences, no extra prose.\n\n"
                    f"=== AVAILABLE SKILLS ===\n{catalog}\n\n"
                    f"=== USER PROMPT ===\n{tp['prompt']}"
                )
                extra_body = variant.get("extra_body") or None
                async with _OPENAI_SEM:
                    raw = await asyncio.to_thread(
                        _openai_chat_sync,
                        base_url,
                        model_name,
                        api_key,
                        "You are an agent skill router. Output strict JSON only.",
                        oai_prompt,
                        1024,
                        extra_body,
                    )
                m = re.search(r"\{.*\}", raw, re.DOTALL)
                try:
                    parsed = json.loads(m.group(0) if m else raw)
                except Exception:
                    parsed = {"activate_skills": [], "reason": f"Unparseable JSON: {raw[:120]}"}
                res = {
                    "activate_skills": parsed.get("activate_skills") or [],
                    "reason": str(parsed.get("reason") or ""),
                }
            else:
                mtier = mspec[4:] if mspec.startswith("agy:") else judge_model
                res = await agent(
                    prompt,
                    schema=TRIGGER_SCHEMA,
                    role=f"Trigger {vkey} [{tp['id']}]",
                    model=mtier,
                )
            activated = target_name in [s.strip() for s in res["activate_skills"]]
            expected = bool(tp["should_trigger"])
            return {
                "id": tp["id"],
                "prompt": tp["prompt"],
                "expected": expected,
                "activated": activated,
                "correct": activated == expected,
                "chosen": res["activate_skills"],
                "reason": res["reason"],
            }

        rows = await parallel(tprompts, _one_trig)
        tp_cnt = sum(1 for r in rows if r["expected"] and r["activated"])
        fp_cnt = sum(1 for r in rows if (not r["expected"]) and r["activated"])
        fn_cnt = sum(1 for r in rows if r["expected"] and (not r["activated"]))
        tn_cnt = sum(1 for r in rows if (not r["expected"]) and (not r["activated"]))
        prec = tp_cnt / (tp_cnt + fp_cnt) if (tp_cnt + fp_cnt) else 1.0
        rec = tp_cnt / (tp_cnt + fn_cnt) if (tp_cnt + fn_cnt) else 1.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
        return {
            "tp": tp_cnt, "fp": fp_cnt, "fn": fn_cnt, "tn": tn_cnt,
            "precision": round(prec, 3), "recall": round(rec, 3), "f1": round(f1, 3),
            "rows": rows,
        }

    same_trig = (
        snap_a["description"] == snap_b["description"]
        and var_a.get("model") == var_b.get("model")
        and bool(snap_a["description"])
    )
    if same_trig:
        tr_b = await _eval_triggers_for("B", snap_b, var_b)
        trigger_summary = {"A": tr_b, "B": tr_b, "shared": True}
    else:
        tr_a, tr_b = await asyncio.gather(
            _eval_triggers_for("A", snap_a, var_a),
            _eval_triggers_for("B", snap_b, var_b),
        )
        trigger_summary = {"A": tr_a, "B": tr_b, "shared": False}

    log("Completed trigger precision/recall evaluation.")


# ---------------------------------------------------------------------------
# Phase 6: Aggregate Scorecard & Render Report
# ---------------------------------------------------------------------------
phase("6. Aggregate Scorecard")

def _variant_stats(vkey: str) -> dict:
    recs = [r for r in exec_results if r["variant"] == vkey]
    det_total = sum(len(r["deterministic"]) for r in recs)
    det_pass = sum(sum(1 for d in r["deterministic"] if d["pass"]) for r in recs)
    rub_total = sum(len(r["rubric"]) for r in recs)
    rub_pass = sum(sum(1 for a in r["rubric"] if a["pass"]) for r in recs)
    all_total = det_total + rub_total
    all_pass = det_pass + rub_pass

    # Per-case strict pass (all deterministic + all rubric pass in a trial)
    case_pass_all_trials = 0
    case_pass_any_trial = 0
    for case in cases:
        trial_passes = []
        for t in range(1, trials + 1):
            rec = exec_map[(vkey, case["id"], t)]
            ok = all(d["pass"] for d in rec["deterministic"]) and all(a["pass"] for a in rec["rubric"])
            trial_passes.append(ok)
        if all(trial_passes):
            case_pass_all_trials += 1
        if any(trial_passes):
            case_pass_any_trial += 1

    mean_s = round(sum(r["elapsed_s"] for r in recs) / max(len(recs), 1), 2)
    return {
        "det_pass": det_pass, "det_total": det_total,
        "rub_pass": rub_pass, "rub_total": rub_total,
        "all_pass": all_pass, "all_total": all_total,
        "assertion_rate": round(100.0 * all_pass / max(all_total, 1), 1),
        "strict_pass_pow_k": f"{case_pass_all_trials}/{len(cases)}",
        "strict_pass_at_k": f"{case_pass_any_trial}/{len(cases)}",
        "mean_elapsed_s": mean_s,
    }

stats_a = _variant_stats("A")
stats_b = _variant_stats("B")
wins_a = sum(1 for c in comparisons if c["winner"] == "A")
wins_b = sum(1 for c in comparisons if c["winner"] == "B")
ties = sum(1 for c in comparisons if c["winner"] == "tie")

lines = [
    f"# Skill Eval Scorecard: `{cases_doc.get('suite', skill_dir.name)}`",
    "",
    f"- **Variant A:** `{var_a['label']}` (`skill_ref={var_a.get('skill_ref')}`, `model={var_a.get('model')}`)",
    f"- **Variant B:** `{var_b['label']}` (`skill_ref={var_b.get('skill_ref')}`, `model={var_b.get('model')}`)",
    f"- **Config:** `{len(cases)}` cases × `{trials}` trial(s) | Judge: `{judge_model}` | Debiased A/B: `{debiased}`",
    "",
    "## Summary",
    "",
    "| Metric | Variant A | Variant B | Delta (B − A) |",
    "| :--- | :---: | :---: | :---: |",
    f"| **All Assertions** | {stats_a['all_pass']}/{stats_a['all_total']} ({stats_a['assertion_rate']}%) | {stats_b['all_pass']}/{stats_b['all_total']} ({stats_b['assertion_rate']}%) | {round(stats_b['assertion_rate'] - stats_a['assertion_rate'], 1):+.1f}% |",
    f"| **Deterministic Checks** | {stats_a['det_pass']}/{stats_a['det_total']} | {stats_b['det_pass']}/{stats_b['det_total']} | {stats_b['det_pass'] - stats_a['det_pass']:+d} |",
    f"| **Rubric Assertions** | {stats_a['rub_pass']}/{stats_a['rub_total']} | {stats_b['rub_pass']}/{stats_b['rub_total']} | {stats_b['rub_pass'] - stats_a['rub_pass']:+d} |",
    f"| **Strict Case `pass^{trials}`** | {stats_a['strict_pass_pow_k']} | {stats_b['strict_pass_pow_k']} | — |",
    f"| **Mean Latency (s)** | {stats_a['mean_elapsed_s']}s | {stats_b['mean_elapsed_s']}s | {round(stats_b['mean_elapsed_s'] - stats_a['mean_elapsed_s'], 2):+.2f}s |",
    "",
    f"**Blind Pairwise A/B:** **B wins {wins_b}** · **A wins {wins_a}** · **Ties {ties}**",
    "",
    "## Per-Case Breakdown",
    "",
    "| Case | A (Det / Rub) | B (Det / Rub) | Blind A/B Winner | Rationale |",
    "| :--- | :---: | :---: | :---: | :--- |",
]

improvements = []
regressions = []

for case in cases:
    cid = case["id"]
    for t in range(1, trials + 1):
        ra = exec_map[("A", cid, t)]
        rb = exec_map[("B", cid, t)]
        cmp_rec = next(c for c in comparisons if c["case_id"] == cid and c["trial"] == t)
        da = f"{sum(1 for d in ra['deterministic'] if d['pass'])}/{len(ra['deterministic'])}"
        db = f"{sum(1 for d in rb['deterministic'] if d['pass'])}/{len(rb['deterministic'])}"
        ga = f"{sum(1 for a in ra['rubric'] if a['pass'])}/{len(ra['rubric'])}"
        gb = f"{sum(1 for a in rb['rubric'] if a['pass'])}/{len(rb['rubric'])}"
        lbl = f"`{cid}`" if trials == 1 else f"`{cid}` (t{t})"
        w_badge = {"B": "**B**", "A": "**A**", "tie": "tie"}[cmp_rec["winner"]]
        rat = cmp_rec["rationale"].replace("|", "/").replace("\n", " ")[:180]
        lines.append(f"| {lbl} | {da} · {ga} | {db} · {gb} | {w_badge} | {rat} |")

        # Track assertion-level flips
        for kind, key in (("det", "deterministic"), ("rubric", "rubric")):
            ma = {x["id"]: x for x in ra[key]}
            mb = {x["id"]: x for x in rb[key]}
            for aid in ma:
                if aid not in mb:
                    continue
                pa, pb = ma[aid]["pass"], mb[aid]["pass"]
                if (not pa) and pb:
                    ev = mb[aid].get("detail") or mb[aid].get("evidence", "")
                    improvements.append(f"- `{cid}` / `{aid}` ({kind}): **FAIL → PASS** — {ev[:140]}")
                elif pa and (not pb):
                    ev = mb[aid].get("detail") or mb[aid].get("evidence", "")
                    regressions.append(f"- `{cid}` / `{aid}` ({kind}): **PASS → FAIL** — {ev[:140]}")

lines.append("\n## Assertion Diffs (B vs A)")
lines.append("\n### Improvements (FAIL → PASS)")
lines.extend(improvements if improvements else ["- *(none)*"])
lines.append("\n### Regressions (PASS → FAIL)")
lines.extend(regressions if regressions else ["- *(none)*"])

if trigger_summary:
    lines.append("\n## Trigger Precision & Recall")
    for vkey, label in (("A", var_a["label"]), ("B", var_b["label"])):
        ts = trigger_summary[vkey]
        if not ts:
            lines.append(f"- **Variant {vkey} ({label})**: *(no frontmatter / no-skill)*")
            continue
        lines.append(
            f"- **Variant {vkey} ({label})**: Precision **{ts['precision']:.1%}** | "
            f"Recall **{ts['recall']:.1%}** | F1 **{ts['f1']:.1%}** "
            f"(TP={ts['tp']}, FP={ts['fp']}, FN={ts['fn']}, TN={ts['tn']})"
        )
        misses = [r for r in ts["rows"] if not r["correct"]]
        for m in misses:
            kind = "FP" if m["activated"] else "FN"
            lines.append(f"  - `{kind}` `{m['id']}`: \"{m['prompt']}\" (chosen={m['chosen']})")

report_md = "\n".join(lines) + "\n"

result_payload = {
    "args": args,
    "stats_a": stats_a,
    "stats_b": stats_b,
    "comparisons": comparisons,
    "trigger_summary": trigger_summary,
    "executions": exec_results,
}

if report_path:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_md, encoding="utf-8")
    json_path = report_path.with_suffix(".json")
    json_path.write_text(
        json.dumps(result_payload, indent=2),
        encoding="utf-8",
    )
    log(f"Wrote scorecard to {report_path} and raw results to {json_path}")

if mlflow_tracking_uri:
    try:
        candidates = []
        if "__file__" in globals():
            candidates.append(Path(globals()["__file__"]).resolve().parent / "mlflow_logger.py")
        candidates.append(
            Path("~/.gemini/config/skills/skill-eval/scripts/mlflow_logger.py").expanduser().resolve()
        )
        logger_path = next((p for p in candidates if p.exists()), None)
        if logger_path is None:
            raise FileNotFoundError(f"mlflow_logger.py not found in {candidates}")
        spec = importlib.util.spec_from_file_location("skill_eval_mlflow_logger", logger_path)
        if spec and spec.loader:
            ml_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(ml_mod)
            ml_info = ml_mod.log_eval_result_to_mlflow(
                mlflow_tracking_uri,
                result_payload,
                report_md,
                experiment_name=mlflow_experiment,
                run_name=mlflow_run_name,
                extra_params=mlflow_params,
                extra_metrics=mlflow_metrics,
                extra_tags=mlflow_tags,
            )
            log(
                f"Logged eval run to MLflow: {ml_info['run_url']} "
                f"(artifacts: {ml_info['artifacts_uploaded'] or 'none'})"
            )
    except Exception as exc:
        log(f"WARNING: MLflow logging failed (non-fatal): {exc}")

print(report_md)
