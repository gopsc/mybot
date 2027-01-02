"""6R arm and two sliding finger pads. SI units except for the millisecond clock.

Approximate link inertias and joint servos for simulation. All motion profiles,
pick/transfer/release decisions and fault handling are supplied by the caller.
"""

import math

import mujoco
import numpy as np


MODEL = """
<mujoco model="palletizer">
  <compiler angle="radian"/>
  <option timestep=".001" integrator="implicitfast" cone="elliptic" impratio="50"/>
  <default>
    <joint armature=".045" damping=".12"/>
    <geom type="box" solref=".005 1" friction="1.2 .005 .0001"/>
    <position kp="1500" kv="22" forcerange="-40 40" inheritrange="1"/>
    <default class="arm">
      <geom type="capsule" size=".023" contype="2" conaffinity="1" rgba=".1 .42 .7 1"/>
    </default>
    <default class="pad">
      <joint type="slide" range="-.001 .022" armature=".005"/>
      <geom type="box" size=".018 .006 .018" mass=".035" condim="4" priority="1"
            friction="2 .01 .0001" rgba=".15 .18 .2 1"/>
      <position kp="3500" kv="25" forcerange="-12 12"/>
    </default>
  </default>
  <worldbody>
    <geom name="table" type="plane" size=".7 .7 .02"/>
    <geom name="pallet" pos=".145 .34 .015" size=".115 .081 .015" rgba=".6 .4 .15 1"/>
    <body name="tower" gravcomp="1">
      <joint name="yaw" axis="0 0 1" range="-1.5 1.5"/>
      <geom class="arm" fromto="0 0 .04 0 0 .26" size=".036" mass="1"/>
      <body pos="0 0 .26" gravcomp="1">
        <joint name="shoulder" axis="0 -1 0" range="-.1 1.6"/>
        <geom class="arm" fromto="0 0 0 .28 0 0" mass=".45"/>
        <body pos=".28 0 0" gravcomp="1">
          <joint name="elbow" axis="0 -1 0" range="-2.4 -.2"/>
          <geom class="arm" fromto="0 0 0 .28 0 0" mass=".35"/>
          <body pos=".28 0 0" gravcomp="1">
            <joint name="pitch" axis="0 -1 0" range="-1.6 1.6"/>
            <joint name="roll" axis="1 0 0" range="-1 1"/>
            <joint name="turn" axis="0 0 1" range="-1.6 1.6"/>
            <geom class="arm" fromto="0 0 0 0 0 -.053" mass=".15"/>
            <geom name="palm" pos="0 0 -.065" size=".019 .057 .012" mass=".08"/>
            <site name="tcp" pos="0 0 -.11"/>
            <body pos="0 .046 -.11" gravcomp="1">
              <joint class="pad" name="left" axis="0 -1 0"/>
              <geom class="pad" name="left"/>
              <geom type="box" pos="0 0 .026" size=".012 .004 .01" mass=".006"/>
            </body>
            <body pos="0 -.046 -.11" gravcomp="1">
              <joint class="pad" name="right" axis="0 1 0"/>
              <geom class="pad" name="right"/>
              <geom type="box" pos="0 0 .026" size=".012 .004 .01" mass=".006"/>
            </body>
          </body>
        </body>
      </body>
    </body>
    <body name="A" pos=".36 -.11 .025">
      <freejoint/>
      <geom name="A" size=".025 .025 .025" mass=".08" rgba=".95 .6 .1 1"/>
    </body>
    <body name="B" pos=".36 .11 .025">
      <freejoint/>
      <geom name="B" size=".025 .025 .025" mass=".08" rgba=".12 .75 .38 1"/>
    </body>
  </worldbody>
  <actuator>
    <position joint="yaw" kv="31"/>
    <position joint="shoulder" kv="34"/>
    <position joint="elbow" kv="26"/>
    <position joint="pitch"/>
    <position joint="roll"/>
    <position joint="turn"/>
    <position class="pad" joint="left"/>
    <position class="pad" joint="right"/>
  </actuator>
</mujoco>
"""
AXES = ("yaw", "shoulder", "elbow", "pitch", "roll", "turn", "grip", "grip")


def _bounded(value, lo, hi, key):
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
        # The free joints retain their MJCF initial positions.
        self.data.qpos[:6] = [0, .93436402, -1.65699999, .72263597, 0, 0]
        self.data.ctrl[:] = self.data.qpos[:8]
        mujoco.mj_forward(self.model, self.data)
        return {"result": "OK"}

    def call(self, data):
        self.context.check()
        m, d = self.model, self.data
        if set(data).difference(AXES, {"mode", "name", "ms", "tag"}):
            raise ValueError("Unknown palletizer field")
        ms = _bounded(data.get("ms", 0), 0, 1000, "ms")
        tag = _bounded(data.get("tag", 0), 0, 65535, "tag")
        if not ms.is_integer() or not tag.is_integer():
            raise ValueError("ms and tag must be integers")
        ctrl = d.ctrl.copy()
        for i, key in enumerate(AXES):
            if key in data:
                ctrl[i] = _bounded(data[key], *m.actuator_ctrlrange[i], key)
        d.ctrl[:] = ctrl
        if ms:
            mujoco.mj_step(m, d, nstep=int(ms))
            if any(w.number for w in d.warning):
                raise RuntimeError("MuJoCo palletizer warning")
            mujoco.mj_forward(m, d)
        contacts = {"A": set(), "B": set()}
        wrench = np.zeros(6)
        normal = 0.0
        for index, c in enumerate(d.contact):
            if c.efc_address < 0:
                continue
            mujoco.mj_contactForce(m, d, index, wrench)
            normal = max(normal, float(wrench[0]))
            a, b = (m.geom(int(i)).name for i in c.geom)
            if a in contacts:
                contacts[a].add(b)
            if b in contacts:
                contacts[b].add(a)
        held = [int({"left", "right"} <= peers) for peers in contacts.values()]
        return {
            "result": "OK", "t": float(d.time), "tag": int(tag),
            "target": d.ctrl.tolist(), "actual": d.qpos[:8].tolist(),
            "tcp": d.site("tcp").xpos.tolist(), "held": held,
            "contacts": {k: sorted(v) for k, v in contacts.items()}, "max_normal_n": normal,
            "parts": [d.body(k).xpos.tolist() for k in contacts],
            "speed": [math.hypot(*d.qvel[i:i+3]) for i in (8, 14)],
        }

    def safe(self, data):
        if self.data is not None:
            # Hold the current pose. Preserve the existing finger command.
            self.data.ctrl[:6] = self.data.qpos[:6]
        return {"result": "OK"}

    def destroy(self, data):
        self.model = self.data = None
        return {"result": "OK"}
