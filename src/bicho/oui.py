"""Fabricante a partir de la MAC (OUI).

Solo se incluyen unos pocos prefijos seguros. Para cobertura completa descarga
la lista oficial con `bicho oui-update` (guarda `data/oui.csv`, formato IEEE).
"""

from __future__ import annotations

import csv
from pathlib import Path

_BUILTIN = {
    "B827EB": "Raspberry Pi",
    "DCA632": "Raspberry Pi",
    "E45F01": "Raspberry Pi",
    "28CDC1": "Raspberry Pi",
    "D83ADD": "Raspberry Pi",
    "005056": "VMware",
    "000C29": "VMware",
    "080027": "VirtualBox",
    "525400": "QEMU/KVM",
    "00040E": "AVM (Fritz!Box)",
    "3CA62F": "AVM (Fritz!Box)",
    "C80E14": "AVM (Fritz!Box)",
}

_table: dict[str, str] = dict(_BUILTIN)


def load_file(path: str | Path) -> int:
    """Carga un CSV IEEE (Registry,Assignment,Organization Name,...). Devuelve nº de entradas."""
    path = Path(path)
    if not path.exists():
        return 0
    n = 0
    with path.open(newline="", encoding="utf-8", errors="replace") as fh:
        reader = csv.reader(fh)
        next(reader, None)  # cabecera
        for row in reader:
            if len(row) >= 3 and len(row[1]) == 6:
                _table[row[1].upper()] = row[2].strip()
                n += 1
    return n


def lookup(mac: str) -> str | None:
    key = mac.replace(":", "").replace("-", "").upper()[:6]
    return _table.get(key)


def is_private(mac: str) -> bool:
    """MAC aleatoria/privada (bit 'localmente administrada'): móviles modernos la usan por red wifi."""
    try:
        return bool(int(mac.split(":")[0], 16) & 0x02)
    except (ValueError, IndexError):
        return False
