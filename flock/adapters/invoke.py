"""Run one agent turn: build the command, stream its events, and return a normalised TurnResult."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Callable

from flock.adapters import registry, streams
from flock.common import io, paths, proc

PROMPT_FILE = ".flock-prompt.md"
_ARG_LIMIT = 24_000  # Windows allows 32,767 characters for the whole command line.

_QUOTA = re.compile(
    r"\bHTTP\s*429\b|\bstatus[:\s]+429\b|\b429\s+too\s+many|error_code[\"'\s:=]+429|resource[\s_-]*exhausted|"
    r"rate[\s_-]*limit|quota[\s_-]*(?:exceeded|reached|exhausted)|usage[\s_-]*(?:cap|limit)|too\s+many\s+requests|"
    r"insufficient[\s_-]*quota|provider\.quota|credits?\s+exhausted|credit\s+balance\s+is\s+too\s+low|out\s+of\s+credits", re.I)
_AUTH = re.compile(
    r"not\s+logged\s+in|please\s+(?:log|sign)\s*in|login\s+required|unauthori[sz]ed|\b401\b|authentication[\s_-]*"
    r"(?:failed|error|required)|invalid\s+api\s+key|token\s+(?:has\s+)?expired", re.I)
_NAME = r"[`'\"]?[\w./:@-]+[`'\"]?"
_MODEL = re.compile(
    r"invalid\s+model\s+(?:selection|name|id)\b|not\s+recogni[sz]ed\s+as\s+a\s+known\s+model|unknown\s+model\b|model[\s_]not[\s_]found|"
    rf"\bmodel:?\s+(?:{_NAME}\s+)?(?:was\s+not\s+found|not\s+found|does\s+not\s+exist|is\s+not\s+supported)|"
    r"selected\s+model\b.{0,90}may\s+not\s+exist", re.I)
_OUTAGE = re.compile(
    r"\boverloaded|\b(?:status|http|error|code)\W{0,4}(?:code\W{0,3})?5(?:0[0234]|2\d)\b|service\s+(?:is\s+)?(?:temporarily\s+)?unavailable|bad\s+gateway|gateway\s+time-?out|"
    r"internal\s+server\s+error|connection\s+(?:refused|reset|closed|error|timed\s+out|lost)|network\s+(?:error|is\s+unreachable)|unable\s+to\s+connect|"
    r"could\s+not\s+(?:connect|resolve)|error\s+sending\s+request|stream\s+disconnected|fetch\s+failed|socket\s+hang\s+up|"
    r"\bE(?:CONNREFUSED|CONNRESET|TIMEDOUT|NOTFOUND|AI_AGAIN|HOSTUNREACH|NETUNREACH)\b", re.I)
_RETRY = re.compile(
    r"(?:retry[-_\s]*after\s*[:=]?\s*|try\s+again\s+in\s+|resets?\s+in\s+)((?:\d+(?:\.\d+)?\s*[a-z]*\s*)+)", re.I)
_UNTIL = re.compile(r"try\s+again\s+at\s+(?:([a-z]{3})\s+(\d{1,2})[a-z]{2},\s+(\d{4})\s+)?(\d{1,2}:\d{2}\s+[ap]m)", re.I)
_PART = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|milli|d|h|m|s)?", re.I)


def retry_after(text: str, now: float | None = None) -> float | None:
    if match := _UNTIL.search(text):  # Codex: a local time, without its date if it is today.
        now = now or time.time()
        month, day, year, clock = match.groups()
        date = f"{month} {day} {year}" if month else time.strftime("%b %d %Y", time.localtime(now))
        try:  # The next minute, because it does not say the seconds.
            return max(1.0, time.mktime(time.strptime(f"{date} {clock}", "%b %d %Y %I:%M %p")) + 60 - now)
        except ValueError:
            return None
    match = _RETRY.search(text)
    if not match:
        return None
    unit = {"d": 86400, "h": 3600, "m": 60, "s": 1, "": 1, "ms": 0.001, "milli": 0.001}
    return sum(float(n) * unit[u.lower()] for n, u in _PART.findall(match[1])) or None


@dataclass
class Turn:
    """What to run. `session_id` resumes an earlier conversation of the same account."""
    prompt: str
    workspace: Path
    model: str = ""
    effort: str = ""
    session_id: str | None = None
    schema: str | None = None
    images: list[str] = field(default_factory=list)
    permission: str = "auto"
    timeout_s: float = 1200
    log_path: Path | None = None
    skills: bool = False  # Whether it may use the skills installed on the computer and in the project. Their list alone is thousands of tokens.


@dataclass
class TurnResult:
    ok: bool
    text: str = ""
    data: dict | None = None
    session_id: str | None = None
    usage: streams.Usage = field(default_factory=streams.Usage)
    duration_s: float = 0.0
    exit_code: int = 0
    error_kind: str = "none"  # none | quota | auth | timeout | interrupted | cli_missing | unknown
    error: str = ""
    retry_after_s: float | None = None
    outage: bool = False  # An "unknown" error of the service or the network, not of the agent: later, the same turn works.
    wrong_model: bool = False  # An "unknown" error that repeating cannot fix: this account does not offer the model.


def _classify(error: str) -> str:
    if _QUOTA.search(error):
        return "quota"
    return "auth" if _AUTH.search(error) else "unknown"


def invoke(tool: str, turn: Turn, *, command: str | None = None, env: dict | None = None,
           on_step: Callable[[str], None] = lambda s: None, on_session: Callable[[str], None] = lambda s: None,
           on_start: Callable[[int], None] = lambda pid: None, stop: threading.Event | None = None) -> TurnResult:
    manifest = registry.get(tool)
    executable = registry.find_command(tool, command)
    if not executable:
        return TurnResult(False, exit_code=127, error_kind="cli_missing",
                          error=f"'{command or manifest['command']}' no está instalado")
    caps = manifest["capabilities"]
    workspace = Path(turn.workspace)
    prompt, images = turn.prompt, [str(i) for i in turn.images]
    if images and caps["image_input"] == "files":
        prompt += "\n\nOpen and look at these images with your file viewing tool:\n" + "\n".join(images)
    schema_file = str(paths.schema_path(turn.schema)) if turn.schema and caps["json_schema"] else ""
    if turn.schema and not schema_file:
        prompt += ("\n\nAnswer with one JSON object and nothing else, matching this JSON Schema:\n"
                   + json.dumps(_plain_schema(turn.schema), separators=(",", ":")))
    # Outside the workspace: these files are ours, not part of the work.
    scratch = Path(tempfile.mkdtemp(prefix="flock-turn-"))
    if "{prompt_file}" in manifest["argv"]:
        (scratch / "prompt.md").write_text(prompt, encoding="utf-8")
    spill = None
    if not caps["stdin_prompt"] and "{prompt_file}" not in manifest["argv"] and len(prompt) > _ARG_LIMIT:
        spill = workspace / PROMPT_FILE
        spill.write_text(prompt, encoding="utf-8")
        prompt = f"Your full instructions are in the file {PROMPT_FILE} in this folder. Read all of it and follow it."

    argv = registry.build_argv(
        registry.for_installed(manifest, executable) if turn.effort else manifest, executable, permission=turn.permission, images=images if caps["image_input"] == "args" else [],
        values={"prompt": prompt, "workspace": str(workspace), "workspace_json": json.dumps(str(workspace)),
                "model": turn.model, "effort": turn.effort, "session": turn.session_id if caps["resume"] else "",
                "no_skills": "" if turn.skills else ",Skill", "schema_file": schema_file,
                "prompt_file": str(scratch / "prompt.md"), "usage_file": str(scratch / "usage.json"),
                "schema_text": json.dumps(_plain_schema(turn.schema)) if schema_file else ""})
    child_env = proc.clean_env(env, drop_store_aliases=manifest.get("drop_store_aliases", False))
    child_env["FLOCK_WORKER"] = "1"
    child_env["FLOCK_HOME"] = str(paths.user_home())  # An account with its own HOME would look for our tools in an empty folder.
    child_env["PWD"] = str(workspace)  # OpenCode trusts it over the real folder, and would edit the caller's project.
    if tool == "mock":
        child_env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])

    parser = streams.PARSERS[manifest["stream"]]()
    start, error_kind = time.monotonic(), "none"
    log = open(turn.log_path, "ab") if turn.log_path else None
    with tempfile.TemporaryFile() as err_file:
        try:
            child = proc.Child(argv, cwd=workspace, env=child_env, stderr=err_file,
                               stdin=subprocess.PIPE if caps["stdin_prompt"] else subprocess.DEVNULL)
        except OSError as exc:
            shutil.rmtree(scratch, ignore_errors=True)
            return TurnResult(False, exit_code=126, error_kind="cli_missing", error=str(exc))
        on_start(child.pid)

        unread: list[str] = []

        def read() -> None:
            seen = None
            for raw in child.popen.stdout:  # Whatever happens, keep emptying the pipe: an agent that cannot write waits for ever.
                try:
                    if log:
                        log.write(raw)
                        log.flush()
                    step = parser.feed(raw.decode("utf-8", errors="replace"))
                    if parser.out.session_id and parser.out.session_id != seen:
                        seen = parser.out.session_id
                        on_session(seen)
                    if step:
                        on_step(step)
                except Exception as exc:
                    unread.append(f"{type(exc).__name__}: {exc}")

        reader = threading.Thread(target=read, daemon=True)
        reader.start()

        def write() -> None:
            try:
                child.popen.stdin.write(prompt.encode("utf-8"))
                child.popen.stdin.close()
            except (OSError, ValueError):
                pass  # The CLI exited early; its own error explains why.

        if caps["stdin_prompt"]:  # Apart: a long prompt does not fit in the pipe, and a CLI that hangs would never empty it.
            threading.Thread(target=write, daemon=True).start()
        while child.popen.poll() is None:
            if stop is not None and stop.wait(0.1):
                error_kind = "interrupted"
            elif time.monotonic() - start > turn.timeout_s:
                error_kind = "timeout"
            else:
                if stop is None:
                    time.sleep(0.1)
                continue
            child.kill()
            break
        code = child.popen.wait()
        child.close()
        reader.join(timeout=5)
        if not reader.is_alive():
            child.popen.stdout.close()
        err_file.seek(0)
        stderr = err_file.read().decode("utf-8", errors="replace")
    if log:
        if stderr:
            log.write(b"\n--- stderr ---\n" + stderr.encode("utf-8"))
        log.close()
    if spill:
        spill.unlink(missing_ok=True)

    if hasattr(parser, "usage_file") and (used := io.read_json(scratch / "usage.json")):
        parser.usage_file(used)
    shutil.rmtree(scratch, ignore_errors=True)

    parsed = parser.finish()
    if turn.session_id and parsed.usage.whole_cost:
        parsed.usage.cost_usd = None  # Earlier turns are in it, so it is worked out from the tokens of this one.
    elif not turn.session_id and parsed.usage.with_helpers:
        parsed.usage.input_tokens, parsed.usage.cached_tokens, parsed.usage.output_tokens = parsed.usage.with_helpers
    error = parsed.error
    if unread and not error and not parsed.text and not parsed.structured:
        error = f"No se pudo leer lo que respondió: {unread[0]}"
    if error_kind == "none" and (code or error):
        # Never look for quota errors in the model's own words: it may be writing about them. Nor in the warnings
        # around an error that the CLI explains: a tool that is not signed in is not the account.
        error = error or stderr.strip()[-1500:] or f"exit code {code}"
        error_kind = "quota" if parsed.status in (402, 429) else "unknown" if parsed.status >= 500 else _classify(error)
    elif error_kind == "timeout":
        error = f"Sin terminar tras {io.human_duration(turn.timeout_s)}"
    wait = None
    if error_kind == "quota":
        wait = parsed.resets_at - time.time() if parsed.resets_at else retry_after(error)
    return TurnResult(
        ok=error_kind == "none", text=_storable(parsed.text),
        data=_storable(parsed.structured or (io.find_json_object(parsed.text) if turn.schema else None)),
        session_id=parsed.session_id, usage=parsed.usage, duration_s=time.monotonic() - start, exit_code=code,
        error_kind=error_kind, error=error, retry_after_s=wait,
        outage=error_kind == "unknown" and (parsed.status >= 500 or bool(_OUTAGE.search(error))),
        wrong_model=error_kind == "unknown" and bool(_MODEL.search(error)))


def _storable(data):
    """Without the halves of emojis that a model may write in its JSON: neither files nor the database take them."""
    return json.loads(json.dumps(data, ensure_ascii=False).encode("utf-8", errors="replace"))


def _plain_schema(name: str) -> dict:
    from flock.common import schema
    return {k: v for k, v in schema.load(name).items() if k not in ("$schema", "title")}
