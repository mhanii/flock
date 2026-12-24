"""Choose which account and model runs a turn, given roles, escalation, load and remaining quota."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

from flock.adapters import registry
from flock.budget.quota import Quota

_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_ROUTE = re.compile(rf"^(?P<account>[^/\s]+)(?:/(?P<model>.*?))?(?:@(?P<effort>{'|'.join(_EFFORTS)}))?$")


@dataclass(frozen=True)
class Route:
    account: str
    tool: str
    model: str
    effort: str

    @property
    def pool(self) -> str:
        return registry.pool_for(self.tool, self.model)

    def __str__(self) -> str:
        return self.account + (f"/{self.model}" if self.model else "") + (f"@{self.effort}" if self.effort else "")


@dataclass(frozen=True)
class Choice:
    route: Route | None
    wake_at: float = 0.0   # When it makes sense to try again, if there is no route.
    reason: str = ""


def parse(text: str, config: dict) -> Route:
    match = _ROUTE.match(text.strip())
    if not match or match["account"] not in config["accounts"]:
        raise ValueError(f"Ruta no válida '{text}'. Formato: cuenta/modelo@esfuerzo")
    account = config["accounts"][match["account"]]
    return Route(match["account"], account["tool"], match["model"] or "", match["effort"] or "")


def _stronger(route: Route, known_models: list[str]) -> Route:
    """Without explicit escalated routes, keep the account and raise the reasoning effort."""
    if registry.get(route.tool).get("efforts"):
        return Route(route.account, route.tool, route.model, "high")
    higher = re.sub(r"-(low|medium)$", "-high", route.model)
    return Route(route.account, route.tool, higher, route.effort) if higher in known_models else route


class Router:
    def __init__(self, config: dict, quota: Quota):
        self.config, self.quota = config, quota

    def routes(self, kind: str = "default", role: str | None = None, *, escalated: bool = False,
               override: str | None = None) -> list[Route]:
        """Candidates in order. `kind` is default, planner or critic."""
        table, own = self.config["routes"], self.config["roles"].get(role or "", {})
        if override:
            names = [override]
        elif escalated and (own.get("escalated") or (not own.get("route") and table.get("escalated"))):
            names = own.get("escalated") or table["escalated"]
            escalated = False
        elif kind != "default":
            names, escalated = table.get(kind) or table["default"], False
        else:
            names = own.get("route") or table["default"]
        routes = [parse(n, self.config) for n in names]
        if not routes:  # No routes configured: every enabled account with its CLI's default model.
            routes = [Route(n, a["tool"], (a.get("models") or [""])[0], "")
                      for n, a in self.config["accounts"].items()]
        if escalated:
            routes = [_stronger(r, self.quota.models(r.account)) for r in routes]
        return [r for r in routes if self.config["accounts"][r.account].get("enabled", True)]

    def pick(self, kind: str = "default", role: str | None = None, *, escalated: bool = False,
             override: str | None = None, busy: dict[str, int] | None = None, skip: set[str] | None = None,
             avoid_tool: str | None = None, prefer: str | None = None) -> Choice:
        """First candidate with quota and a free slot. Reviewers use avoid_tool to get a second opinion
        from another vendor when there is one; prefer keeps a worker on the account that holds its session."""
        routes = self.routes(kind, role, escalated=escalated, override=override)
        if not routes:
            return Choice(None, 0, "no hay cuentas activas: ejecuta 'flk setup'")
        usable, wake, reasons, saturated = [], [], [], False
        for route in routes:
            if skip and route.account in skip:
                reasons.append(f"{route.account}: no disponible")
                continue
            ok, until, reason, left = self.quota.check(route.account, route.pool)
            if not ok:
                wake.append(until)
                reasons.append(f"{route.account}: {reason}")
                continue
            limit = int(self.config["accounts"][route.account].get("max_parallel", 2))
            if (busy or {}).get(route.account, 0) >= limit:
                saturated = True
                reasons.append(f"{route.account}: ya tiene {limit} agentes en marcha")
                continue
            usable.append((route, left))
        if not usable:
            when = time.time() + 2 if saturated else min(wake, default=0.0)
            return Choice(None, when, "; ".join(dict.fromkeys(reasons)))
        if self.config["quota"]["strategy"] == "balance":
            usable.sort(key=lambda item: -item[1])
        if avoid_tool:
            usable.sort(key=lambda item: item[0].tool == avoid_tool)
        if prefer:
            usable.sort(key=lambda item: item[0].account != prefer)
        return Choice(usable[0][0])
