"""MuJoCo inspection head. The caller owns all timing, servo and shutter decisions."""
import json
import math

import mujoco

from pymybot.gain_graph import conjugate, multiply, zyx_quaternion

MODEL = """
<mujoco model="optical inspection">
  <option timestep="0.001" integrator="implicitfast"/>
  <worldbody>
    <geom type="plane" size="1 1 .01"/>
    <site name="mark" pos="0 0 0" size=".003"/>
    <body name="camera" pos="0 0 1">
      <joint name="pivot" type="ball" damping=".002"/>
      <inertial pos="0 0 0" mass=".7" diaginertia=".002 .0025 .003"/>
      <geom type="box" size=".06 .04 .055"/>
      <camera name="inspection"/>
      <site name="main"/>
      <site name="side" quat="1 -1 0 0"/>
      <site name="rear" quat="1 0 0 -1"/>
    </body>
  </worldbody>
  <actuator>
    <motor joint="pivot" gear="1 0 0"/>
    <motor joint="pivot" gear="0 1 0"/>
    <motor joint="pivot" gear="0 0 1"/>
  </actuator>
  <sensor>
    <framequat name="imu0" objtype="site" objname="main"/>
    <framequat name="imu1" objtype="site" objname="side"/>
    <framequat name="imu2" objtype="site" objname="rear"/>
    <gyro name="gyro" site="main"/>
  </sensor>
</mujoco>
"""


def bounded(value, limit):
    if type(value) not in (float, int) or not math.isfinite(value) or abs(value) > limit:
        raise ValueError("invalid torque (N m)")
    return value


class Driver:
    def __init__(self, context):
        self.context = context
        self.data = None

    def build(self, data):
        self.model = mujoco.MjModel.from_xml_string(MODEL)
        self.data = mujoco.MjData(self.model)
        self.tick = self.frames = 0
        self.open = False
        self.data.qpos[:] = zyx_quaternion(.17, -.24, .13)
        mujoco.mj_forward(self.model, self.data)
        return {"result": "OK"}

    def _spot(self):
        # Intersect the optical axis (camera -Z) with the marked plane.
        origin = self.data.cam_xpos[0]
        axis = -self.data.cam_xmat[0].reshape(3, 3)[:, 2]
        mark = self.data.site("mark").xpos
        if axis[2] >= 0:
            raise ValueError("camera no longer faces the inspection plane")
        hit = origin + axis * ((mark[2] - origin[2]) / axis[2])
        return ((hit - mark)[:2] * 1000).tolist()

    def _sample(self):
        obs = []
        for i, name in enumerate(("main", "side", "rear")):
            # MuJoCo reports q_body * M for mount M. Remove M on the right,
            # then express the attitude in the IMU's neutral datum on the left.
            frame = conjugate(self.model.site(name).quat.tolist())
            q = multiply(self.data.sensor(f"imu{i}").data.tolist(), frame)
            bias = (1.2 if i == 0 else 0) + .006 * math.sin(.15 * self.tick + i)
            local = multiply(frame, multiply(q, zyx_quaternion(0, math.radians(bias), 0)))
            obs.append([-x for x in local] if (self.tick // (i + 1)) % 2 else local)
        rate = self.data.sensor("gyro").data.tolist()
        return {"tick": self.tick, "obs": obs, "rate": rate, "speed": math.hypot(*rate),
                "miss_mm": math.hypot(*self._spot()), "frames": self.frames}

    def call(self, data):
        self.context.check()
        keys = set(data) - {"mode"}
        if keys == {"stamp"} and data["stamp"] == 1:
            return {"result": "OK", "tick": self.tick}
        if keys == {"shutter"}:
            if type(data["shutter"]) not in (float, int) or data["shutter"] not in (0, 1):
                raise ValueError("invalid shutter register")
            self.open = bool(data["shutter"])
            return {"result": "OK", "tick": self.tick, "shutter": self.open}
        if not keys:
            return {"result": "OK", "tick": self.tick, "sample": self._sample(),
                    "truth": self.data.qpos.tolist()}
        if keys != {"torque", "disturbance"}:
            raise ValueError("invalid or mixed head registers")
        torque = json.loads(data["torque"])
        if not isinstance(torque, list) or len(torque) != 3:
            raise ValueError("expected three body torques")
        disturbance = bounded(data["disturbance"], .15)
        self.data.ctrl[:] = [bounded(v, .15) for v in torque]
        self.data.body("camera").xfrc_applied[4] = disturbance
        points = [self._spot()] if self.open else []
        for _ in range(10):
            mujoco.mj_step(self.model, self.data)
            if self.open:
                mujoco.mj_forward(self.model, self.data)
                points.append(self._spot())
        if self.open:
            self.frames += 1
        else:
            mujoco.mj_forward(self.model, self.data)
        self.tick += 1
        return {"result": "OK", "next_tick": self.tick, "torque_nm": self.data.ctrl.tolist(),
                "load_nm": disturbance, "exposure_mm": points}

    def safe(self, data):
        self.open = False
        if self.data is not None:
            self.data.ctrl[:] = 0
            self.data.xfrc_applied[:] = 0
        return {"result": "OK"}

    def destroy(self, data):
        self.data = self.model = None
        return {"result": "OK"}
