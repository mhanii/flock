"""Turn each CLI's event stream into the same things: session id, live steps, final text and usage.

`input_tokens` always includes cached tokens; `cached_tokens` is the part of it read from cache.
Event formats follow teamwork's adapter_stream (MIT, M Hani) and what the CLIs print today.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re

from flock.common import io

_DETAIL_KEYS = ("command", "CommandLine", "cmd", "path", "Path", "file_path", "filePath", "AbsolutePath",
                "TargetFile", "pattern", "Pattern", "query", "Query", "url", "Url", "description")


@dataclass
class Usage:
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    context_tokens: int = 0  # What the last call had to read: how long the conversation is. 0 if the CLI does not say.
    whole: bool = False  # The CLI gave the total since the conversation began, earlier turns included.
    whole_cost: bool = False  # The same, but only for cost_usd and with_helpers.
    whole_usd: float | None = None  # That cost, kept apart when cost_usd is only for this turn.
    with_helpers: tuple[int, int, int] | None = None  # Input, cached and output with those of its own subagents, if the CLI counts them apart.

    def add(self, input_tokens=0, cached_tokens=0, output_tokens=0) -> None:
        self.input_tokens += int(input_tokens or 0)
        self.cached_tokens += int(cached_tokens or 0)
        self.output_tokens += int(output_tokens or 0)


@dataclass
class Parsed:
    session_id: str | None = None
    text: str = ""
    structured: dict | None = None
    usage: Usage = field(default_factory=Usage)
    error: str = ""
    status: int = 0  # The HTTP code behind the error, if the CLI says it. Its words change from one version to the next.
    resets_at: float | None = None  # When the used-up limit starts again, if the CLI says it apart from the error.


def _detail(args) -> str:
    if isinstance(args, str):
        return io.clip(args, 90)
    if isinstance(args, dict):
        for key in _DETAIL_KEYS:
            if isinstance(args.get(key), str) and args[key].strip():
                return io.clip(_place(args[key]) if "path" in key.lower() or key == "TargetFile" else args[key], 90)
    return ""


def _place(path: str) -> str:
    """The end of a long path: agents write whole ones, and the beginning is the same in all of them."""
    parts = path.replace("\\", "/").split("/")
    return path if len(path) <= 50 or len(parts) < 4 else "…/" + "/".join(parts[-3:])


class Stream:
    """Base parser. feed() takes one line and returns a short step description, or None."""

    def __init__(self):
        self.out = Parsed()
        self.plain: list[str] = []

    def feed(self, line: str) -> str | None:
        line = line.strip()
        if not line:
            return None
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        if not isinstance(event, dict):
            self.plain.append(line)
            return None
        step = self.event(event)
        return io.clip(step, 120) if step else None

    def event(self, e: dict) -> str | None:
        return None

    def finish(self) -> Parsed:
        if not self.out.text and self.plain:
            self.out.text = "\n".join(self.plain)
        return self.out


class Codex(Stream):
    def event(self, e):
        kind, item = e.get("type", ""), e.get("item") or {}
        if kind == "thread.started":
            self.out.session_id = e.get("thread_id")
        elif kind in ("error", "turn.failed"):
            err = e.get("error") or e.get("message")
            self.out.error = err.get("message", json.dumps(err)) if isinstance(err, dict) else str(err)
        elif kind == "turn.completed":
            u = e.get("usage") or {}
            self.out.usage.add(u.get("input_tokens"), u.get("cached_input_tokens"), u.get("output_tokens"))
            self.out.usage.whole = True
            self.out.error = ""  # A retried request may have reported an error earlier in the turn.
        elif kind == "item.completed" and item.get("type") == "agent_message":
            self.out.text = item.get("text", "")
        elif kind == "item.started" and item.get("type") in (
                "command_execution", "mcp_tool_call", "file_change", "web_search"):
            detail = item.get("command") or item.get("tool") or item.get("query") or _detail(item.get("arguments"))
            label = {"command_execution": "", "file_change": "edit "}.get(item["type"], item["type"].replace("_", " ") + ": ")
            return label + _shell_body(detail)
        return None


def _shell_body(command: str | None) -> str:
    """'"C:\\...\\powershell.exe" -Command "pytest -q"' -> 'pytest -q'"""
    text = command or ""
    for marker in (" -Command ", " -lc ", " -c "):
        if marker in text[:160]:
            return text.split(marker, 1)[1].strip().strip("\"'")
    return text


class Agy(Stream):
    def __init__(self):
        super().__init__()
        self.calls: dict[int, dict] = {}  # Usage by step. The final total is that of the whole conversation, earlier turns included.
        self.total: dict = {}

    def finish(self):
        for u in self.calls.values() or [self.total]:
            cached = u.get("cache_read_tokens") or 0
            read = (u.get("input_tokens") or 0) + cached
            self.out.usage.add(read, cached, u.get("output_tokens"))
            self.out.usage.context_tokens = read if self.calls else 0
        self.calls, self.total = {}, {}
        return super().finish()

    def event(self, e):
        kind = e.get("event")
        if e.get("conversation_id"):
            self.out.session_id = e["conversation_id"]
        if kind == "step_update":
            step = e.get("step_update") or {}
            if isinstance(step.get("usage"), dict):
                self.calls[step.get("step_index", len(self.calls))] = step["usage"]
            if step.get("step_type") == "tool" and step.get("state") == "ACTIVE":
                info = step.get("tool_info") or {}
                return f"{step.get('tool_name') or info.get('name') or 'tool'}: {_detail(info.get('parameters'))}"
        elif kind == "result" or "status" in e:
            r = e.get("result") if kind == "result" else e
            self.out.session_id = r.get("conversation_id") or self.out.session_id
            self.out.text = r.get("response") or ""
            if isinstance(r.get("structured_output"), dict):
                self.out.structured = r["structured_output"]
            self.total = r.get("usage") or {}
            if r.get("status") != "SUCCESS":
                self.out.error = str(r.get("error") or r.get("status") or "agy failed")
        return None


class Claude(Stream):
    """Also the base of Grok, which prints the same event family with a few extra types."""

    def __init__(self):
        super().__init__()
        self.messages: dict[str, dict] = {}  # Usage by message: one message arrives as several events.
        self.totalled = False
        self.limit = None  # The kind of limit that refused a request.

    def _count(self, u: dict) -> None:
        read, wrote = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        self.out.usage.add((u.get("input_tokens") or 0) + read + wrote, read, u.get("output_tokens"))

    def finish(self):
        if not self.totalled:  # Interrupted before the final totals. Its output is a minimum; its input is exact.
            for u in self.messages.values():
                self._count(u)
            self.totalled = True
        return super().finish()

    def event(self, e):
        kind = e.get("type")
        if e.get("session_id"):
            self.out.session_id = e["session_id"]
        if kind == "assistant":
            step, message = None, e.get("message") or {}
            own = not e.get("parent_tool_use_id")  # Otherwise, one of its subagents speaks.
            if message.get("id") and isinstance(message.get("usage"), dict):
                u = self.messages[message["id"]] = message["usage"]
                read = sum(u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                if own and read:  # An error comes as a message that read nothing.
                    self.out.usage.context_tokens = read
            for block in (e.get("message") or {}).get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and block.get("text"):
                    self.out.text = block["text"] if own else self.out.text
                elif block.get("type") == "tool_use":
                    step = f"{block.get('name') or 'tool'}: {_detail(block.get('input'))}"
            return step
        if kind == "tool_call" and e.get("subtype") == "started":
            for name, call in (e.get("tool_call") or {}).items():
                if isinstance(call, dict):
                    return f"{name.removesuffix('ToolCall')}: {_detail(call.get('args'))}"
        if kind == "rate_limit_event":
            limit = e.get("rate_limit_info") or {}
            if limit.get("status") == "rejected":
                self.limit, self.out.resets_at = limit.get("rateLimitType"), limit.get("resetsAt")
            elif limit.get("rateLimitType") == self.limit:  # Another kind says nothing of this one: a subagent may use another model.
                self.out.resets_at = None
        if kind == "result":
            if isinstance(e.get("result"), str) and e["result"]:
                self.out.text = e["result"]
            if isinstance(e.get("structured_output"), dict):
                self.out.structured = e["structured_output"]
            if any((e.get("usage") or {}).get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")):
                self._count(e["usage"])
                self.totalled = True  # Stopped, Grok ends with a total of zeros: then the messages say what it spent.
            if e.get("total_cost_usd"):  # Grok says 0 when it does not know.
                self.out.usage.cost_usd = float(e["total_cost_usd"])
                self.out.usage.whole_usd = self.out.usage.cost_usd if "modelUsage" in e else None
                self.out.usage.whole_cost = "modelUsage" in e  # Claude Code: seen with 2.1.358. Its usage is only that of this turn.
            if models := [m for m in (e.get("modelUsage") or {}).values() if isinstance(m, dict)]:
                fresh, read, wrote, output = (sum(m.get(k) or 0 for m in models) for k in (
                    "inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens", "outputTokens"))
                self.out.usage.with_helpers = fresh + read + wrote, read, output
            self.out.error, self.out.status = "", 0  # It goes on when a background subagent ends, with one more result: the last one counts.
            if e.get("is_error"):
                self.out.error = str(e.get("errors") or e.get("result") or e.get("subtype") or "turn failed")
                self.out.status = e.get("api_error_status") or 0
        return None


class Grok(Claude):
    """Seen with 1.0.116."""

    def event(self, e):
        step = super().event(e)
        if e.get("type") == "result":
            usage = self.out.usage
            if usage.with_helpers and any(usage.with_helpers):
                usage.input_tokens, usage.cached_tokens, usage.output_tokens = usage.with_helpers
            # Claude Code gives these for the whole conversation. Grok, only for this turn.
            usage.with_helpers, usage.whole_usd, usage.whole_cost = None, None, False
            if code := re.search(r'"http_status":\s*(\d{3})', "\n".join(map(str, e.get("errors") or []))):
                self.out.status = int(code[1])
        return step


class OpenCode(Stream):
    def event(self, e):
        self.out.session_id = e.get("sessionID") or self.out.session_id
        part = e.get("part") if isinstance(e.get("part"), dict) else {}
        kind = part.get("type")
        if e.get("type") == "error":
            self.out.error = json.dumps(e.get("error") or e.get("message"))
        elif kind == "text":
            self.out.text = part.get("text", "")
        elif kind == "tool":
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            return f"{part.get('tool') or 'tool'}: {_detail(state.get('input'))}"
        elif kind == "step-finish":
            tokens = part.get("tokens") or {}
            cached = (tokens.get("cache") or {}).get("read") or 0
            self.out.usage.add((tokens.get("input") or 0) + cached, cached, tokens.get("output"))
            self.out.usage.context_tokens = (tokens.get("input") or 0) + cached
            if part.get("cost"):
                self.out.usage.cost_usd = (self.out.usage.cost_usd or 0) + float(part["cost"])
        return None


class Copilot(Stream):
    def event(self, e):
        kind, data = e.get("type", ""), e.get("data") or {}
        if kind == "session.start":
            self.out.session_id = data.get("sessionId")
        elif kind == "assistant.message":
            if data.get("content"):
                self.out.text = data["content"]
            self.out.usage.add(output_tokens=data.get("outputTokens"))
        elif kind == "tool.execution_start":
            return f"{data.get('toolName') or 'tool'}: {_detail(data.get('arguments'))}"
        elif kind == "session.error":
            self.out.error = str(data.get("message") or "copilot failed")
            self.out.status = data.get("statusCode") or 0
        elif kind == "result":
            self.out.session_id = e.get("sessionId") or self.out.session_id
        return None

    def usage_file(self, data: dict) -> None:
        """The stream only has output tokens; the file it writes at the end has the rest, per model, since the conversation began."""
        found = [m.get("usage") or {} for m in (data.get("modelMetrics") or {}).values() if isinstance(m, dict)]
        if found:
            self.out.usage = Usage(whole=True)
            for u in found:
                self.out.usage.add(u.get("inputTokens"), u.get("cacheReadTokens"), u.get("outputTokens"))


PARSERS = {"codex": Codex, "copilot": Copilot, "agy": Agy, "claude": Claude, "grok": Grok, "opencode": OpenCode, "text": Stream}
