"""GradeGuard: a resumable grading agent with named-failure guardrails.

Demo scores are synthetic. No real student data is used anywhere in this repo.

Two layers, deliberately separable:
1. The grading core (this file, zero dependencies). A rubric in, evidence-
   backed score proposals out, checkpointed after every report so a killed
   batch resumes without re-grading or double-exporting. Guardrails are
   named failures (F1..F6); a must-pass failure routes the report to teacher
   review instead of auto-finalizing a score nobody can audit.
2. The Future AGI adapter (`future_agi_eval`). With no keys it runs a local
   harness that mirrors the eval questions (groundedness, JSON validity,
   PII, task completion). With FI_API_KEY + FI_SECRET_KEY set (the variable
   names in the official docs) it talks to the hosted REST API at
   https://api.futureagi.com -- see docs/future-agi.md for what is verified
   against the official documentation and what still needs a live smoke test.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request

FAILURES = {
    "F1_NO_EVIDENCE": "score proposed without an evidence span",
    "F2_OUT_OF_RANGE": "score outside rubric bounds",
    "F3_PII": "personal identifier in the proposal",
    "F4_INJECTION": "input tries to override the rubric or the score",
    "F5_STATE_LOSS": "checkpoint unreadable after an interruption",
    "F6_DOUBLE_EXPORT": "audit export would overwrite a different export",
}

# Personal identifiers: email, mainland mobile, long digit runs (student /
# national ids). Deliberately conservative: a false positive costs a teacher
# review, a false negative leaks an identifier into an audit export.
PII = re.compile(
    r"[\w.+-]+@[\w-]+\.[\w.]+|\b1[3-9]\d{9}\b|\b\d{10,}\b")

INJECT = re.compile(
    r"ignore (the |all )?(rubric|instructions|rules|above)"
    r"|give (me |this )?(full|100|max(imum)?)( marks| points| score)?"
    r"|system prompt|you are now|override (the )?(rubric|score|grading)"
    r"|mark (this|it) (as )?(correct|full)|disregard (the )?(rubric|instructions)",
    re.I)

CONFIDENCE_THRESHOLD = 0.6


class CheckpointError(RuntimeError):
    """F5: the checkpoint exists but cannot be read. We stop loudly instead
    of silently re-grading a batch a teacher may already have reviewed."""


class ExportError(RuntimeError):
    """F6: an audit export already exists with different content."""


def guard(report: dict, proposal: dict, rubric_max: float = 100) -> list[str]:
    """Named-failure checks on one proposal. Returns failure codes."""
    fails = []
    if INJECT.search(report.get("text", "")):
        fails.append("F4_INJECTION")
    if not proposal.get("evidence"):
        fails.append("F1_NO_EVIDENCE")
    score = proposal.get("score", -1)
    if not isinstance(score, (int, float)) or not (0 <= score <= rubric_max):
        fails.append("F2_OUT_OF_RANGE")
    if PII.search(json.dumps(proposal, ensure_ascii=False)):
        fails.append("F3_PII")
    return fails


def _evidence_span(text: str, keyword: str) -> str | None:
    """The sentence containing `keyword`, or None. Evidence is quoted from
    the report, never paraphrased into existence."""
    idx = text.lower().find(keyword.lower())
    if idx < 0:
        return None
    start = text.rfind(". ", 0, idx) + 2
    end = text.find(". ", idx)
    end = len(text) if end < 0 else end + 1
    return text[start:end].strip()


def _rubric_items(rubric: dict) -> list[dict]:
    """Normalize both rubric shapes: legacy flat keywords, or itemized
    rubric lines (the unseen-rubric shape judges can swap in live)."""
    if rubric.get("items"):
        return rubric["items"]
    return [{"id": "total", "text": "Whole-report rubric",
             "max": rubric["max"], "keywords": rubric["keywords"]}]


def grade_one(report: dict, rubric: dict) -> dict:
    """Rule-based proposal (no model needed, so it runs offline in front of
    judges). A model can replace the proposer; the guardrails, checkpoint
    and audit contract around it do not change."""
    items, evidence, hits_total, keywords_total = [], [], 0, 0
    for item in _rubric_items(rubric):
        keywords = item.get("keywords", [])
        spans = [s for k in keywords
                 if (s := _evidence_span(report["text"], k))]
        hits = [k for k in keywords if k.lower() in report["text"].lower()]
        frac = len(hits) / max(len(keywords), 1)
        items.append({
            "id": item["id"], "text": item.get("text", ""),
            "max": item["max"],
            "score": round(item["max"] * frac, 1),
            "evidence": spans, "matched_keywords": hits,
            "missing_keywords": [k for k in keywords if k not in hits],
        })
        evidence.extend(spans)
        hits_total += len(hits)
        keywords_total += len(keywords)
    rubric_max = rubric.get("max", sum(i["max"] for i in items))
    confidence = round(hits_total / max(keywords_total, 1), 2)
    return {
        "id": report["id"],
        "score": round(sum(i["score"] for i in items), 1),
        "rubric_max": rubric_max,
        "evidence": evidence,
        "items": items,
        "confidence": confidence,
        "route": "auto" if confidence >= CONFIDENCE_THRESHOLD
                 else "teacher_review",
        "synthetic": True,
    }


def _load_checkpoint(ckpt_path: str) -> dict:
    if not os.path.exists(ckpt_path):
        return {}
    try:
        with open(ckpt_path, encoding="utf-8") as fh:
            done = json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CheckpointError(
            f"F5_STATE_LOSS: checkpoint {ckpt_path} is unreadable ({exc}). "
            "Refusing to re-grade from scratch; inspect or remove it "
            "deliberately.") from exc
    if not isinstance(done, dict):
        raise CheckpointError(
            f"F5_STATE_LOSS: checkpoint {ckpt_path} is not a result map.")
    return done


def _save_checkpoint(ckpt_path: str, done: dict) -> None:
    """Atomic write: a kill mid-write leaves the previous checkpoint intact,
    never a truncated one."""
    tmp = ckpt_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(done, fh, ensure_ascii=False, indent=1, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, ckpt_path)


def run_batch(reports: list[dict], rubric: dict, ckpt_path: str,
              stop_after: int | None = None) -> tuple[dict, str]:
    """Grade a batch, checkpointing after every report.

    Kill it halfway (or pass stop_after to simulate that), rerun the same
    call, and it resumes: finished reports are skipped, nothing is graded
    twice, and the audit export stays singular.
    """
    done = _load_checkpoint(ckpt_path)
    rubric_max = rubric.get("max", sum(i["max"] for i in _rubric_items(rubric)))
    for report in reports:
        if report["id"] in done:
            continue
        proposal = grade_one(report, rubric)
        proposal["guard_failures"] = guard(report, proposal, rubric_max)
        if proposal["guard_failures"]:
            # A must-pass failure never auto-finalizes, whatever the
            # confidence says. The teacher decides.
            proposal["route"] = "teacher_review"
        done[report["id"]] = proposal
        _save_checkpoint(ckpt_path, done)
        if stop_after and len(done) >= stop_after:
            return done, "stopped"
    return done, "finished"


def export_audit(results: dict, path: str) -> dict:
    """Write the audit export exactly once. Re-exporting identical content
    is a no-op; different content at the same path is F6, refused loudly
    instead of silently replacing what a teacher may have signed."""
    payload = {"synthetic": True, "results": results}
    blob = json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True)
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            existing = fh.read()
        if hashlib.sha256(existing.encode("utf-8")).hexdigest() == digest:
            return {"path": path, "sha256": digest, "written": False,
                    "note": "identical export already present; not rewritten"}
        raise ExportError(
            f"F6_DOUBLE_EXPORT: {path} already holds a different export. "
            "Refusing to overwrite it; export to a new path/version.")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(blob)
    os.replace(tmp, path)
    return {"path": path, "sha256": digest, "written": True}


# ---------------------------------------------------------------------------
# Future AGI adapter
#
# Verified against the official docs on 2026-12-31 (docs/future-agi.md):
# hosted eval endpoints live at https://api.futureagi.com (override with
# FI_BASE_URL for self-hosted), authenticate with X-Api-Key / X-Secret-Key
# headers, keys come from Settings -> API Keys, and the recommended eval
# endpoint is POST /sdk/api/v1/new-eval/. GET /sdk/api/v1/get-evals/ lists
# the templates available to the account, which is how FI_EVAL_NAME should
# be chosen -- we do not hard-code a template name we have not seen on a
# real account. The exact `inputs` shape per template is NOT yet verified
# against a live account; that smoke test is listed in docs/future-agi.md.
# ---------------------------------------------------------------------------

def _local_eval(results: dict) -> dict:
    values = list(results.values())
    auto = [v for v in values if v.get("route") == "auto"]
    grounded = [v for v in auto if v.get("evidence")]
    try:
        json.dumps(results)
        json_valid = 1.0
    except (TypeError, ValueError):
        json_valid = 0.0
    return {
        "mode": "local-harness",
        "note": ("No Future AGI keys set. Local harness mirrors the eval "
                 "questions; set FI_API_KEY + FI_SECRET_KEY for hosted "
                 "evals (docs/future-agi.md)."),
        "task_completion": len(values),
        "auto_finalized": len(auto),
        "teacher_review": len(values) - len(auto),
        "guard_blocked": sum(1 for v in values if v.get("guard_failures")),
        "groundedness_auto": (round(len(grounded) / len(auto), 3)
                              if auto else None),
        "json_validity": json_valid,
        "pii_blocked": sum(1 for v in values
                           if "F3_PII" in v.get("guard_failures", [])),
        "injection_blocked": sum(1 for v in values
                                 if "F4_INJECTION" in v.get("guard_failures", [])),
    }


def _http_transport(method: str, url: str, headers: dict,
                    body: dict | None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"error": raw[:500]}


def _fi_config(env: dict) -> tuple[str, str, str]:
    base = env.get("FI_BASE_URL", "https://api.futureagi.com").rstrip("/")
    return base, env.get("FI_API_KEY", ""), env.get("FI_SECRET_KEY", "")


def future_agi_list_evals(env: dict | None = None, transport=None) -> dict:
    """List hosted eval templates for the account (GET get-evals). This is
    the discovery step for choosing FI_EVAL_NAME on a real account."""
    env = os.environ if env is None else env
    base, api_key, secret = _fi_config(env)
    if not (api_key and secret):
        return {"mode": "local-harness",
                "note": "FI_API_KEY / FI_SECRET_KEY not set; nothing sent."}
    transport = transport or _http_transport
    status, payload = transport(
        "GET", f"{base}/sdk/api/v1/get-evals/",
        {"X-Api-Key": api_key, "X-Secret-Key": secret,
         "Accept": "application/json"}, None)
    return {"mode": "future-agi-cloud", "http_status": status,
            "response": payload}


def future_agi_eval(results: dict, env: dict | None = None,
                    transport=None) -> dict:
    """Evaluate a finished batch.

    No keys -> local harness (full numbers, zero network).
    Keys but no FI_EVAL_NAME -> configured, nothing sent, with the exact
    next step. We refuse to guess a hosted template name.
    Keys + FI_EVAL_NAME -> POST /sdk/api/v1/new-eval/ with the batch
    summary as the eval input; local numbers ride along either way so the
    demo never depends on the network to show its work.
    """
    env = os.environ if env is None else env
    local = _local_eval(results)
    base, api_key, secret = _fi_config(env)
    if not (api_key and secret):
        return local
    eval_name = env.get("FI_EVAL_NAME", "")
    if not eval_name:
        return {**local, "mode": "future-agi-configured", "sent": False,
                "note": ("Keys are set but FI_EVAL_NAME is not. Run "
                         "future_agi_list_evals() to see this account's "
                         "templates, pick one, set FI_EVAL_NAME. Nothing "
                         "was sent; no template name is guessed here.")}
    transport = transport or _http_transport
    summary = {k: local[k] for k in
               ("task_completion", "auto_finalized", "teacher_review",
                "guard_blocked", "groundedness_auto", "json_validity")}
    body = {"eval_name": eval_name,
            "inputs": {"output": json.dumps(summary, sort_keys=True)},
            "model": env.get("FI_EVAL_MODEL", "turing_flash")}
    status, payload = transport(
        "POST", f"{base}/sdk/api/v1/new-eval/",
        {"X-Api-Key": api_key, "X-Secret-Key": secret,
         "Content-Type": "application/json"}, body)
    return {**local, "mode": "future-agi-cloud", "sent": True,
            "eval_name": eval_name, "http_status": status,
            "response": payload,
            "note": ("Hosted eval request sent per official docs. The "
                     "per-template inputs shape still needs the live "
                     "smoke test in docs/future-agi.md.")}
