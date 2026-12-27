"""Shrink command output before a model reads it. The full log always stays on disk."""
from __future__ import annotations

import re

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
_PROGRESS = re.compile(
    r"^\s*(?:\[[=#\-\s.>]{5,}\]\s*\d{1,3}%|\d{1,3}%\|.*\||Downloading\s+\S+.*|Progress:\s+resolved\s+\d+.*|"
    r"Resolving packages.*|Fetching\s+packages.*|npm (?:warn|notice).*)\s*$", re.I)
_PRIORITY = re.compile(
    r"\b(?:FAIL(?:ED|URE)?|ERROR|EXCEPTION|\w*Error:|TRACEBACK|TIMEOUT|FATAL|PANIC(?:KED)?|CRITICAL|expected|received|"
    r"assert)\b|^\s*[✗×✕]\s|^E\s{2,}|\(\d+,\d+\): error|^\S+\.\w+:\d+:\d+: ", re.I)
_TRACE_START = re.compile(r"^\s*(?:Traceback \(most recent call last\):|at\s+\S+\s+\()", re.I)
_TRACE_NEXT = re.compile(r'^\s*(?:File\s+".+",\s+line\s+\d+|at\s+\S+|[\^~]+|\w*Error:|\w*Exception:)|^\s{4,}\S')


def _clean(raw: str) -> list[str]:
    out: list[str] = []
    for line in raw.splitlines():
        line = _ANSI.sub("", line)
        line = next((s for s in reversed(line.split("\r")) if s), "").rstrip()
        if _PROGRESS.match(line) or (not line and (not out or not out[-1])):
            continue
        out.append(line[:400])
    while out and not out[-1]:
        out.pop()
    return out


def _fold(lines: list[str]) -> list[str]:
    """Collapse repeated lines and repeated stack traces."""
    out, seen, i = [], set(), 0
    while i < len(lines):
        j = i + 1
        if _TRACE_START.match(lines[i]):
            while j < len(lines) and _TRACE_NEXT.match(lines[j]):
                j += 1
            block = lines[i:j]
            key = "\n".join(b.strip() for b in block)
            if len(block) > 1 and key in seen:
                out.append(f"... (same trace as above) {block[-1].strip()}")
            else:
                seen.add(key)
                out += block
        else:
            while j < len(lines) and lines[j] == lines[i]:
                j += 1
            out.append(lines[i])
            if j - i > 1:
                out.append(f"... (repeated {j - i} times)")
        i = j
    return out


def compact(raw: str, *, max_lines: int = 60, max_chars: int = 4000) -> str:
    """Keep the head, the tail and the lines that look like failures."""
    lines = _fold(_clean(raw))
    if len(lines) > max_lines:
        tail, head = max(5, max_lines // 3), max(3, max_lines // 8)
        keep = set(range(head)) | set(range(len(lines) - tail, len(lines)))
        for idx, line in enumerate(lines):
            if len(keep) >= max_lines:
                break
            if _PRIORITY.search(line):
                keep.add(idx)
        out, last = [], -1
        for idx in sorted(keep):
            if idx > last + 1:
                out.append(f"... ({idx - last - 1} lines omitted)")
            out.append(lines[idx])
            last = idx
        lines = out
    text = "\n".join(lines)
    if len(text) > max_chars:
        head = int(max_chars * 0.4)
        text = text[:head].rstrip() + "\n... (truncated) ...\n" + text[-(max_chars - head - 24):].lstrip()
    return text


_VOLATILE = re.compile(r"0x[0-9a-f]+|\b\d+(?:[.:]\d+)*\s*(?:ms|s|seconds?)?\b|(?:[A-Za-z]:)?[\\/][\w.\\/-]+", re.I)


def fingerprint(text: str) -> str:
    """Same failure, same fingerprint, even if times, addresses or line numbers move."""
    lines = [_VOLATILE.sub("#", line).strip() for line in text.splitlines() if _PRIORITY.search(line)]
    return "\n".join(sorted(set(lines or [_VOLATILE.sub("#", text).strip()])))[:4000]
