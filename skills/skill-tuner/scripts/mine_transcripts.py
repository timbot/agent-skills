#!/usr/bin/env python3
"""
mine_transcripts.py — Discover and extract high-signal forensic digests from
Antigravity conversation transcripts (~/.gemini/antigravity/brain/*/.system_generated/logs/).

Zero third-party dependencies (Python 3 stdlib only).

Subcommands:
  find    Search conversations by skill name, tool name, keyword regex, or date.
  digest  Generate a compact forensic digest of a conversation (metadata, checkpoints,
          user turns, tool errors, retry clusters, and correction candidates).
  step    Inspect exact untruncated step(s) from transcript_full.jsonl around a step_index.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

BRAIN_DIR = Path(os.path.expanduser("~/.gemini/antigravity/brain"))

# Heuristic patterns for user turns that often indicate corrections, friction, or rules.
CORRECTION_PATTERNS = [
    r"\bno[,\s!.]",
    r"\bwait\b",
    r"\bactually\b",
    r"\bwrong\b",
    r"\bforgot\b",
    r"\bmissed\b",
    r"\bwhy did\b",
    r"\bwhy is\b",
    r"\bdon'?t\b",
    r"\bdo not\b",
    r"\bnever\b",
    r"\balways\b",
    r"\bshould have\b",
    r"\binstead\b",
    r"\bnext time\b",
    r"\bremember\b",
    r"\btoo (thick|thin|deep|shallow|fast|slow|tight|loose|high|low|big|small)\b",
    r"\b(crash|crashed|stall|stalled|alarm|broke|broken|collide|collision|gouge|rub|chatter|slip|slipped)\b",
    r"\b(fix|redo|revert|undo|stop|halt|cancel|abort)\b",
    r"\bthat'?s not\b",
    r"\bnot what i\b",
]
CORRECTION_RE = re.compile("|".join(CORRECTION_PATTERNS), re.IGNORECASE)

USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
SKILL_PATH_RE = re.compile(r"skills/([^/\"'\s]+)/SKILL\.md")


def clean_user_content(raw: str) -> str:
    """Extract clean text from <USER_REQUEST>...</USER_REQUEST> if present."""
    if not raw:
        return ""
    m = USER_REQ_RE.search(raw)
    if m:
        return m.group(1).strip()
    # Strip trailing metadata blocks if no <USER_REQUEST> wrapper
    text = re.split(r"<ADDITIONAL_METADATA>|<USER_SETTINGS_CHANGE>", raw, maxsplit=1)[0]
    return text.strip()


def unquote_arg(val: Any) -> Any:
    """Antigravity logs often JSON-encode string args inside tool_calls; unwrap cleanly."""
    if isinstance(val, str) and len(val) >= 2:
        if (val[0] == '"' and val[-1] == '"') or (val[0] in "[{" and val[-1] in "]}"):
            try:
                return json.loads(val)
            except Exception:
                return val
    return val


def parse_tool_calls(obj: dict[str, Any]) -> list[dict[str, Any]]:
    tc = obj.get("tool_calls")
    if not tc:
        return []
    if isinstance(tc, str):
        try:
            tc = json.loads(tc)
        except Exception:
            return []
    if not isinstance(tc, list):
        return []
    out = []
    for call in tc:
        if not isinstance(call, dict):
            continue
        name = call.get("name", "")
        raw_args = call.get("args") or {}
        if isinstance(raw_args, dict):
            args = {k: unquote_arg(v) for k, v in raw_args.items()}
        else:
            args = {"_raw": raw_args}
        out.append({"name": name, "args": args})
    return out


def extract_tool_label(call: dict[str, Any]) -> str:
    """Return a concise tool identifier, expanding call_mcp_tool to server:tool."""
    name = call["name"]
    args = call["args"]
    if name == "call_mcp_tool":
        srv = args.get("ServerName", "?")
        tool = args.get("ToolName", "?")
        return f"mcp:{srv}:{tool}"
    if name == "read_resource":
        return f"resource:{args.get('Uri', '?')}"
    return name


def compact_args(call: dict[str, Any], max_len: int = 140) -> str:
    name = call["name"]
    args = call["args"]
    if name == "read_file":
        p = str(args.get("Path", ""))
        sl, el = args.get("StartLine"), args.get("EndLine")
        rng = f":{sl}-{el}" if sl or el else ""
        return f"{p}{rng}"
    if name == "run_command":
        summary = args.get("toolSummary")
        cmd = str(args.get("CommandLine", "")).replace("\n", " ")
        s = f"[{summary}] {cmd}" if summary else cmd
        return s[:max_len] + ("..." if len(s) > max_len else "")
    if name == "call_mcp_tool":
        a = args.get("Arguments", {})
        s = json.dumps(a, ensure_ascii=False) if not isinstance(a, str) else a
        return s[:max_len] + ("..." if len(s) > max_len else "")
    s = json.dumps(args, ensure_ascii=False)
    return s[:max_len] + ("..." if len(s) > max_len else "")


def iter_jsonl(path: Path):
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line_no, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                yield line_no, json.loads(line)
            except json.JSONDecodeError:
                continue


def transcript_paths(conv_id: str) -> tuple[Path, Path]:
    log_dir = BRAIN_DIR / conv_id / ".system_generated" / "logs"
    return log_dir / "transcript.jsonl", log_dir / "transcript_full.jsonl"


def is_error_step(obj: dict[str, Any]) -> tuple[bool, str]:
    """Detect whether a GENERIC tool result step represents an error."""
    if obj.get("type") != "GENERIC":
        return False, ""
    if obj.get("error"):
        return True, str(obj.get("error"))
    content = obj.get("content") or ""
    if not isinstance(content, str):
        return False, ""
    # Check common Antigravity / shell / MCP error signatures
    if "Encountered error in step execution:" in content:
        return True, content
    if re.search(r"Command exited with code [1-9]\d*", content):
        return True, content
    if re.search(r'"isError"\s*:\s*true', content):
        return True, content
    if re.search(r"(?m)^(Error|Traceback \(most recent call last\)|FATAL|panic:)", content):
        return True, content
    return False, ""


def scan_conversation_summary(tpath: Path) -> dict[str, Any]:
    conv_id = tpath.parent.parent.parent.name
    size_bytes = tpath.stat().st_size
    mtime = datetime.fromtimestamp(tpath.stat().st_mtime).isoformat(timespec="seconds")

    first_user = ""
    first_ts = ""
    last_ts = ""
    user_turns = 0
    checkpoints = 0
    errors = 0
    skills_read: list[str] = []
    skills_seen: set[str] = set()
    tools: Counter[str] = Counter()
    has_user_request_tag = False
    searchable_chunks: list[str] = []

    for _, obj in iter_jsonl(tpath):
        ts = obj.get("created_at", "")
        if ts:
            if not first_ts:
                first_ts = ts
            last_ts = ts
        t = obj.get("type")
        if t == "USER_INPUT":
            user_turns += 1
            raw = obj.get("content") or ""
            if "<USER_REQUEST>" in raw:
                has_user_request_tag = True
            cleaned = clean_user_content(raw)
            if not first_user and cleaned:
                first_user = cleaned.replace("\n", " ")[:180]
            searchable_chunks.append(cleaned)
        elif t == "CHECKPOINT":
            checkpoints += 1
            searchable_chunks.append(obj.get("content") or "")
        elif t == "PLANNER_RESPONSE":
            for call in parse_tool_calls(obj):
                label = extract_tool_label(call)
                tools[label] += 1
                if call["name"] == "read_file":
                    p = str(call["args"].get("Path", ""))
                    m = SKILL_PATH_RE.search(p)
                    if m:
                        sname = m.group(1)
                        if sname not in skills_seen:
                            skills_seen.add(sname)
                            skills_read.append(sname)
        elif t == "GENERIC":
            err, _ = is_error_step(obj)
            if err:
                errors += 1

    return {
        "conversation_id": conv_id,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "mtime": mtime,
        "size_mb": round(size_bytes / (1024 * 1024), 2),
        "user_turns": user_turns,
        "checkpoints": checkpoints,
        "errors": errors,
        "is_top_level": has_user_request_tag,
        "skills_read": skills_read,
        "top_tools": tools.most_common(8),
        "all_tools": set(tools.keys()),
        "first_user": first_user,
        "_searchable": "\n".join(searchable_chunks),
    }


def cmd_find(args: argparse.Namespace) -> int:
    pattern = str(BRAIN_DIR / "*" / ".system_generated" / "logs" / "transcript.jsonl")
    files = sorted(
        (Path(p) for p in glob.glob(pattern)),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    skill_filter = args.skill.lower() if args.skill else None
    tool_filter = args.tool.lower() if args.tool else None
    query_re = re.compile(args.query, re.IGNORECASE) if args.query else None
    since_str = args.since or ""

    current_conv = os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "")
    matches: list[dict[str, Any]] = []
    for f in files:
        if not args.include_self and current_conv and f.parent.parent.parent.name == current_conv:
            continue
        if since_str:
            mtime_date = datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d")
            if mtime_date < since_str:
                continue
        info = scan_conversation_summary(f)
        if not args.include_subagents and not info["is_top_level"]:
            continue
        if skill_filter:
            in_read = any(skill_filter in s.lower() for s in info["skills_read"])
            in_text = skill_filter in info["_searchable"].lower()
            if args.missed_only:
                if in_read or not in_text:
                    continue
            else:
                if not in_read and not in_text:
                    continue
        if tool_filter:
            if not any(tool_filter in t.lower() for t in info["all_tools"]):
                continue
        if query_re:
            if not query_re.search(info["_searchable"]):
                continue
        if info["user_turns"] < args.min_turns:
            continue

        # Strip internal fields before output
        out_item = {k: v for k, v in info.items() if k not in ("_searchable", "all_tools")}
        matches.append(out_item)
        if len(matches) >= args.limit:
            break

    if args.json:
        print(json.dumps(matches, indent=2))
        return 0

    if not matches:
        print("No matching conversations found.")
        return 0

    print(f"Found {len(matches)} conversation(s):\n")
    for m in matches:
        skills = ", ".join(m["skills_read"]) or "(none)"
        span = f"{m['first_ts'][:10]}..{m['last_ts'][:10]}" if m["first_ts"] else m["mtime"][:10]
        print(
            f"- **{m['conversation_id']}** | {span} | {m['size_mb']} MB | "
            f"{m['user_turns']} user turns | {m['checkpoints']} checkpoints | {m['errors']} errors"
        )
        print(f"  Skills read: {skills}")
        print(f"  First prompt: {m['first_user']}")
    return 0


def load_full_step_map(full_path: Path, target_steps: set[int]) -> dict[int, dict[str, Any]]:
    """Read only the requested step_index entries from transcript_full.jsonl."""
    if not full_path.exists() or not target_steps:
        return {}
    found: dict[int, dict[str, Any]] = {}
    for _, obj in iter_jsonl(full_path):
        idx = obj.get("step_index")
        if idx in target_steps:
            found[idx] = obj
            if len(found) == len(target_steps):
                break
    return found


def cmd_digest(args: argparse.Namespace) -> int:
    compact_path, full_path = transcript_paths(args.conversation_id)
    if not compact_path.exists():
        print(f"Error: transcript not found at {compact_path}", file=sys.stderr)
        return 1

    from_step = args.from_step
    to_step = args.to_step

    steps: list[dict[str, Any]] = []
    for _, obj in iter_jsonl(compact_path):
        idx = obj.get("step_index", -1)
        if from_step is not None and idx < from_step:
            continue
        if to_step is not None and idx > to_step:
            continue
        steps.append(obj)

    if not steps:
        print("No steps in specified range.")
        return 0

    # Collect stats & artifacts
    first_ts = next((s.get("created_at", "") for s in steps if s.get("created_at")), "")
    last_ts = next((s.get("created_at", "") for s in reversed(steps) if s.get("created_at")), "")
    skills_loaded: list[tuple[int, str]] = []
    tools_counter: Counter[str] = Counter()
    user_turns: list[dict[str, Any]] = []
    checkpoint_indices: list[int] = []
    error_events: list[dict[str, Any]] = []
    retry_clusters: list[dict[str, Any]] = []

    # Track recent planner calls to associate with GENERIC errors and detect sequential retry clusters
    last_planner_calls: list[dict[str, Any]] = []
    last_planner_step = -1
    run_tool = ""
    run_turns = 0
    run_calls = 0
    run_start_step = -1
    run_last_step = -1

    def flush_retry_run():
        nonlocal run_tool, run_turns, run_calls, run_start_step, run_last_step
        if run_tool and run_turns >= args.retry_threshold:
            # Skip noisy read-only/UI tools unless very high turn count
            if run_tool not in ("read_file", "update_focus", "update_steps") or run_turns >= 6:
                retry_clusters.append(
                    {
                        "tool": run_tool,
                        "turns": run_turns,
                        "calls": run_calls,
                        "from_step": run_start_step,
                        "to_step": run_last_step,
                    }
                )
        run_tool = ""
        run_turns = 0
        run_calls = 0
        run_start_step = -1
        run_last_step = -1

    for obj in steps:
        idx = obj.get("step_index", -1)
        t = obj.get("type")
        ts = (obj.get("created_at") or "")[:19]

        if t == "USER_INPUT":
            flush_retry_run()
            cleaned = clean_user_content(obj.get("content") or "")
            media = obj.get("media") or []
            is_corr = bool(CORRECTION_RE.search(cleaned))
            user_turns.append(
                {
                    "step": idx,
                    "ts": ts,
                    "text": cleaned,
                    "media_count": len(media) if isinstance(media, list) else (1 if media else 0),
                    "flagged_correction": is_corr,
                }
            )

        elif t == "CHECKPOINT":
            flush_retry_run()
            checkpoint_indices.append(idx)

        elif t == "PLANNER_RESPONSE":
            calls = parse_tool_calls(obj)
            if calls:
                last_planner_calls = calls
                last_planner_step = idx
                turn_labels: Counter[str] = Counter()
                for c in calls:
                    label = extract_tool_label(c)
                    tools_counter[label] += 1
                    if label not in ("update_focus", "update_steps"):
                        turn_labels[label] += 1
                    if c["name"] == "read_file":
                        p = str(c["args"].get("Path", ""))
                        if "SKILL.md" in p:
                            skills_loaded.append((idx, p))
                if len(turn_labels) == 1:
                    only_label, cnt = next(iter(turn_labels.items()))
                    if only_label == run_tool:
                        run_turns += 1
                        run_calls += cnt
                        run_last_step = idx
                    else:
                        flush_retry_run()
                        run_tool = only_label
                        run_turns = 1
                        run_calls = cnt
                        run_start_step = idx
                        run_last_step = idx
                else:
                    flush_retry_run()

        elif t == "GENERIC":
            is_err, err_text = is_error_step(obj)
            if is_err:
                # Extract first meaningful error lines
                lines = [
                    ln.strip()
                    for ln in err_text.splitlines()
                    if ln.strip()
                    and not ln.startswith("Created At:")
                    and not ln.startswith("Completed At:")
                ]
                snippet = " | ".join(lines[:3])[:260]
                call_desc = ", ".join(
                    f"{extract_tool_label(c)}({compact_args(c, 80)})"
                    for c in last_planner_calls[:3]
                )
                error_events.append(
                    {
                        "step": idx,
                        "planner_step": last_planner_step,
                        "ts": ts,
                        "calls": call_desc,
                        "snippet": snippet,
                    }
                )

    flush_retry_run()

    # Load full checkpoint text from transcript_full.jsonl if available
    full_checkpoints = load_full_step_map(full_path, set(checkpoint_indices))

    sections = set(args.sections.split(",")) if args.sections != "all" else {
        "summary",
        "checkpoints",
        "user-turns",
        "errors",
        "retries",
    }

    size_mb = round(compact_path.stat().st_size / (1024 * 1024), 2)
    print(f"# Transcript Digest: `{args.conversation_id}`")
    print(f"- **File**: `{compact_path}` ({size_mb} MB)")
    print(f"- **Time span**: {first_ts} → {last_ts}")
    print(
        f"- **Counts**: {len(steps)} steps | {len(user_turns)} user turns "
        f"({sum(1 for u in user_turns if u['flagged_correction'])} flagged friction/correction) | "
        f"{len(checkpoint_indices)} checkpoints | {len(error_events)} tool errors | "
        f"{len(retry_clusters)} retry clusters"
    )

    if "summary" in sections:
        print("\n## Skills Loaded")
        if skills_loaded:
            for sidx, spath in skills_loaded:
                print(f"- `[step {sidx}]` `{spath}`")
        else:
            print("- *(none)*")

        print("\n## Top Tools Called")
        for tool, cnt in tools_counter.most_common(15):
            print(f"- `{tool}`: {cnt}")

    if "checkpoints" in sections and checkpoint_indices:
        print(f"\n## Compaction Checkpoints ({len(checkpoint_indices)})")
        for cidx in checkpoint_indices:
            cobj = full_checkpoints.get(cidx) or next(
                (s for s in steps if s.get("step_index") == cidx), {}
            )
            text = (cobj.get("content") or "").strip()
            if len(text) > args.checkpoint_chars:
                text = text[: args.checkpoint_chars] + "\n...[truncated; inspect with `step` subcommand]"
            print(f"\n### Checkpoint `[step {cidx}]` ({(cobj.get('created_at') or '')[:19]})")
            print(text)

    if "user-turns" in sections:
        print(f"\n## User Turns ({len(user_turns)})")
        for u in user_turns:
            flags = []
            if u["flagged_correction"]:
                flags.append("FRICTION/CORRECTION")
            if u["media_count"]:
                flags.append(f"{u['media_count']} media")
            flag_str = f" [{' | '.join(flags)}]" if flags else ""
            txt = u["text"].replace("\n", " ").strip()
            if len(txt) > args.turn_chars:
                txt = txt[: args.turn_chars] + "..."
            print(f"- `[step {u['step']}]` ({u['ts']}){flag_str}: {txt}")

    if "errors" in sections:
        print(f"\n## Tool Errors ({len(error_events)})")
        if not error_events:
            print("- *(none detected)*")
        else:
            shown = error_events[: args.max_errors]
            for e in shown:
                print(
                    f"- `[step {e['step']}]` (from planner `[step {e['planner_step']}]`, {e['ts']}): "
                    f"{e['calls']}\n  -> `{e['snippet']}`"
                )
            if len(error_events) > args.max_errors:
                print(
                    f"- *... {len(error_events) - args.max_errors} more errors omitted "
                    f"(use `--max-errors` or `--from-step`/`--to-step`)*"
                )

    if "retries" in sections:
        print(f"\n## Tool Retry / Thrashing Clusters (>= {args.retry_threshold} consecutive turns)")
        if not retry_clusters:
            print("- *(none detected)*")
        else:
            # Sort longest turn streaks first
            sorted_clusters = sorted(retry_clusters, key=lambda r: (-r["turns"], r["from_step"]))
            shown = sorted_clusters[: args.max_retries]
            for r in shown:
                print(
                    f"- `{r['tool']}` × {r['turns']} consecutive turns ({r['calls']} calls, "
                    f"`step {r['from_step']}..{r['to_step']}`)"
                )
            if len(sorted_clusters) > args.max_retries:
                print(f"- *... {len(sorted_clusters) - args.max_retries} more clusters omitted (use `--max-retries`)*")

    return 0


def cmd_step(args: argparse.Namespace) -> int:
    compact_path, full_path = transcript_paths(args.conversation_id)
    src = full_path if (full_path.exists() and not args.compact) else compact_path
    if not src.exists():
        print(f"Error: transcript not found at {src}", file=sys.stderr)
        return 1

    lo = args.step_index - args.window
    hi = args.step_index + args.window
    cap = args.max_chars

    found = 0
    for _, obj in iter_jsonl(src):
        idx = obj.get("step_index", -1)
        if idx < lo:
            continue
        if idx > hi:
            break
        found += 1
        t = obj.get("type")
        ts = (obj.get("created_at") or "")[:19]
        marker = " <<<" if idx == args.step_index else ""
        print(f"\n=== [step {idx}] {t} ({ts}){marker} ===")

        if t == "USER_INPUT":
            txt = clean_user_content(obj.get("content") or "")
            print(txt[:cap] + ("...[truncated]" if len(txt) > cap else ""))
            if obj.get("media"):
                print(f"[media]: {json.dumps(obj['media'])[:300]}")
        elif t == "PLANNER_RESPONSE":
            if obj.get("thinking"):
                th = str(obj["thinking"])
                print("[thinking]:", th[: cap // 2] + ("..." if len(th) > cap // 2 else ""))
            calls = parse_tool_calls(obj)
            if calls:
                print("[tool_calls]:")
                for c in calls:
                    print(f"  - {extract_tool_label(c)}: {compact_args(c, cap // 2)}")
            if obj.get("content"):
                c = str(obj["content"])
                print("[response]:", c[:cap] + ("...[truncated]" if len(c) > cap else ""))
        else:
            if obj.get("error"):
                print("[error]:", str(obj["error"])[:cap])
            c = str(obj.get("content") or "")
            print(c[:cap] + ("...[truncated]" if len(c) > cap else ""))

    if not found:
        print(f"No steps found in [{lo}, {hi}].")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Discover and extract forensic digests from Antigravity transcripts."
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_find = sub.add_parser("find", help="Search conversations by skill, tool, query, or date.")
    p_find.add_argument("--skill", help="Skill name (matches skills/<name>/SKILL.md or mentions).")
    p_find.add_argument(
        "--missed-only",
        action="store_true",
        help="With --skill, only show conversations that mention the skill/topic without reading its SKILL.md.",
    )
    p_find.add_argument("--tool", help="Substring match against called tool / MCP server names.")
    p_find.add_argument("--query", help="Regex search over user turns and compaction checkpoints.")
    p_find.add_argument("--since", help="Only include transcripts modified on/after YYYY-MM-DD.")
    p_find.add_argument("--min-turns", type=int, default=1, help="Minimum user turns (default: 1).")
    p_find.add_argument(
        "--include-subagents",
        action="store_true",
        help="Include child/subagent transcripts without <USER_REQUEST>.",
    )
    p_find.add_argument(
        "--include-self",
        action="store_true",
        help="Include the current ANTIGRAVITY_CONVERSATION_ID in results.",
    )
    p_find.add_argument("--limit", type=int, default=20, help="Max results (default: 20).")
    p_find.add_argument("--json", action="store_true", help="Output JSON instead of Markdown.")
    p_find.set_defaults(func=cmd_find)

    p_dig = sub.add_parser("digest", help="Produce a compact forensic digest of a conversation.")
    p_dig.add_argument("conversation_id", help="Conversation UUID.")
    p_dig.add_argument(
        "--sections",
        default="all",
        help="Comma-separated: summary,checkpoints,user-turns,errors,retries (default: all).",
    )
    p_dig.add_argument("--from-step", type=int, default=None, help="Start step_index (inclusive).")
    p_dig.add_argument("--to-step", type=int, default=None, help="End step_index (inclusive).")
    p_dig.add_argument("--retry-threshold", type=int, default=3, help="Consecutive turns to flag (default: 3).")
    p_dig.add_argument("--max-retries", type=int, default=25, help="Max retry clusters to print (default: 25).")
    p_dig.add_argument("--max-errors", type=int, default=40, help="Max error entries to print (default: 40).")
    p_dig.add_argument("--turn-chars", type=int, default=240, help="Max chars per user turn (default: 240).")
    p_dig.add_argument("--checkpoint-chars", type=int, default=2000, help="Max chars per checkpoint (default: 2000).")
    p_dig.set_defaults(func=cmd_digest)

    p_step = sub.add_parser("step", help="Inspect untruncated step(s) around a step_index.")
    p_step.add_argument("conversation_id", help="Conversation UUID.")
    p_step.add_argument("step_index", type=int, help="Target step_index.")
    p_step.add_argument("--window", type=int, default=2, help="Steps before and after to show (default: 2).")
    p_step.add_argument("--max-chars", type=int, default=3000, help="Max chars per field (default: 3000).")
    p_step.add_argument("--compact", action="store_true", help="Read transcript.jsonl instead of transcript_full.jsonl.")
    p_step.set_defaults(func=cmd_step)

    return p


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
