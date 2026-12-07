"""Timer table for demo pacing: ``t0.ms`` sleeps on the owner thread."""
class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        return {"result": "OK"}

    def call(self, data):
        try:
            milliseconds = float(data.get("ms", 0))
        except (TypeError, ValueError):
            return {"result": "ERR", "message": "ms must be a number"}
        if milliseconds > 0:
            self.context.call("sleep_ms", milliseconds)
        return {"result": "OK"}

    def destroy(self, data):
        return {"result": "OK"}