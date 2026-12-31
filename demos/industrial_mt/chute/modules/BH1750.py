"""Read Bh1750Sim register zero and the climate data from the SQL trigger."""


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        rig = self.context._runtime.hal.sim
        self.sensor = rig.device("i2c", int(data["address"], 16), "sim://sort")
        if self.sensor is None:
            raise ValueError("missing simulated light sensor")
        return {"result": "OK"}

    def call(self, data):
        counts = int.from_bytes(self.sensor.i2c_read(0, 2), "big")
        return {**data["climate"], "lux": counts * self.sensor.LUX_PER_COUNT,
                "sample_s": self.sensor.world.t}

    def destroy(self, data):
        self.sensor = None
        return {"result": "OK"}
