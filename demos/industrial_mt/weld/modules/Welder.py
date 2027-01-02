"""Indexed coupons and spring-loaded electrode. Filtered power models the supply lag."""
from demos.industrial_mt.plant import Plant


class Driver(Plant):
    xml = """
    <mujoco model="spot-welder">
      <compiler angle="radian"/>
      <option integrator="implicitfast" timestep=".001"/>
      <default><geom solref=".004 1" friction=".3 .001 .0001" type="cylinder"/></default>
      <worldbody>
        <body name="jig" pos="0 0 .025">
          <joint name="table" type="hinge" axis="0 0 1" armature=".1"/>
          <geom size=".21 .02" mass="3"/>
          <geom name="A" size=".028 .005" pos=".15 0 .025" mass=".1"/>
          <geom name="B" size=".028 .005" pos="-.15 0 .025" mass=".1"/>
        </body>
        <body name="head" pos=".15 0 .145" gravcomp="1">
          <joint name="travel" type="slide" axis="0 0 -1"/>
          <geom name="tip" size=".006 .04" mass=".6"/>
        </body>
      </worldbody>
      <actuator>
        <position name="index" joint="table" kp="100" kv="8" ctrlrange="0 3.142"/>
        <position name="down" joint="travel" kp="4000" kv="100" ctrlrange="0 .062"/>
        <general name="power" joint="travel" gear="0" dyntype="filterexact" dynprm=".003" ctrlrange="0 2500"/>
      </actuator>
    </mujoco>
    """

    def sense(self):
        d = self.data
        return {"angle": float(d.qpos[0]), "travel": float(d.qpos[1]),
                "rad_s": float(d.qvel[0]), "watts": float(d.act[0]),
                "force_a": self.normal("tip", "A"), "force_b": self.normal("tip", "B")}
