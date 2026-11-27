"""CLI:  bicho [run] | scan | token | init | oui-update   (también `python -m bicho`)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from . import __version__, config as cfgmod, oui

EXAMPLE = Path(__file__).with_name("bicho.example.toml")


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)


async def _run(cfg: dict) -> None:
    from .app import Bicho

    app = Bicho(cfg)
    try:
        await app.serve()
    finally:
        await app.stop()


async def _scan(cfg: dict) -> None:
    from .netutil import NetProbe

    probe = NetProbe()
    net = await probe.network(cfg["discovery"]["subnet"], cfg["discovery"]["allow_large"])
    print(f"Escaneando {net} ...")
    for ip, mac in sorted((await probe.scan(net)).items(), key=lambda kv: tuple(map(int, kv[0].split(".")))):
        print(f"{ip:<16} {mac}  {oui.lookup(mac) or ('(MAC privada)' if oui.is_private(mac) else '')}")


async def _oui_update(cfg: dict) -> None:
    import aiohttp

    dest = Path(cfg["server"]["data_dir"]) / "oui.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60), headers={"User-Agent": f"bicho/{__version__}"}) as s:
            async with s.get("https://standards-oui.ieee.org/oui/oui.csv") as r:
                r.raise_for_status()
                dest.write_bytes(await r.read())
    except (aiohttp.ClientError, OSError) as exc:
        raise RuntimeError(f"no se pudo descargar la lista de fabricantes: {exc}") from None
    print(f"Guardado {dest} ({oui.load_file(dest)} fabricantes)")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bicho", description="Servicio doméstico de control de red")
    p.add_argument("command", nargs="?", default="run", choices=["run", "scan", "token", "init", "oui-update"])
    p.add_argument("-c", "--config", help="ruta a bicho.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=f"bicho {__version__}")
    args = p.parse_args(argv)
    _setup_logging(args.verbose)

    if args.command == "init":
        target = Path("bicho.toml")
        if target.exists():
            print("bicho.toml ya existe; no se sobrescribe.")
            return 1
        target.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        print("Creado bicho.toml. Edítalo y ejecuta: bicho")
        return 0

    cfg = cfgmod.load(args.config)
    if args.command == "token":
        from .app import load_tokens

        data_dir = Path(cfg["server"]["data_dir"])
        data_dir.mkdir(parents=True, exist_ok=True)
        for role, value in load_tokens(data_dir).items():
            print(f"{role}: {value}")
        return 0
    try:
        asyncio.run({"run": _run, "scan": _scan, "oui-update": _oui_update}[args.command](cfg))
    except KeyboardInterrupt:
        print("\nBicho detenido.")
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
