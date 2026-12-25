"""GateResult v1: the one answer format of every verifier, in the core or in a pack."""
from __future__ import annotations

import json
import sys

from flock.common import exit_codes

VERDICTS = ("PASS", "FAIL", "ESCALATE", "ABORT", "SKIPPED")


def issue(rule: str, message: str, *, severity: str = "P0", file: str | None = None,
          line: int | None = None, fix_hint: str | None = None) -> dict:
    return {"id": rule, "severity": severity, "file": file, "line": line, "rule": rule,
            "message": message[:600], "fix_hint": fix_hint[:400] if fix_hint else None}


def result(gate: str, verdict: str, summary: str = "", *, issues: list[dict] | None = None,
           evidence: list[str] | None = None, log_path: str | None = None,
           skip_reason: str | None = None, duration_s: float = 0.0, cost_usd: float = 0.0) -> dict:
    if verdict not in VERDICTS:
        raise ValueError(f"Unknown verdict {verdict}")
    found = sorted(issues or [], key=lambda i: i["severity"])[:20]
    return {
        "schema_version": 1, "gate": gate, "verdict": verdict, "summary": summary[:4000],
        "skip_reason": skip_reason, "severity": found[0]["severity"] if found else None,
        "issues": found, "evidence_paths": evidence or [], "log_path": log_path,
        "duration_s": round(duration_s, 3), "cost_usd": round(cost_usd, 6),
    }


def passed(res: dict) -> bool:
    return res["verdict"] in ("PASS", "SKIPPED")


def blocks(res: dict) -> bool:
    """ESCALATE means the checker itself failed, so the worker has nothing to fix."""
    return res["verdict"] in ("FAIL", "ABORT")


def issue_line(i: dict) -> str:
    where = f"{i['file']}:{i['line']}" if i.get("file") and i.get("line") else i.get("file") or ""
    line = f"- {i['severity']} {i['rule']}{' ' + where if where else ''}: {i['message']}"
    return line + (f" Fix: {i['fix_hint']}" if i.get("fix_hint") else "")


def waive(res: dict, ignored) -> dict:
    """The same result when the person has asked to ignore some rules: they are told, and they no longer send anything back."""
    if not any(i["rule"] in ignored for i in res["issues"]):
        return res
    issues = [{**i, "severity": "P2"} if i["rule"] in ignored else i for i in res["issues"]]
    left = any(i["severity"] == "P0" for i in issues)
    return {**res, "issues": sorted(issues, key=lambda i: i["severity"]), "verdict": "PASS" if res["verdict"] == "FAIL" and not left else res["verdict"],
            "severity": min(i["severity"] for i in issues)}


def render(res: dict, limit: int = 3000) -> str:
    """Compact text for a worker: the failure and how to fix it, nothing else."""
    lines = [f"[{res['gate']}] {res['verdict']}"]
    if res.get("summary"):
        lines.append(res["summary"])
    lines += map(issue_line, res.get("issues", []))
    text = "\n".join(lines)
    return text if len(text) <= limit else text[: limit - 15].rstrip() + "\n… (truncated)"


def emit(res: dict) -> int:
    """Print the result for the caller and return the matching exit code."""
    sys.stdout.buffer.write((json.dumps(res, ensure_ascii=False) + "\n").encode("utf-8"))
    return exit_codes.BY_VERDICT[res["verdict"]]
