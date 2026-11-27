"""Carga de configuración TOML con valores por defecto y expansión de ${VARIABLES}."""

from __future__ import annotations

import copy
import os
import re
import tomllib
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "server": {"host": "0.0.0.0", "port": 8787, "data_dir": "data", "tls_cert": "", "tls_key": ""},
    "plugins": {
        "enabled": ["discovery", "presence", "health", "wol", "notify", "router", "agents", "scheduler",
                    "messaging", "history", "reminders", "scenes", "tools", "digest", "http"],
    },
    "discovery": {
        "interval": 60,
        "offline_after": 240,
        "subnet": "auto",
        "gateway": "auto",
        "ssdp": True,
        "mdns": True,
        "probe_ports": True,
        "allow_large": False,
        "simulate": False,
    },
    "health": {"interval": 30, "targets": ["gateway", "1.1.1.1"], "down_after": 3},
    "router": {"kind": "none", "poll_interval": 60},
    "notify": {},
    "presence": {"people": {}},
    "rules": [],
    "scenes": [],
    "builtin_rules": True,
}

_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _expand(value: Any) -> Any:
    """Sustituye ${VAR} por variables de entorno para no guardar secretos en el archivo."""
    if isinstance(value, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def find_config(explicit: str | None = None) -> Path | None:
    candidates = [explicit, os.environ.get("BICHO_CONFIG"), "bicho.toml", Path.home() / ".config/bicho/bicho.toml"]
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c)
    return None


def load(path: str | Path | None = None) -> dict[str, Any]:
    cfg_path = find_config(str(path) if path else None)
    user: dict[str, Any] = {}
    if cfg_path:
        with cfg_path.open("rb") as fh:
            user = tomllib.load(fh)
    cfg = _expand(_merge(DEFAULTS, user))
    cfg["_path"] = str(cfg_path) if cfg_path else None
    return cfg
