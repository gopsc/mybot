"""Finite-travel belt, two free parcels, a guided pneumatic ram and a catch tray."""
from demos.industrial_mt.plant import Plant


class Driver(Plant):
    xml = """
    <mujoco model="checkweigher">
      <option timestep=".001" integrator="implicitfast" cone="elliptic"/>
      <default><geom type="box" friction=".65 .005 .0001" solref=".006 1"/></default>
      <worldbody>
        <geom name="tray" pos="0 .29 -.055" size=".45 .19 .02"/>
        <geom name="rail" pos="0 .41 .03" size=".45 .01 .09"/>
        <geom name="stop" pos=".46 0 .05" size=".01 .1 .04"/>
        <body>
          <joint name="belt" type="slide" axis="1 0 0"/>
          <geom name="surface" pos="-.44 0 -.02" size=".98 .099 .02" mass="2"/>
        </body>
        <body pos="0 -.08 .033">
          <joint name="rod" type="slide" axis="0 1 0" damping="5"/>
          <geom name="blade" size=".094 .008 .027" mass=".4" friction=".15 .001 .0001"/>
        </body>
        <body name="heavy" pos="-.22 0 .031"><freejoint/>
          <geom name="heavy" size=".034 .032 .03" mass=".32"/>
        </body>
        <body name="light" pos="-.55 0 .031"><freejoint/>
          <geom name="light" size=".034 .032 .03" mass=".12"/>
        </body>
      </worldbody>
      <actuator>
        <velocity name="speed" joint="belt" kv="180" ctrlrange="0 .3"/>
        <position name="ram" joint="rod" kp="280" kv="21" ctrlrange="0 .25" forcerange="-15 15"/>
      </actuator>
    </mujoco>
    """

    def sense(self):
        positions = {k: self.data.body(k).xpos.tolist() for k in ("heavy", "light")}
        beam = next((k for k, (x, y, z) in positions.items()
                     if -.04 <= x <= .035 and abs(y) < .03 and z > .015), None)
        return {**positions, "beam": beam or "clear",
                "weight": self.normal("surface", beam) if beam else 0,
                "stroke": float(self.data.joint("rod").qpos[0]),
                "push": sum(self.normal("blade", k) for k in positions),
                "rest": sum(self.normal("tray", k) for k in positions),
                "speed_norm": float(abs(self.data.qvel[2:]).max())}
