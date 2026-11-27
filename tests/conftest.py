import copy

import pytest

from bicho import config as cfgmod
from bicho.app import Bicho


def make_config(tmp_path, **overrides):
    cfg = copy.deepcopy(cfgmod.DEFAULTS)
    cfg["server"]["data_dir"] = str(tmp_path)
    cfg["discovery"]["simulate"] = True
    cfg["discovery"]["interval"] = 3600  # los tests lanzan el barrido a mano
    cfg["plugins"]["enabled"] = ["discovery", "presence", "wol", "notify", "router", "agents",
                                 "messaging", "history", "reminders", "scenes", "tools", "digest", "http"]
    cfg["router"] = {"kind": "mock", "poll_interval": 3600}
    for key, value in overrides.items():
        cfg[key] = value
    return cfg


@pytest.fixture
async def bicho(tmp_path):
    app = Bicho(make_config(tmp_path))
    await app.start()
    await app.plugins["discovery"].sweep()  # primer barrido (línea base)
    yield app
    await app.stop()
