"""Read back the latest inspection ticket, including its numeric sample ID."""
from demos.industrial_mt.plant import number


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        self.count = 0
        return {"result": "OK"}

    def call(self, data):
        ticket = data.get("ticket", "")
        if not isinstance(ticket, str) or len(ticket) > 80:
            raise ValueError("bad ticket")
        sample = number(data.get("sample", 0), 0, 4096, integer=True)
        self.count += 1
        return {"result": "OK", "sample": sample, "ticket": ticket, "count": self.count}

    safe = destroy = build
