"""Wake-on-LAN: enciende PCs, consolas o NAS de la red desde Bicho."""

from __future__ import annotations

import socket

from ..context import ActionError
from ..netutil import normalize_mac
from ..plugin import Plugin


def magic_packet(mac: str) -> bytes:
    norm = normalize_mac(mac)
    if not norm:
        raise ValueError(f"MAC no válida: {mac}")
    return b"\xff" * 6 + bytes.fromhex(norm.replace(":", "")) * 16


class WakeOnLan(Plugin):
    name = "wol"

    async def start(self) -> None:
        self.app.actions.register("wol.wake", self.wake, "Enciende un dispositivo (nombre, IP o MAC)", self.name)

    def wake(self, device: str) -> dict:
        dev = self.app.registry.find(device)
        mac = dev.mac if dev else normalize_mac(device)
        if not mac:
            raise ActionError(f"no conozco el dispositivo ni es una MAC: {device}")
        packet = magic_packet(mac)
        targets = {"255.255.255.255", self.app.services.get("broadcast", "255.255.255.255")}
        sent = []
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for target in sorted(targets):
                try:
                    s.sendto(packet, (target, 9))
                    sent.append(target)
                except OSError as exc:
                    self.log.warning("WoL a %s falló: %s", target, exc)
        if not sent:
            raise ActionError("no se pudo enviar el paquete (¿sin red?)")
        return {"mac": mac, "sent_to": sent}


PLUGIN = WakeOnLan
