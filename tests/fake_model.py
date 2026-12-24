"""A pretend model server that speaks the OpenAI and Anthropic protocols.

The vendors' real CLIs connect to it, so their flags, streams, tools and sessions are tested without an
account or a token. It does what the prompt says: "WRITE name TEXT text" uses the CLI's own tools, and
"REPLY {json}" is the final answer.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading

WRITERS = ("create", "write", "Write", "write_file", "search_replace", "bash", "Bash", "run_terminal_cmd", "run_terminal_command", "shell")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text") or _text(p.get("content") or "") for p in content or [] if isinstance(p, dict))


def _arguments(name: str, schema: dict, file: str, text: str) -> dict:
    """Fill in whatever this CLI calls the path, the text and the command."""
    out = {}
    for key, spec in (schema.get("properties") or {}).items():
        low = key.lower().replace("_", "")
        if low in ("path", "filepath", "targetfile"):
            out[key] = file
        elif low in ("content", "contents", "filetext", "newstring", "newstr"):
            out[key] = text
        elif low in ("oldstring", "oldstr"):
            out[key] = ""
        elif low == "command":
            out[key] = f"printf %s '{text}' > {file}"
        elif key in schema.get("required", []):
            out[key] = {"boolean": False, "integer": 1000, "number": 1000, "array": [], "object": {}}.get(spec.get("type"), "write a file")
    return out


class Fake(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.requests: list[dict] = []
        self.refuse = ""  # When set, every request gets a 429 with this text.
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address) -> None:
        pass  # CLIs drop connections when they exit.

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def answer(self, body: dict) -> dict:
        """{"text": ...} or {"tool": name, "arguments": {...}}"""
        turns = [m for m in body.get("messages", []) if m["role"] != "system"]
        tools = {}
        for t in body.get("tools") or []:
            f = t.get("function", t)
            if f.get("name"):
                tools[f["name"]] = f.get("parameters") or f.get("input_schema") or {}
        everything = "\n".join(_text(m.get("content")) for m in turns if m["role"] == "user")
        start = max((i for i, m in enumerate(turns) if m["role"] == "user" and re.search(r"WRITE|REPLY", _text(m.get("content")))), default=0)
        used = any(m["role"] == "tool" or m.get("tool_calls") or (isinstance(m.get("content"), list) and any(
            p.get("type") in ("tool_use", "tool_result") for p in m["content"])) for m in turns[start + 1:])
        current = _text(turns[start].get("content")) if turns else ""
        order = re.search(r"WRITE (\S+) TEXT (\S+)", current)
        writer = next((w for w in WRITERS if w in tools), None)
        if order and writer and not used:
            return {"tool": writer, "arguments": _arguments(writer, tools[writer], order[1], order[2])}
        reply = re.findall(r"REPLY (\{.*\})", current) or re.findall(r"REPLY (\{.*\})", everything)
        text = reply[-1] if reply else "ok"
        structured = next((n for n in tools if "structured" in n.lower()), None)
        if structured and reply:
            done = any(structured in json.dumps(m) for m in turns[start + 1:])
            if not done:
                return {"tool": structured, "arguments": json.loads(text)}
        return {"text": text}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def _send(self, body: bytes, kind: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self) -> None:
        self._send(b"", "text/plain")

    def do_GET(self) -> None:
        self._send(json.dumps({"object": "list", "data": [{"id": "fake", "object": "model", "owned_by": "x"}]}).encode(), "application/json")

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        self.server.requests.append({"path": self.path, "body": body})
        if self.server.refuse:
            self._send(json.dumps({"error": {"message": self.server.refuse, "type": "limit"}}).encode(), "application/json", 429)
        elif "count_tokens" in self.path:
            self._send(b'{"input_tokens": 10}', "application/json")
        elif "/messages" in self.path:
            self._anthropic(body, self.server.answer(body))
        elif "/chat/completions" in self.path:
            self._openai(body, self.server.answer(body))
        else:
            self._send(b"{}", "application/json", 404)

    def _events(self, events: list[tuple[str | None, object]]) -> None:
        text = "".join((f"event: {name}\n" if name else "") + f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n" for name, data in events)
        self._send(text.encode(), "text/event-stream")

    def _openai(self, body: dict, answer: dict) -> None:
        usage = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110, "prompt_tokens_details": {"cached_tokens": 60}}
        call = [{"index": 0, "id": f"call_{len(self.server.requests)}", "type": "function", "function": {
            "name": answer["tool"], "arguments": json.dumps(answer["arguments"])}}] if "tool" in answer else None
        message = {"role": "assistant", "content": answer.get("text"), **({"tool_calls": call} if call else {})}
        finish, base = "tool_calls" if call else "stop", {"id": "c1", "created": 1, "model": body.get("model", "fake")}
        if not body.get("stream"):
            self._send(json.dumps({**base, "object": "chat.completion", "usage": usage, "choices": [
                {"index": 0, "message": message, "finish_reason": finish}]}).encode(), "application/json")
            return
        chunk = {**base, "object": "chat.completion.chunk"}
        self._events([(None, {**chunk, "choices": [{"index": 0, "delta": message, "finish_reason": None}]}),
                      (None, {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}),
                      (None, {**chunk, "choices": [], "usage": usage}), (None, "[DONE]")])

    def _anthropic(self, body: dict, answer: dict) -> None:
        usage = {"input_tokens": 40, "cache_read_input_tokens": 60, "cache_creation_input_tokens": 0, "output_tokens": 10}
        tool = "tool" in answer
        block = {"type": "tool_use", "id": f"toolu_{len(self.server.requests)}", "name": answer["tool"], "input": answer["arguments"]} if tool else \
            {"type": "text", "text": answer["text"]}
        message = {"id": f"msg_{len(self.server.requests)}", "type": "message", "role": "assistant", "model": body.get("model", "fake"), "content": [block],
                   "stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None, "usage": usage}
        if not body.get("stream"):
            self._send(json.dumps(message).encode(), "application/json")
            return
        empty = {**block, "input": {}} if tool else {**block, "text": ""}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(answer["arguments"])} if tool else {"type": "text_delta", "text": answer["text"]}
        self._events([("message_start", {"type": "message_start", "message": {**message, "content": [], "stop_reason": None}}),
                      ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": empty}),
                      ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": delta}),
                      ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                      ("message_delta", {"type": "message_delta", "delta": {"stop_reason": message["stop_reason"], "stop_sequence": None}, "usage": usage}),
                      ("message_stop", {"type": "message_stop"})])

