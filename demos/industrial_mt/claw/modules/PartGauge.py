"""Drive the manual simulation clock and sample the workpiece every 10 ms."""


class Driver:
    def __init__(self, context):
        self.context = context

    def build(self, data):
        # The HAL clock exposes time. Read-only contact instrumentation needs
        # the native engine because no world-spec device exposes contact pairs.
        rig = self.context._runtime.hal.sim
        if not rig.manual_clock or rig.world.dt != 0.01:
            raise ValueError("PartGauge requires the 10 ms pickup clock")
        self.engine = rig.world._engine
        self.geom = self.engine.model.body_geomadr[self.engine.instances["stock"]]
        self.tick = 0
        return {"result": "OK"}

    def _sample(self):
        e, g = self.engine, self.geom
        d, m = e.data, e.model
        center = d.geom_xpos[g]
        bottom = center[1] - abs(d.geom_xmat[g, 3:6]) @ m.geom_size[g]
        contacts = set()
        for c in d.contact:
            if c.efc_address >= 0 and g in c.geom:
                other = c.geom2 if c.geom1 == g else c.geom1
                contacts.add(m.geom(other).name if other else "floor")
        jaw = e.claw_state()["pick"]
        return {"tick": self.tick, "center": center.tolist(), "clearance": float(bottom),
                "supports": sorted(contacts), "shared_instances": jaw["shared_instances"],
                "jaw_target_rad": float(d.ctrl[e.claws["pick"][0]]),
                "jaw_deg": jaw["opening_deg"], "torque_nm": jaw["torque_nm"]}

    def call(self, data):
        ticks = float(data["ticks"])
        if not ticks.is_integer() or not 1 <= ticks <= 100:
            raise ValueError("ticks must be an integer in [1, 100]")
        history = []
        for _ in range(int(ticks)):
            self.context.check()
            if self.context.call("i2c_transfer", data["fd"], 0x16, [1], 0) != []:
                raise OSError(self.context.call("last_error"))
            self.tick += 1
            history.append(self._sample())
        end = history[-1]
        return {"result": "OK", "history": history, "clearance": end["clearance"],
                "torque": end["torque_nm"], "held": int("stock" in end["shared_instances"])}

    def destroy(self, data):
        self.engine = None
        return {"result": "OK"}
