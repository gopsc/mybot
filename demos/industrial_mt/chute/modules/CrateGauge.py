"""Clock pulses and passive sensing for two dynamic cartons."""


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        # Read-only contact instrumentation. The I2C clock advances the native
        # solver, while every motor target comes from Servo via the PWM board.
        rig = self.context._runtime.hal.sim
        if not rig.manual_clock or rig.world.dt != 0.01:
            raise ValueError("CrateGauge requires the 10 ms sorting clock")
        self.world = rig.world
        e = self.world._engine
        self.geoms = {key: int(e.model.body_geomadr[e.instances[key]]) for key in ("light", "heavy")}
        return {"result": "OK"}

    def _sample(self, g):
        e = self.world._engine
        d = e.data
        contacts = set()
        for c in d.contact:
            if c.efc_address >= 0 and g in c.geom:
                other = c.geom2 if c.geom1 == g else c.geom1
                contacts.add(e.model.geom(other).name if other else "floor")
        return {"center": d.geom_xpos[g].tolist(), "touching": sorted(contacts),
                "upright": float(d.geom_xmat[g, 4])}

    def call(self, data):
        ticks = float(data["ticks"])
        if not ticks.is_integer() or not 1 <= ticks <= 100:
            raise ValueError("ticks must be an integer in [1, 100]")
        history = []
        for _ in range(int(ticks)):
            self.context.check()
            if self.context.call("i2c_transfer", data["fd"], 0x16, [1], 0) != []:
                raise OSError(self.context.call("last_error"))
            history.append({key: self._sample(g) for key, g in self.geoms.items()})
        return {"result": "OK", "tick": round(self.world.t / self.world.dt),
                "history": history}

    def destroy(self, data):
        self.world = None
        return {"result": "OK"}
