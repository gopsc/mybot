"""A trigger polls the press without advancing the clock, then forwards the reading."""


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        return {"result": "OK"}

    def call(self, data):
        self.context.check()
        sample = data["press"]
        return {"result": "OK", "newtons": sample["force_a"] + sample["force_b"],
                "watts": sample["watts"], "t": sample["t"]}

    safe = destroy = build
