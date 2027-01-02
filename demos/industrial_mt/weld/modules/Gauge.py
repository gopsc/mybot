"""Read a calibrated sample as a numeric daemon slot."""
from demos.industrial_mt.plant import number


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        return {"result": "OK"}

    def call(self, data):
        return {"result": "OK", "v0": number(data["newtons"], 0, 1000),
                "v1": number(data["watts"], 0, 2500), "t": number(data["t"], 0, 3600)}

    safe = destroy = build
