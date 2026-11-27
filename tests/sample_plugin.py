from bicho.plugin import Plugin


class Sample(Plugin):
    name = "sample"

    async def start(self):
        self.app.actions.register("sample.hola", lambda quien="mundo": f"hola {quien}", plugin=self.name)


class Broken(Plugin):
    name = "broken"

    async def start(self):
        raise RuntimeError("fallo a propósito")
