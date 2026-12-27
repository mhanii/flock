"""Choose which account and model does a piece of work.

The person sets the order in [work.<kind>], for normal and for advanced work. Flock keeps that order and
moves on only for a reason: no quota, a paused or busy account, a model that the account does not offer, or a
failure that calls for more power.
When a list runs out, the general one follows, unless the person asked for `only`.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

from flock.adapters import registry
from flock.budget.quota import Quota

_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_ROUTE = re.compile(rf"^(?P<account>[^/\s]+)(?:/(?P<model>(?!\s*-).*?))?(?:@(?P<effort>{'|'.join(_EFFORTS)}))?$")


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
class Candidate:
    route: Route
    fallback: bool = False   # From the general list, not from the one of this kind of work.
    chosen: bool = True      # Written by the person, not derived by raising the effort of another one.


@dataclass(frozen=True)
class Choice:
    route: Route | None
    wake_at: float = 0.0   # When it makes sense to try again, if there is no route.
    reason: str = ""       # Why the accounts before this one were passed over.


def parse(text: str, config: dict) -> Route:
    match = _ROUTE.match(text.strip())
    if not match or match["account"] not in config["accounts"]:
        raise ValueError(f"No entiendo '{text}'. Formato: cuenta/modelo@esfuerzo, con una de estas cuentas: "
                         f"{', '.join(config['accounts']) or 'ninguna'}")
    account = config["accounts"][match["account"]]
    return Route(match["account"], account["tool"], match["model"] or "", match["effort"] or "")


def _stronger(route: Route, known_models: list[str]) -> Route:
    """The same account with more reasoning effort."""
    if registry.get(route.tool).get("efforts"):
        enough = route.effort in _EFFORTS[_EFFORTS.index("high"):]
        return route if enough else Route(route.account, route.tool, route.model, "high")
    higher = re.sub(r"-(low|medium)$", "-high", route.model)
    return Route(route.account, route.tool, higher, route.effort) if higher in known_models else route


class Router:
    def __init__(self, config: dict, quota: Quota):
        self.config, self.quota = config, quota

    def _list(self, kind: str, difficulty: str, stronger: bool, fallback: bool) -> list[Candidate]:
        prefs = self.config["work"].get(kind, {})
        names = prefs.get("advanced") if difficulty == "advanced" else prefs.get("normal")
        derived = stronger
        if not names and difficulty == "advanced":  # Nothing special for hard work: the usual ones, with more effort.
            names, derived = prefs.get("normal"), True
        routes = [parse(n, self.config) for n in names or []]
        if derived:
            routes = [_stronger(r, self.quota.models(r.account)) for r in routes]
        return [Candidate(r, fallback, not derived) for r in routes]

    def candidates(self, kind: str = "general", difficulty: str = "normal", *, escalated: bool = False,
                   override: str | None = None) -> list[Candidate]:
        """Everyone who may do this work, in the person's order."""
        if override:
            found = [Candidate(parse(override, self.config))]
        else:
            # A failed attempt moves normal work to the advanced list, and advanced work to more effort.
            stronger = escalated and difficulty == "advanced"
            difficulty = "advanced" if escalated else difficulty
            found = self._list(kind, difficulty, stronger, False)
            only = found and self.config["work"].get(kind, {}).get("only")
            if kind != "general" and not only:
                found += self._list("general", difficulty, stronger, bool(found))
            if not found:  # Nothing configured: every account, with its CLI's own model.
                found = [Candidate(Route(n, a["tool"], "", ""), False, False) for n, a in self.config["accounts"].items()]
        first: dict[Route, Candidate] = {}
        for c in found:
            if self.config["accounts"][c.route.account].get("enabled", True):
                first.setdefault(c.route, c)
        return list(first.values())

    def pick(self, kind: str = "general", difficulty: str = "normal", *, escalated: bool = False, override: str | None = None,
             busy: dict[str, int] | None = None, skip: set[str] | None = None, refused: set[tuple[str, str]] | None = None,
             avoid_tool: str | None = None, session: tuple[str, bool] | None = None) -> Choice:
        """First candidate with quota and a free slot.

        session is the account that holds a worker's conversation, and whether it was already the stronger one.
        Staying there is cheaper, except when a first failure sends the work to a model the person chose for it.
        avoid_tool gives reviews to another vendor, unless the person decided who reviews.
        refused has the (account, model) pairs that the CLI itself has rejected.
        """
        found = self.candidates(kind, difficulty, escalated=escalated, override=override)
        if not found:
            return Choice(None, 0, "no hay cuentas activas: ejecuta 'flk config'")
        if self.config["quota"]["strategy"] == "balance":
            left = {c.route: self.quota.check(c.route.account, c.route.pool)[3] for c in found}
            found.sort(key=lambda c: (c.fallback, -left[c.route]))
        if avoid_tool and not self.config["work"].get(kind, {}).get("normal"):
            found.sort(key=lambda c: c.route.tool == avoid_tool)
        if session:
            def stays(c: Candidate) -> bool:
                return c.route.account == session[0] and (not escalated or session[1] or not (c.chosen or c.fallback))
            found.sort(key=lambda c: not stays(c))
        wake, reasons, saturated = [], [], False
        for n, c in enumerate(queue := list(found)):
            missing = f"{c.route.account}: {c.route.model} no está entre sus modelos"
            if (c.route.account, c.route.model) in (refused or ()):
                reasons.append(missing)
                continue
            if n < len(found) and not self.quota.offers(c.route.account, c.route.model):
                reasons.append(missing)
                queue.append(c)  # Lists can be out of date: the CLI has the last word, but only when nobody else can.
                continue
            route, limit = c.route, int(self.config["accounts"][c.route.account].get("max_parallel", 2))
            if skip and route.account in skip:
                reasons.append(f"{route.account}: no responde")
                continue
            ok, until, reason, _ = self.quota.check(route.account, route.pool)
            if not ok:
                wake.append(until)
                reasons.append(f"{route.account}: {reason}")
            elif (busy or {}).get(route.account, 0) >= limit:
                saturated = True
                reasons.append(f"{route.account}: ocupada con {limit} agente{'s' if limit > 1 else ''}")
            else:
                return Choice(route, reason="; ".join(dict.fromkeys(r for r in reasons if r != missing)))
        when = time.time() + 2 if saturated else min(wake, default=0.0)
        return Choice(None, when, "; ".join(dict.fromkeys(reasons)))

    def preview(self, task: dict) -> str:
        """Who would do this now, in one line, for a person."""
        choice = self.pick(task["kind"], task["difficulty"], override=task.get("route"))
        if choice.route is None:
            return f"nadie ahora mismo ({choice.reason})"
        return str(choice.route) + (f" ({choice.reason})" if choice.reason else "")
