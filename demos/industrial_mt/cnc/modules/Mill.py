"""A clamped workpiece on a transfer slide, guarded spindle and vertical feed."""
import math

from demos.industrial_mt.plant import Plant


class Driver(Plant):
    xml = """
    <mujoco model="pallet-mill">
      <option timestep=".001" integrator="implicitfast" cone="elliptic"/>
      <default><geom type="box" solref=".005 1" friction=".35 .00005 .0001"/></default>
      <worldbody>
        <body pos=".18 0 .11" gravcomp="1">
          <joint name="guard" type="slide" axis="0 0 1"/>
          <geom name="panel" size=".01 .14 .11" mass="2"/>
        </body>
        <body>
          <joint name="slide" type="slide" axis="1 0 0"/>
          <geom name="pallet" size=".07 .07 .01" pos="0 0 .01" mass="1.2"/>
          <geom name="stock" size=".04 .04 .025" pos="0 0 .045" mass=".4"/>
        </body>
        <body pos=".36 0 .18" gravcomp="1">
          <joint name="vertical" type="slide" axis="0 0 -1"/>
          <joint name="rotor" type="hinge" axis="0 0 1" armature=".003"/>
          <geom name="tool" type="sphere" pos="0 0 -.028" size=".012" condim="4" mass=".8"/>
        </body>
      </worldbody>
      <actuator>
        <position name="open" joint="guard" kp="800" kv="80" ctrlrange="0 .15"/>
        <motor name="jam" joint="guard" ctrlrange="0 90"/>
        <position name="load" joint="slide" kp="650" kv="65" ctrlrange="0 .36"/>
        <position name="feed" joint="vertical" kp="3000" kv="98" ctrlrange="0 .08"/>
        <velocity name="spin" joint="rotor" kv=".05" ctrlrange="0 160"/>
      </actuator>
    </mujoco>
    """

    def sense(self):
        d = self.data
        return {"door": float(d.qpos[0]), "x": float(d.geom("stock").xpos[0]),
                "depth": float(d.qpos[2]), "rpm": float(d.qvel[3] * 30 / math.pi),
                "cut": self.normal("tool", "stock"), "load_Nm": float(d.actuator_force[4]),
                "collision": self.normal("panel", "stock") + self.normal("panel", "pallet")}

    def safe(self, data):
        if self.data is not None:
            # Drop spindle/feed requests, brake slide and guard at their measured positions.
            self.data.ctrl[:] = [self.data.qpos[0], 0, self.data.qpos[1], 0, 0]
        return {"result": "OK"}
