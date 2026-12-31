"""Common I/O for the headless demo machines. All units are SI except ms."""
import math

import mujoco
import numpy as np


def number(value, low, high, *, integer=False):
    if isinstance(value, bool):
        raise ValueError("expected a numeric register")
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high or (integer and not value.is_integer()):
        raise ValueError(f"value {value} outside register range [{low}, {high}]")
    return value


class Plant:
    """A register write can hold controls for a bounded interval or sample without advancing."""

    def __init__(self, context):
        self.context = context
        self.data = None

    def build(self, data):
        self.model = mujoco.MjModel.from_xml_string(self.xml)
        self.data = mujoco.MjData(self.model)
        self.channels = {self.model.actuator(i).name: i for i in range(self.model.nu)}
        assert self.model.opt.timestep == 0.001 and self.model.actuator_ctrllimited.all()
        mujoco.mj_forward(self.model, self.data)
        return {"result": "OK"}

    def call(self, data):
        self.context.check()
        unknown = data.keys() - self.channels.keys() - {"mode", "ms", "tag"}
        if unknown:
            raise ValueError(f"unknown fields {sorted(unknown)}")
        ms = int(number(data.get("ms", 0), 0, 1000, integer=True))
        tag = number(data.get("tag", 0), -10000, 10000)
        # Validate the whole write before changing any control register.
        changes = {i: number(data[key], *self.model.actuator_ctrlrange[i])
                   for key, i in self.channels.items() if key in data}
        for i, value in changes.items():
            self.data.ctrl[i] = value
        if ms:
            mujoco.mj_step(self.model, self.data, nstep=ms)
            mujoco.mj_forward(self.model, self.data)
        return {"result": "OK", "t": round(self.data.time, 9), "tag": tag,
                "set": {key: float(self.data.ctrl[i]) for key, i in self.channels.items()},
                **self.sense()}

    def normal(self, a, b):
        pair = {self.model.geom(g).id for g in (a, b)}
        wrench = np.zeros(6)
        total = 0.0
        for i, contact in enumerate(self.data.contact):
            if contact.efc_address >= 0 and set(contact.geom) == pair:
                mujoco.mj_contactForce(self.model, self.data, i, wrench)
                total += float(wrench[0])
        return total

    def safe(self, data):
        if self.data is not None:
            self.data.ctrl[:] = 0
        return {"result": "OK"}

    def destroy(self, data):
        self.data = self.model = None
        return {"result": "OK"}
