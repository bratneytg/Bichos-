"""Presencia: ¿quién está en casa? Agrupa dispositivos por persona.

    [presence.people]
    Ana = ["pixel-9", "aa:bb:cc:dd:ee:ff"]   # nombres, IPs o MACs

También cuentan los dispositivos cuyo campo `owner` sea el nombre de la persona.
Eventos: person.arrived, person.left, home.occupied, home.empty
"""

from __future__ import annotations

from ..plugin import Plugin


class Presence(Plugin):
    name = "presence"

    async def start(self) -> None:
        self.people: dict[str, list[str]] = {k: list(v) for k, v in (self.cfg.get("people") or {}).items()}
        self.state: dict[str, bool] = {}
        self.ready = False
        bus = self.app.bus
        bus.subscribe("discovery.sweep", self._on_sweep)
        for topic in ("device.online", "device.offline", "device.updated"):
            bus.subscribe(topic, self._on_change)
        self.app.actions.register("presence.who", self.who, "Quién está en casa y con qué dispositivos", self.name)

    def _names(self) -> set[str]:
        owners = {d.owner for d in self.app.registry.devices.values() if d.owner}
        return set(self.people) | owners

    def _devices_of(self, person: str):
        reg = self.app.registry
        found = {d.mac: d for ref in self.people.get(person, []) if (d := reg.find(ref))}
        found.update({d.mac: d for d in reg.devices.values() if d.owner == person})
        return list(found.values())

    def who(self) -> dict:
        return {
            p: {"home": any(d.online for d in self._devices_of(p)), "devices": [d.display_name for d in self._devices_of(p)]}
            for p in sorted(self._names())
        }

    def _on_sweep(self, event) -> None:
        if not self.ready:  # primer barrido: fija el estado inicial sin anunciar nada
            self.state = {p: v["home"] for p, v in self.who().items()}
            self.ready = True
        else:
            self._recompute()

    def _on_change(self, event) -> None:
        if self.ready:
            self._recompute(event.data.get("display_name"))

    def _recompute(self, via: str | None = None) -> None:
        before = any(self.state.values())
        for person, info in self.who().items():
            home, prev = info["home"], self.state.get(person)
            if prev is None or home != prev:
                self.state[person] = home
                if prev is not None or home:
                    self.app.bus.publish("person.arrived" if home else "person.left", {"person": person, "device": via or ""})
        after = any(self.state.values())
        if self.state and after != before:
            self.app.bus.publish("home.occupied" if after else "home.empty", {"people": [p for p, h in self.state.items() if h]})


PLUGIN = Presence
