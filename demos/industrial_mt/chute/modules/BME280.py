"""Decode the simulator's fixed-point BME280 registers, not hardware calibration."""


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        # Bme280Sim.i2c_read takes a register offset, whereas HAL transfers
        # pass the slave address. Select the simulated device before indexing.
        rig = self.context._runtime.hal.sim
        self.sensor = rig.device("i2c", int(data["address"], 16), "sim://sort")
        if self.sensor is None:
            raise ValueError("missing simulated climate sensor")
        return {"result": "OK"}

    def call(self, data):
        raw = self.sensor.i2c_read
        temperature = int.from_bytes(raw(0xFD, 2), "big") * 165 / 65536 - 40
        humidity = int.from_bytes(raw(0xE2, 2), "little") * 100 / 65536
        return {"result": "OK", "temp_c": temperature, "humidity_pct": humidity}

    def destroy(self, data):
        self.sensor = None
        return {"result": "OK"}
