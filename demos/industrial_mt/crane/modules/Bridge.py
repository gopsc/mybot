"""Bridge crane with two passive swing axes and a telescopic hoist.

The simulated drive accepts horizontal velocities (m/s), a reeving setpoint
(m), and optional external forces (N) on the payload for disturbance tests.
"""

import math

import mujoco


MODEL = """
<mujoco model="bridge">
  <compiler angle="radian"/>
  <option timestep=".002" integrator="implicitfast"/>
  <default>
    <joint type="slide"/>
    <geom type="box" rgba=".25 .40 .57 1"/>
    <velocity kv="200" ctrlrange="-1.3 1.3" forcerange="-55 55"/>
  </default>
  <worldbody>
    <geom type="plane" size="1 1 .02"/>
    <geom pos="0 .77 1" size=".8 .03 .03"/>
    <geom pos="0 -.77 1" size=".8 .03 .03"/>
    <body name="bridge" pos="0 0 1.06">
      <joint name="x" axis="1 0 0" range="-.7 .7"/>
      <geom size=".045 .79 .03" mass="4"/>
      <body name="trolley" pos="0 0 -.16">
        <joint name="y" axis="0 1 0" range="-.7 .7"/>
        <geom pos="0 0 .067" size=".055 .055 .063" mass="2"/>
        <body name="pivot">
          <joint name="swing_x" type="hinge" axis="0 -1 0" damping=".018" range="-.65 .65"/>
          <joint name="swing_y" type="hinge" axis="1 0 0" damping=".018" range="-.65 .65"/>
          <geom type="capsule" fromto="0 0 0 0 0 -.34" size=".006" mass=".015"/>
          <body name="hook">
            <joint name="hoist" axis="0 0 -1" range=".35 .70"/>
            <geom type="capsule" fromto="0 0 0 0 0 .29" size=".004" mass=".01"
                  contype="0" conaffinity="0"/>
            <geom name="load" size=".06 .05 .05" mass="1.4" rgba=".90 .60 .12 1"/>
          </body>
        </body>
      </body>
    </body>
  </worldbody>
  <actuator>
    <velocity joint="x"/>
    <velocity joint="y"/>
    <position joint="hoist" kp="2500" kv="110" ctrlrange=".36 .68" forcerange="-80 80"/>
  </actuator>
</mujoco>
"""
AXES = ("vx", "vy", "length")


def _number(value, lo, hi, key):
    if type(value) not in (int, float) or not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError(f"{key} must be finite and in [{lo}, {hi}]")
    return float(value)


class Driver:
    def __init__(self, context):
        self.context = context
        self.model = self.data = None

    def build(self, data):
        self.model = mujoco.MjModel.from_xml_string(MODEL)
        self.data = mujoco.MjData(self.model)
        self.data.qpos[4] = self.data.ctrl[2] = .60
        mujoco.mj_forward(self.model, self.data)
        return {"result": "OK"}

    def call(self, data):
        self.context.check()
        m, d = self.model, self.data
        if set(data).difference(AXES, {"mode", "name", "ticks", "wind", "down", "alarm"}):
            raise ValueError("Unknown bridge field")
        ticks = _number(data.get("ticks", 0), 0, 25, "ticks")
        alarm = _number(data.get("alarm", 0), 0, 255, "alarm")
        if not ticks.is_integer() or not alarm.is_integer():
            raise ValueError("ticks and alarm must be integers")
        down = _number(data.get("down", 0), 0, 40, "down")
        wind = _number(data.get("wind", 0), -35, 35, "wind")
        ctrl = d.ctrl.copy()
        for i, key in enumerate(AXES):
            if key in data:
                ctrl[i] = _number(data[key], *m.actuator_ctrlrange[i], key)
        d.ctrl[:] = ctrl
        d.body("hook").xfrc_applied[:3] = [wind, 0, -down]
        if ticks:
            mujoco.mj_step(m, d, nstep=20 * int(ticks))
            if any(w.number for w in d.warning):
                raise RuntimeError("MuJoCo bridge warning")
        mujoco.mj_forward(m, d)
        x, y, _, _, length = d.qpos.tolist()
        px, py, pz = d.body("hook").xpos.tolist()
        return {
            "result": "OK", "t": float(d.time), "ctrl": d.ctrl.tolist(),
            "down": down, "wind": wind, "alarm": int(alarm),
            "sample": {
                "tick": round(d.time/.04), "x": x, "y": y, "length": length,
                "px": px, "py": py, "pz": pz, "sx": px-x, "sy": py-y,
                "sway": math.atan2(math.hypot(px-x, py-y), .90-pz),
                "rate": math.hypot(*d.qvel[2:4]), "tension": -float(d.actuator_force[2]),
            },
        }

    def safe(self, data):
        if self.data is not None:
            self.data.ctrl[:2] = 0
            self.data.xfrc_applied[:] = 0
        return {"result": "OK"}

    def destroy(self, data):
        self.model = self.data = None
        return {"result": "OK"}
