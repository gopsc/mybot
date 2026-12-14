"""Read the simulated rain gauge through the structure's I2C handle."""


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        self.fd = int(data["fd"])
        self.address = int(str(data["address"]), 0)
        return {"result": "OK"}

    def call(self, data):
        raw = self.context.call("i2c_transfer", self.fd, self.address, [], 2)
        if not isinstance(raw, (bytes, list)) or len(raw) != 2:
            return {"result": "ERR", "message": "Rain sensor read failed"}
        return {"result": "OK", "rain_mm_h": (raw[0] * 256 + raw[1]) / 100}

    read = call

    def destroy(self, data):
        return {"result": "OK"}
