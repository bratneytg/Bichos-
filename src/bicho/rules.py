"""Motor de reglas: "cuando pase X, si se cumple Y, haz Z".

Las reglas viven en bicho.toml:

    [[rules]]
    name = "Wifi de invitados fuera de horario"
    on = "time.at.23:00"                 # topic o patrón (fnmatch); puede ser una lista
    where = ["now.weekday in mon,tue,wed,thu,fri"]
    do = [{ action = "wifi.disable", network = "guest" }]
    cooldown = 60                        # segundos mínimos entre disparos (opcional)

Las condiciones NO usan eval: se interpretan con un parser propio y acotado.
Los textos de `do` admiten plantillas `{data.name}`, `{topic}`, `{now.hhmm}`.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any, Callable

from .bus import Event

if TYPE_CHECKING:  # pragma: no cover
    from .app import Bicho

log = logging.getLogger("bicho.rules")

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAX_PER_MINUTE = 20  # freno anti-bucles por regla


class RuleError(ValueError):
    pass


BUILTIN_RULES: list[dict[str, Any]] = [
    {
        "name": "Aviso de dispositivo desconocido",
        "on": "device.new",
        "where": ["data.baseline == false"],
        "do": [
            {
                "action": "notify.send",
                "title": "Dispositivo nuevo en tu red",
                "message": "{data.display_name} ({data.ip}) {data.vendor}. Márcalo como de confianza si es tuyo.",
                "priority": "high",
            }
        ],
    },
    {
        "name": "Aviso de puerto nuevo abierto",
        "on": "device.ports_opened",
        "do": [
            {
                "action": "notify.send",
                "title": "Un dispositivo abrió un puerto nuevo",
                "message": "{data.display_name} ({data.ip}) ahora acepta conexiones en: {data.opened}",
            }
        ],
    },
    {
        "name": "Aviso de posible suplantación del router",
        "on": "net.gateway_changed",
        "do": [
            {
                "action": "notify.send",
                "title": "Posible suplantación del router",
                "message": "Otro equipo ({data.mac}) está usando la IP del router {data.ip}. Revisa tu red.",
                "priority": "urgent",
            }
        ],
    },
    {
        "name": "Aviso de caída de Internet",
        "on": "net.down",
        "do": [{"action": "notify.send", "title": "Internet caído", "message": "{data.reason}"}],
    },
    {
        "name": "Aviso de recuperación de Internet",
        "on": "net.up",
        "do": [{"action": "notify.send", "title": "Internet restablecido", "message": "Caído {data.down_for}s"}],
    },
]


def _path(ctx: dict[str, Any], dotted: str) -> Any:
    cur: Any = ctx
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _literal(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return text.strip("'\"")


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.lower() == b.lower()
    return a == b


_TIME_RE = re.compile(r"^time\s+between\s+(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})$")
_EXISTS_RE = re.compile(r"^([A-Za-z_][\w.]*)\s+(exists|missing)$")
_OP_RE = re.compile(r"^([A-Za-z_][\w.]*)\s*(==|!=|>=|<=|>|<|\s+not in\s+|\s+in\s+|\s+contains\s+)\s*(.+)$")


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def parse_condition(text: str) -> Callable[[dict[str, Any]], bool]:
    text = text.strip()
    m = _TIME_RE.match(text)
    if m:
        start, end = _minutes(m.group(1)), _minutes(m.group(2))

        def in_window(ctx: dict[str, Any]) -> bool:
            now = _minutes(ctx["now"]["hhmm"])
            return start <= now < end if start <= end else now >= start or now < end

        return in_window

    m = _EXISTS_RE.match(text)
    if m:
        path, kind = m.groups()
        return lambda ctx: (_path(ctx, path) is not None) == (kind == "exists")

    m = _OP_RE.match(text)
    if not m:
        raise RuleError(f"condición no válida: {text!r}")
    path, op, raw = m.group(1), m.group(2).strip(), m.group(3).strip()

    if op in ("in", "not in"):
        items = [i.strip().strip("'\"").lower() for i in raw.split(",")]
        want = op == "in"
        return lambda ctx: (str(_path(ctx, path)).lower() in items) == want
    value = _literal(raw)
    if op == "contains":
        return lambda ctx: str(value).lower() in str(_path(ctx, path) or "").lower()
    if op == "==":
        return lambda ctx: _same(_path(ctx, path), value)
    if op == "!=":
        return lambda ctx: not _same(_path(ctx, path), value)

    def compare(ctx: dict[str, Any]) -> bool:
        actual = _path(ctx, path)
        try:
            a, b = float(actual), float(value)
        except (TypeError, ValueError):
            return False
        return {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]

    return compare


_TPL = re.compile(r"\{([A-Za-z_][\w.]*)\}")


def render(value: Any, ctx: dict[str, Any]) -> Any:
    if isinstance(value, str):
        return _TPL.sub(lambda m: str(v) if (v := _path(ctx, m.group(1))) is not None else "", value)
    if isinstance(value, dict):
        return {k: render(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    return value


@dataclass
class Rule:
    name: str
    on: list[str]
    where: list[Callable[[dict[str, Any]], bool]]
    do: list[dict[str, Any]]
    cooldown: float = 0.0
    last_fired: float = 0.0
    fired: deque = field(default_factory=lambda: deque(maxlen=MAX_PER_MINUTE))

    @classmethod
    def from_config(cls, raw: dict[str, Any]) -> "Rule":
        name = str(raw.get("name") or raw.get("on"))
        on = raw.get("on")
        on = [on] if isinstance(on, str) else list(on or [])
        if not on:
            raise RuleError(f"regla {name!r} sin 'on'")
        do = raw.get("do") or []
        if not do or any("action" not in step for step in do):
            raise RuleError(f"regla {name!r}: cada paso de 'do' necesita 'action'")
        where = [parse_condition(c) for c in raw.get("where", [])]
        return cls(name, on, where, do, float(raw.get("cooldown", 0)))


class RulesEngine:
    def __init__(self, app: "Bicho") -> None:
        self.app = app
        self.rules: list[Rule] = []
        self.clock: Callable[[], datetime] = datetime.now  # inyectable en tests

    def load(self) -> None:
        raws = list(BUILTIN_RULES) if self.app.config.get("builtin_rules", True) else []
        raws += self.app.config.get("rules", [])
        for raw in raws:
            try:
                self.rules.append(Rule.from_config(raw))
            except (RuleError, KeyError) as exc:
                log.error("regla ignorada: %s", exc)
        self.app.bus.subscribe("*", self._on_event)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": r.name, "on": r.on, "steps": [s["action"] for s in r.do], "cooldown": r.cooldown}
            for r in self.rules
        ]

    async def _on_event(self, event: Event) -> None:
        if event.topic.startswith(("rule.", "action.")):
            return  # evita bucles: las reglas no reaccionan a sí mismas
        for rule in self.rules:
            if any(fnmatchcase(event.topic, p) for p in rule.on):
                await self._maybe_fire(rule, event)

    async def _maybe_fire(self, rule: Rule, event: Event) -> None:
        now = self.clock()
        ctx = {
            "topic": event.topic,
            "data": event.data,
            "now": {"hhmm": now.strftime("%H:%M"), "weekday": DAYS[now.weekday()], "hour": now.hour},
        }
        try:
            if not all(cond(ctx) for cond in rule.where):
                return
        except Exception:
            log.exception("error evaluando la regla %s", rule.name)
            return
        t = time.monotonic()
        if rule.cooldown and rule.last_fired and t - rule.last_fired < rule.cooldown:
            return
        while rule.fired and t - rule.fired[0] > 60:
            rule.fired.popleft()
        if len(rule.fired) >= MAX_PER_MINUTE:
            log.warning("regla %s frenada: demasiados disparos por minuto", rule.name)
            return
        rule.fired.append(t)
        rule.last_fired = t
        self.app.bus.publish("rule.fired", {"rule": rule.name, "trigger": event.topic})
        for step in rule.do:
            params = render({k: v for k, v in step.items() if k != "action"}, ctx)
            try:
                await self.app.actions.call(step["action"], **params)
            except Exception as exc:
                log.warning("regla %s: fallo en %s: %s", rule.name, step["action"], exc)
                self.app.bus.publish("rule.error", {"rule": rule.name, "action": step["action"], "error": str(exc)})
                break
