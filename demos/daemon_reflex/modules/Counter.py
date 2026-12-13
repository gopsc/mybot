"""A software counter shared by foreground actions and a periodic Reflex."""


class Driver:
    def __init__(self, context):
        self.context = context
        self.total = 0

    def build(self, data):
        self.total = 0
        return self.read(data)

    def call(self, data):
        self.context.check()
        self.total += data.get("add", 1)
        return self.read(data)

    def read(self, data):
        return {"result": "OK", "v0": self.total}
