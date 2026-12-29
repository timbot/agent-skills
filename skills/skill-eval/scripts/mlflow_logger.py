#!/usr/bin/env python3
"""
mlflow_logger.py — Zero-dependency MLflow REST & artifact-proxy logger for skill-eval.

Uses only Python 3 standard library (`urllib.request`, `json`, `argparse`, `pathlib`)
so skill-eval remains 100% hermetic without requiring `pip install mlflow`.

Works both:
  1. Imported by `run_eval_workflow.py` when `mlflow_tracking_uri` (or
     `MLFLOW_TRACKING_URI` env var) is configured.
  2. Run standalone from the CLI to backfill existing `skill-eval` `.json` + `.md`
     scorecards into an MLflow server (with `--serve-artifacts` enabled):

     python3 mlflow_logger.py \\
       --tracking-uri http://localhost:5000 \\
       --experiment skill-eval/my-skill \\
       path/to/eval_report.json
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Low-level MLflow REST client (stdlib urllib only)
# ---------------------------------------------------------------------------

class MlflowRestClient:
    """Minimal MLflow 2.x/3.x REST + `--serve-artifacts` client using stdlib urllib."""

    def __init__(self, tracking_uri: str, timeout: int = 30):
        self.base_url = tracking_uri.rstrip("/")
        self.timeout = timeout
        self.auth_header = self._build_auth_header()

    @staticmethod
    def _build_auth_header() -> str | None:
        token = os.environ.get("MLFLOW_TRACKING_TOKEN", "").strip()
        if token:
            return f"Bearer {token}"
        user = os.environ.get("MLFLOW_TRACKING_USERNAME", "").strip()
        pw = os.environ.get("MLFLOW_TRACKING_PASSWORD", "").strip()
        if user and pw:
            raw = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
            return f"Basic {raw}"
        return None

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        raw_bytes: bytes | None = None,
        content_type: str = "application/json",
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers: dict[str, str] = {}
        if self.auth_header:
            headers["Authorization"] = self.auth_header

        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif raw_bytes is not None:
            data = raw_bytes
            headers["Content-Type"] = content_type

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace").strip()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"MLflow HTTP {exc.code} on {method} {path}: {err_body[:400]}"
            ) from exc

    def get_or_create_experiment(self, name: str) -> str:
        qs = urllib.parse.urlencode({"experiment_name": name})
        try:
            res = self._request("GET", f"/api/2.0/mlflow/experiments/get-by-name?{qs}")
            exp = res.get("experiment") or {}
            if exp.get("lifecycle_stage") == "deleted":
                self._request(
                    "POST",
                    "/api/2.0/mlflow/experiments/restore",
                    {"experiment_id": exp["experiment_id"]},
                )
            return str(exp["experiment_id"])
        except RuntimeError as exc:
            if "RESOURCE_DOES_NOT_EXIST" not in str(exc) and "HTTP 404" not in str(exc):
                raise
        res = self._request("POST", "/api/2.0/mlflow/experiments/create", {"name": name})
        return str(res["experiment_id"])

    def create_run(
        self,
        experiment_id: str,
        run_name: str,
        tags: dict[str, str] | None = None,
        start_time_ms: int | None = None,
    ) -> tuple[str, str]:
        ts = start_time_ms if start_time_ms is not None else int(time.time() * 1000)
        tag_list = [{"key": "mlflow.runName", "value": run_name[:250]}]
        for k, v in (tags or {}).items():
            if v is None:
                continue
            tag_list.append({"key": str(k)[:250], "value": str(v)[:5000]})
        res = self._request(
            "POST",
            "/api/2.0/mlflow/runs/create",
            {
                "experiment_id": str(experiment_id),
                "run_name": run_name[:250],
                "start_time": ts,
                "tags": tag_list,
            },
        )
        info = res["run"]["info"]
        return str(info["run_id"]), str(info.get("artifact_uri", ""))

    def log_batch(
        self,
        run_id: str,
        params: dict[str, Any] | None = None,
        metrics: dict[str, float] | None = None,
        tags: dict[str, Any] | None = None,
        timestamp_ms: int | None = None,
    ) -> None:
        ts = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)

        p_items = [
            {"key": _sanitize_key(k), "value": str(v)[:500]}
            for k, v in (params or {}).items()
            if v is not None and str(v) != ""
        ]
        m_items = []
        for k, v in (metrics or {}).items():
            if v is None:
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv != fv or fv in (float("inf"), float("-inf")):
                continue
            m_items.append({"key": _sanitize_key(k), "value": fv, "timestamp": ts, "step": 0})
        t_items = [
            {"key": str(k)[:250], "value": str(v)[:5000]}
            for k, v in (tags or {}).items()
            if v is not None
        ]

        # MLflow log-batch limits: <=100 params, <=1000 metrics, <=100 tags per call
        for i in range(0, max(len(p_items), len(m_items), len(t_items), 1), 90):
            batch: dict[str, Any] = {"run_id": run_id}
            if p_items[i : i + 90]:
                batch["params"] = p_items[i : i + 90]
            if m_items[i : i + 90]:
                batch["metrics"] = m_items[i : i + 90]
            if t_items[i : i + 90]:
                batch["tags"] = t_items[i : i + 90]
            if len(batch) > 1:
                self._request("POST", "/api/2.0/mlflow/runs/log-batch", batch)

    def upload_artifact_bytes(
        self,
        artifact_uri: str,
        rel_path: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> bool:
        """Upload artifact via MLflow's `--serve-artifacts` HTTP proxy."""
        if not artifact_uri.startswith("mlflow-artifacts:/"):
            return False
        prefix = artifact_uri[len("mlflow-artifacts:/") :].strip("/")
        clean_rel = rel_path.lstrip("/")
        quoted = urllib.parse.quote(f"{prefix}/{clean_rel}", safe="/")
        self._request(
            "PUT",
            f"/api/2.0/mlflow-artifacts/artifacts/{quoted}",
            raw_bytes=data,
            content_type=content_type,
        )
        return True

    def finish_run(self, run_id: str, status: str = "FINISHED", end_time_ms: int | None = None) -> None:
        ts = end_time_ms if end_time_ms is not None else int(time.time() * 1000)
        self._request(
            "POST",
            "/api/2.0/mlflow/runs/update",
            {"run_id": run_id, "status": status, "end_time": ts},
        )


def _sanitize_key(key: str) -> str:
    """Keep MLflow param/metric keys strictly within allowed character set."""
    cleaned = re.sub(r"[^a-zA-Z0-9_\-./ ]+", "_", str(key).strip())
    return cleaned[:250] or "unnamed"


def _parse_ratio(frac: str) -> tuple[int, int, float]:
    """Parse '5/6' into (5, 6, 83.333)."""
    if isinstance(frac, str) and "/" in frac:
        a, b = frac.split("/", 1)
        num, den = int(a.strip()), int(b.strip())
        return num, den, (100.0 * num / den) if den else 0.0
    return 0, 0, 0.0


def _parse_model_fields(model_spec: str) -> dict[str, str]:
    """Extract clean provider/model/endpoint metadata without leaking credentials."""
    if not model_spec:
        return {"provider": "unknown", "model_name": "unknown"}
    if model_spec.startswith("agy:"):
        tier = model_spec[4:].strip() or "inherit"
        return {"provider": "antigravity", "model_name": f"agy:{tier}", "host": "cloud"}
    if model_spec.startswith("openai:"):
        parts = model_spec[len("openai:") :].split("::")
        base_url = parts[0] if parts else ""
        model_name = parts[1] if len(parts) >= 2 else "unknown"
        # Shorten local file paths (e.g. LM Studio MLX paths) to basename
        if "/" in model_name and model_name.startswith("/"):
            model_name = Path(model_name).name
        parsed = urllib.parse.urlparse(base_url)
        host = parsed.hostname or "unknown"
        port = f":{parsed.port}" if parsed.port else ""
        return {
            "provider": "openai_compat",
            "model_name": model_name,
            "host": f"{host}{port}",
        }
    return {"provider": "custom", "model_name": model_spec}


def _build_eval_table(result_doc: dict[str, Any]) -> dict[str, Any]:
    """Build MLflow Evaluation Table JSON ({columns, data}) for side-by-side UI review."""
    args = result_doc.get("args") or {}
    var_a = args.get("variant_a") or {}
    var_b = args.get("variant_b") or {}
    execs = result_doc.get("executions") or []
    cmps = result_doc.get("comparisons") or []

    exec_map = {(e["variant"], e["case_id"], e["trial"]): e for e in execs}
    cmp_map = {(c["case_id"], c["trial"]): c for c in cmps}

    seen_keys: list[tuple[str, int]] = []
    for e in execs:
        k = (e["case_id"], e["trial"])
        if k not in seen_keys:
            seen_keys.append(k)

    columns = [
        "case_id",
        "trial",
        "variant_a_label",
        "variant_b_label",
        "a_det_pass",
        "a_rub_pass",
        "a_strict_pass",
        "a_latency_s",
        "b_det_pass",
        "b_rub_pass",
        "b_strict_pass",
        "b_latency_s",
        "ab_winner",
        "ab_order_consistent",
        "ab_rationale",
        "a_failed_assertions",
        "b_failed_assertions",
        "a_output",
        "b_output",
    ]
    rows = []
    for cid, trial in seen_keys:
        ra = exec_map.get(("A", cid, trial), {})
        rb = exec_map.get(("B", cid, trial), {})
        c = cmp_map.get((cid, trial), {})

        def _counts(rec: dict[str, Any]) -> tuple[str, str, bool, str]:
            det = rec.get("deterministic") or []
            rub = rec.get("rubric") or []
            dp = sum(1 for d in det if d.get("pass"))
            rp = sum(1 for r in rub if r.get("pass"))
            strict = (dp == len(det)) and (rp == len(rub)) and bool(det or rub)
            failed = [
                f"[det] {d['id']}: {d.get('detail', '')}" for d in det if not d.get("pass")
            ] + [
                f"[rub] {r['id']}: {r.get('evidence', '')}" for r in rub if not r.get("pass")
            ]
            return f"{dp}/{len(det)}", f"{rp}/{len(rub)}", strict, " | ".join(failed)

        ad, ar, astrict, afail = _counts(ra)
        bd, br, bstrict, bfail = _counts(rb)
        rows.append([
            cid,
            trial,
            var_a.get("label", "A"),
            var_b.get("label", "B"),
            ad,
            ar,
            astrict,
            ra.get("elapsed_s", 0.0),
            bd,
            br,
            bstrict,
            rb.get("elapsed_s", 0.0),
            c.get("winner", ""),
            c.get("order_consistent", True),
            c.get("rationale", ""),
            afail,
            bfail,
            (ra.get("output") or "")[:12000],
            (rb.get("output") or "")[:12000],
        ])

    return {"columns": columns, "data": rows}


def log_eval_result_to_mlflow(
    tracking_uri: str,
    result_doc: dict[str, Any],
    report_md: str = "",
    *,
    experiment_name: str | None = None,
    run_name: str | None = None,
    primary_variant: str = "auto",
    extra_params: dict[str, Any] | None = None,
    extra_metrics: dict[str, float] | None = None,
    extra_tags: dict[str, str] | None = None,
    extra_artifacts: dict[str, bytes] | None = None,
    start_time_ms: int | None = None,
) -> dict[str, str]:
    """Log one complete skill-eval A/B result dict to MLflow via REST API.

    Returns dict with experiment_id, run_id, run_url, artifacts_uploaded.
    """
    args = result_doc.get("args") or {}
    var_a = args.get("variant_a") or {}
    var_b = args.get("variant_b") or {}
    stats_a = result_doc.get("stats_a") or {}
    stats_b = result_doc.get("stats_b") or {}
    comparisons = result_doc.get("comparisons") or []
    trig = result_doc.get("trigger_summary") or {}
    execs = result_doc.get("executions") or []

    skill_name = Path(args.get("skill_dir", "unknown")).name
    exp_name = experiment_name or f"skill-eval/{skill_name}"

    same_model = var_a.get("model") == var_b.get("model")
    same_skill = var_a.get("skill_ref") == var_b.get("skill_ref")
    eval_kind = "skill_ab" if (same_model and not same_skill) else ("model_ab" if (same_skill and not same_model) else "joint_ab")

    if primary_variant == "auto":
        # In Skill A/B (HEAD~1 vs HEAD), B is the candidate; in Model A/B (local vs Cloud), A is the candidate.
        p_key = "B" if eval_kind == "skill_ab" else "A"
    else:
        p_key = primary_variant.upper()
    b_key = "B" if p_key == "A" else "A"

    p_var, b_var = (var_a, var_b) if p_key == "A" else (var_b, var_a)
    p_stats, b_stats = (stats_a, stats_b) if p_key == "A" else (stats_b, stats_a)
    p_trig = trig.get(p_key) or {}
    b_trig = trig.get(b_key) or {}

    p_model_info = _parse_model_fields(p_var.get("model", ""))
    b_model_info = _parse_model_fields(b_var.get("model", ""))

    resolved_run_name = run_name or (
        f"{p_var.get('label', p_key)} vs {b_var.get('label', b_key)}"
    )

    # Assemble clean flat params
    params: dict[str, Any] = {
        "skill_name": skill_name,
        "eval_kind": eval_kind,
        "primary_variant": p_key,
        "label": p_var.get("label", ""),
        "model": p_model_info["model_name"],
        "provider": p_model_info["provider"],
        "host": p_model_info.get("host", ""),
        "skill_ref": p_var.get("skill_ref", ""),
        "baseline_label": b_var.get("label", ""),
        "baseline_model": b_model_info["model_name"],
        "baseline_skill_ref": b_var.get("skill_ref", ""),
        "trials": args.get("trials", 1),
        "judge_model": args.get("judge_model", "flash"),
        "debiased": args.get("debiased", True),
        "openai_max_tokens": args.get("openai_max_tokens", ""),
    }
    p_extra_body = p_var.get("extra_body") or {}
    if isinstance(p_extra_body, dict):
        for ek, ev in p_extra_body.items():
            params[f"extra_body.{ek}"] = ev
    if extra_params:
        params.update(extra_params)

    # Assemble metrics (primary + baseline + deltas + per-case + trigger)
    p_strict_num, p_strict_den, p_strict_pct = _parse_ratio(p_stats.get("strict_pass_pow_k", "0/0"))
    b_strict_num, b_strict_den, b_strict_pct = _parse_ratio(b_stats.get("strict_pass_pow_k", "0/0"))

    p_det_rate = 100.0 * p_stats.get("det_pass", 0) / max(p_stats.get("det_total", 1), 1)
    p_rub_rate = 100.0 * p_stats.get("rub_pass", 0) / max(p_stats.get("rub_total", 1), 1)
    b_det_rate = 100.0 * b_stats.get("det_pass", 0) / max(b_stats.get("det_total", 1), 1)
    b_rub_rate = 100.0 * b_stats.get("rub_pass", 0) / max(b_stats.get("rub_total", 1), 1)

    wins_p = sum(1 for c in comparisons if c.get("winner") == p_key)
    wins_b = sum(1 for c in comparisons if c.get("winner") == b_key)
    ties = sum(1 for c in comparisons if c.get("winner") == "tie")

    metrics: dict[str, float] = {
        "pass_rate": float(p_stats.get("assertion_rate", 0.0)),
        "all_pass": float(p_stats.get("all_pass", 0)),
        "all_total": float(p_stats.get("all_total", 0)),
        "det_pass_rate": round(p_det_rate, 2),
        "rubric_pass_rate": round(p_rub_rate, 2),
        "strict_pass_rate": round(p_strict_pct, 2),
        "strict_pass_count": float(p_strict_num),
        "case_count": float(p_strict_den),
        "mean_latency_s": float(p_stats.get("mean_elapsed_s", 0.0)),
        "ab_wins": float(wins_p),
        "ab_losses": float(wins_b),
        "ab_ties": float(ties),
        "baseline.pass_rate": float(b_stats.get("assertion_rate", 0.0)),
        "baseline.det_pass_rate": round(b_det_rate, 2),
        "baseline.rubric_pass_rate": round(b_rub_rate, 2),
        "baseline.strict_pass_rate": round(b_strict_pct, 2),
        "baseline.mean_latency_s": float(b_stats.get("mean_elapsed_s", 0.0)),
        "delta.pass_rate": round(
            float(p_stats.get("assertion_rate", 0.0)) - float(b_stats.get("assertion_rate", 0.0)),
            2,
        ),
        "delta.mean_latency_s": round(
            float(p_stats.get("mean_elapsed_s", 0.0)) - float(b_stats.get("mean_elapsed_s", 0.0)),
            2,
        ),
    }

    if p_trig:
        metrics["trigger_f1"] = round(float(p_trig.get("f1", 0.0)) * 100.0, 2)
        metrics["trigger_precision"] = round(float(p_trig.get("precision", 0.0)) * 100.0, 2)
        metrics["trigger_recall"] = round(float(p_trig.get("recall", 0.0)) * 100.0, 2)
    if b_trig:
        metrics["baseline.trigger_f1"] = round(float(b_trig.get("f1", 0.0)) * 100.0, 2)

    # Per-case assertion pass rate for primary variant
    by_case: dict[str, list[tuple[int, int]]] = {}
    for rec in execs:
        if rec.get("variant") != p_key:
            continue
        cid = rec["case_id"]
        det = rec.get("deterministic") or []
        rub = rec.get("rubric") or []
        passed = sum(1 for d in det if d.get("pass")) + sum(1 for r in rub if r.get("pass"))
        total = len(det) + len(rub)
        by_case.setdefault(cid, []).append((passed, total))
    for cid, pts in by_case.items():
        p_sum = sum(x[0] for x in pts)
        t_sum = sum(x[1] for x in pts)
        metrics[f"case/{cid}"] = round(100.0 * p_sum / max(t_sum, 1), 1)

    if extra_metrics:
        metrics.update(extra_metrics)

    tags: dict[str, str] = {
        "skill_eval.source": "skill-eval",
        "skill_eval.skill": skill_name,
        "skill_eval.kind": eval_kind,
        "skill_eval.model": p_model_info["model_name"],
    }
    if extra_tags:
        tags.update(extra_tags)

    client = MlflowRestClient(tracking_uri)
    exp_id = client.get_or_create_experiment(exp_name)
    run_id, artifact_uri = client.create_run(
        exp_id, resolved_run_name, tags=tags, start_time_ms=start_time_ms
    )

    eval_table = _build_eval_table(result_doc)
    logged_tables: list[dict[str, str]] = []
    uploaded: list[str] = []

    try:
        if report_md:
            if client.upload_artifact_bytes(
                artifact_uri, "scorecard.md", report_md.encode("utf-8"), "text/markdown"
            ):
                uploaded.append("scorecard.md")
        if client.upload_artifact_bytes(
            artifact_uri,
            "results.json",
            json.dumps(result_doc, indent=2).encode("utf-8"),
            "application/json",
        ):
            uploaded.append("results.json")
        if client.upload_artifact_bytes(
            artifact_uri,
            "eval_results_table.json",
            json.dumps(eval_table, indent=2).encode("utf-8"),
            "application/json",
        ):
            uploaded.append("eval_results_table.json")
            logged_tables.append({"path": "eval_results_table.json", "type": "table"})

        for art_name, art_bytes in (extra_artifacts or {}).items():
            ctype = "text/markdown" if art_name.endswith(".md") else (
                "application/json" if art_name.endswith(".json") else "application/octet-stream"
            )
            if client.upload_artifact_bytes(artifact_uri, art_name, art_bytes, ctype):
                uploaded.append(art_name)

        post_tags = {}
        if logged_tables:
            post_tags["mlflow.loggedArtifacts"] = json.dumps(logged_tables)
        if report_md:
            # Put a concise note in MLflow's Description pane (first 2500 chars)
            post_tags["mlflow.note.content"] = report_md[:2500]

        client.log_batch(
            run_id,
            params=params,
            metrics=metrics,
            tags=post_tags,
            timestamp_ms=start_time_ms,
        )
        client.finish_run(run_id, status="FINISHED")
    except Exception:
        try:
            client.finish_run(run_id, status="FAILED")
        except Exception:
            pass
        raise

    return {
        "experiment_id": exp_id,
        "experiment_name": exp_name,
        "run_id": run_id,
        "run_url": f"{tracking_uri.rstrip('/')}/#/experiments/{exp_id}/runs/{run_id}",
        "artifacts_uploaded": ", ".join(uploaded),
    }


def _parse_kv_pairs(items: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE, got {item!r}")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Log one or more skill-eval JSON scorecards to an MLflow server via REST."
    )
    ap.add_argument(
        "--tracking-uri",
        default=os.environ.get("MLFLOW_TRACKING_URI", ""),
        help="MLflow tracking URI (or set MLFLOW_TRACKING_URI env var).",
    )
    ap.add_argument("--experiment", default=None, help="Override MLflow experiment name.")
    ap.add_argument("--run-name", default=None, help="Override MLflow run name (single file).")
    ap.add_argument(
        "--primary-variant",
        default="auto",
        choices=["auto", "A", "B"],
        help="Which variant's metrics are logged as primary (default: auto).",
    )
    ap.add_argument("--param", action="append", help="Extra KEY=VALUE param (repeatable).")
    ap.add_argument("--metric", action="append", help="Extra KEY=FLOAT metric (repeatable).")
    ap.add_argument("--tag", action="append", help="Extra KEY=VALUE tag (repeatable).")
    ap.add_argument("json_files", nargs="+", help="One or more skill-eval .json result files.")
    ns = ap.parse_args()

    if not ns.tracking_uri:
        ap.error("--tracking-uri or MLFLOW_TRACKING_URI is required.")

    extra_params = _parse_kv_pairs(ns.param)
    extra_metrics = {k: float(v) for k, v in _parse_kv_pairs(ns.metric).items()}
    extra_tags = _parse_kv_pairs(ns.tag)

    for jf in ns.json_files:
        jp = Path(jf).expanduser().resolve()
        doc = json.loads(jp.read_text(encoding="utf-8"))
        md_path = jp.with_suffix(".md")
        md_text = md_path.read_text(encoding="utf-8") if md_path.exists() else ""
        mtime_ms = int(jp.stat().st_mtime * 1000)
        info = log_eval_result_to_mlflow(
            ns.tracking_uri,
            doc,
            md_text,
            experiment_name=ns.experiment,
            run_name=ns.run_name if len(ns.json_files) == 1 else None,
            primary_variant=ns.primary_variant,
            extra_params=extra_params,
            extra_metrics=extra_metrics,
            extra_tags=extra_tags,
            start_time_ms=mtime_ms,
        )
        print(
            f"[OK] {jp.name} -> exp={info['experiment_name']} run={info['run_id']} "
            f"artifacts=[{info['artifacts_uploaded']}]\n     {info['run_url']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
