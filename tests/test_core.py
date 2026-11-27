import asyncio
from datetime import datetime

import pytest

from bicho.bus import EventBus
from bicho.netutil import normalize_mac, parse_arp
from bicho.rules import Rule, RuleError, parse_condition, render

WINDOWS_ARP = """
Interfaz: 192.168.178.20 --- 0x4
  Dirección de Internet          Dirección física      Tipo
  192.168.178.1         3c-a6-2f-aa-bb-cc     dinámico
  192.168.178.31        a2-11-22-33-44-31     dinámico
  192.168.178.255       ff-ff-ff-ff-ff-ff     estático
  224.0.0.22            01-00-5e-00-00-16     estático
"""
MAC_ARP = """? (192.168.1.1) at a:b:c:d:e:f on en0 ifscope [ethernet]
? (192.168.1.20) at (incomplete) on en0 ifscope [ethernet]
fritz.box (192.168.1.2) at 3c:a6:2f:0:0:1 on en0 ifscope [ethernet]"""
LINUX_PROC = """IP address       HW type     Flags       HW address            Mask     Device
192.168.1.1      0x1         0x2         3c:a6:2f:aa:bb:cc     *        eth0
192.168.1.9      0x1         0x0         00:00:00:00:00:00     *        eth0
"""


def test_normalize_mac():
    assert normalize_mac("AA-BB-CC-0-1-2") == "aa:bb:cc:00:01:02"
    assert normalize_mac("aabbcc001122") == "aa:bb:cc:00:11:22"
    assert normalize_mac("nope") is None
    assert normalize_mac("aa:bb:cc:dd:ee") is None


def test_parse_arp_windows_de():
    assert parse_arp(WINDOWS_ARP) == {"192.168.178.1": "3c:a6:2f:aa:bb:cc", "192.168.178.31": "a2:11:22:33:44:31"}


def test_parse_arp_macos_and_linux():
    assert parse_arp(MAC_ARP) == {"192.168.1.1": "0a:0b:0c:0d:0e:0f", "192.168.1.2": "3c:a6:2f:00:00:01"}
    assert parse_arp(LINUX_PROC) == {"192.168.1.1": "3c:a6:2f:aa:bb:cc"}


async def test_bus_patterns_and_error_isolation():
    bus, got = EventBus(), []
    bus.subscribe("device.*", lambda e: got.append(e.topic))

    def boom(e):
        raise RuntimeError("x")

    bus.subscribe("*", boom)
    bus.publish("device.new", {})
    bus.publish("net.down", {})
    await bus.drain()
    assert got == ["device.new"]


def ctx(data=None, hhmm="12:00", weekday="mon"):
    return {"topic": "t", "data": data or {}, "now": {"hhmm": hhmm, "weekday": weekday, "hour": int(hhmm[:2])}}


def test_conditions():
    assert parse_condition("data.baseline == false")(ctx({"baseline": False}))
    assert not parse_condition("data.baseline == false")(ctx({"baseline": True}))
    assert parse_condition("data.vendor contains apple")(ctx({"vendor": "Apple, Inc."}))
    assert parse_condition("now.weekday in mon,tue")(ctx())
    assert parse_condition("now.weekday not in sat,sun")(ctx())
    assert parse_condition("data.loss > 5")(ctx({"loss": 7.5}))
    assert not parse_condition("data.loss > 5")(ctx({}))
    assert parse_condition("data.x exists")(ctx({"x": 0}))
    assert parse_condition("data.y missing")(ctx())


def test_time_window_wraps_midnight():
    night = parse_condition("time between 23:00-06:00")
    assert night(ctx(hhmm="23:30")) and night(ctx(hhmm="02:00"))
    assert not night(ctx(hhmm="12:00"))
    day = parse_condition("time between 08:00-18:00")
    assert day(ctx(hhmm="08:00")) and not day(ctx(hhmm="18:00"))


def test_condition_rejects_code():
    with pytest.raises(RuleError):
        parse_condition("__import__('os').system('x')")


def test_render_templates():
    out = render({"m": "{data.name} en {data.ip}", "n": 3, "l": ["{topic}"]}, {"data": {"name": "TV", "ip": "1.2.3.4"}, "topic": "x"})
    assert out == {"m": "TV en 1.2.3.4", "n": 3, "l": ["x"]}


def test_rule_validation():
    with pytest.raises(RuleError):
        Rule.from_config({"name": "x", "on": "a", "do": [{"nope": 1}]})
    with pytest.raises(RuleError):
        Rule.from_config({"name": "x", "do": [{"action": "a"}]})


async def test_rule_fires_and_cooldown(bicho):
    calls = []
    bicho.actions.register("test.act", lambda msg: calls.append(msg))
    bicho.config["rules"] = []
    bicho.rules.rules.append(Rule.from_config({
        "name": "t", "on": "x.*", "where": ["data.n >= 2"], "cooldown": 60,
        "do": [{"action": "test.act", "msg": "n={data.n}"}],
    }))
    bicho.bus.publish("x.a", {"n": 1})
    bicho.bus.publish("x.b", {"n": 5})
    await bicho.bus.drain()
    bicho.bus.publish("x.c", {"n": 9})  # dentro del cooldown
    await bicho.bus.drain()
    assert calls == ["n=5"]


async def test_rule_time_window_uses_clock(bicho):
    calls = []
    bicho.actions.register("test.act", lambda: calls.append(1))
    bicho.rules.rules.append(Rule.from_config({"name": "n", "on": "ping", "where": ["time between 23:00-06:00"],
                                                "do": [{"action": "test.act"}]}))
    bicho.rules.clock = lambda: datetime(2026, 11, 27, 12, 0)
    bicho.bus.publish("ping", {})
    await bicho.bus.drain()
    assert calls == []
    bicho.rules.clock = lambda: datetime(2026, 11, 27, 23, 45)
    bicho.bus.publish("ping", {})
    await bicho.bus.drain()
    assert calls == [1]


async def test_rules_do_not_loop_on_action_events(bicho):
    triggers = []
    bicho.actions.register("test.act", lambda t: triggers.append(t))
    bicho.rules.rules.append(Rule.from_config({"name": "loop", "on": "*", "do": [{"action": "test.act", "t": "{topic}"}]}))
    bicho.bus.publish("something", {})
    for _ in range(3):  # deja que se propaguen los eventos action.called / rule.fired que genera la propia regla
        await bicho.bus.drain()
        await asyncio.sleep(0.02)
    assert "something" in triggers
    assert not [t for t in triggers if t.startswith(("action.", "rule."))]
