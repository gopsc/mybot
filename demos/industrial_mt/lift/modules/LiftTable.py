"""Four vertical position servos and a guided deck on compliant supports."""

from demos.industrial_mt.plant import Plant, number

# Clockwise corners in the deck plane. Each telescopic support is a damped
# spring between the top of a jack and the corresponding point on the deck.
CORNERS = {"a": "-.22 .15", "b": ".22 .15", "c": ".22 -.15", "d": "-.22 -.15"}


def model_xml():
    jacks = "".join(f"""
      <body pos="{xy} .16" gravcomp="1">
        <joint name="{key}" type="slide" range="-.01 .15" solreflimit=".003 1"/>
        <geom type="cylinder" size=".025 .08" mass="2" pos="0 0 -.08"/>
        <site name="rod_{key}"/>
      </body>""" for key, xy in CORNERS.items())
    pads = "".join(f'<site name="pad_{key}" pos="{xy} 0"/>' for key, xy in CORNERS.items())
    springs = "".join(f"""
      <spatial springlength=".08" stiffness="12000" damping="120" width=".008">
        <site site="rod_{key}"/>
        <site site="pad_{key}"/>
      </spatial>""" for key in CORNERS)
    drives = "".join(f'<position name="{key}" joint="{key}"/>' for key in CORNERS)
    return f"""
    <mujoco model="synchronous lift">
      <compiler angle="radian"/>
      <option timestep=".001" integrator="implicitfast"/>
      <default>
        <position kp="50000" kv="550" ctrlrange="-.005 .14" forcerange="-280 280"/>
      </default>
      <worldbody>
        {jacks}
        <body name="deck" pos="0 0 .24">
          <joint name="rise" type="slide"/>
          <joint name="roll" axis="1 0 0"/>
          <joint name="pitch" axis="0 1 0"/>
          <geom type="box" size=".25 .18 .015" mass="18"/>
          <geom type="box" size=".04 .04 .03" pos="-.14 .09 .045" mass="2"/>
          {pads}
        </body>
      </worldbody>
      <tendon>{springs}</tendon>
      <actuator>
        {drives}
        <motor name="drag" joint="a" gear="-1" ctrlrange="0 150"/>
      </actuator>
    </mujoco>
    """


class Driver(Plant):
    xml = model_xml()

    def call(self, data):
        # The end stop is a fixture adjustment, only writable before motion.
        if "stroke" in data:
            if self.data.time or set(data) != {"mode", "stroke"}:
                raise ValueError("set the fixture stroke separately before stepping")
            self.model.jnt_range[0, 1] = number(data["stroke"], .05, .15)
        return super().call({"mode": "call"} if "stroke" in data else data)

    def sense(self):
        d = self.data
        h = d.qpos[:4].tolist()
        # Each transmitter has its own quadrature reference. Express speed as
        # the displacement over 4 ms so both components are in metres.
        v = (d.qvel[:4] * .004).tolist()
        obs = [[h[0], v[0]], [-v[1], h[1]], [-h[2], -v[2]], [v[3], -h[3]]]
        return {
            "sample": {"tick": round(d.time / .02), "obs": obs, "height": h, "skew": max(h) - min(h)},
            "speed": d.qvel[:4].tolist(), "deck": d.qpos[4:].tolist(),
            "support_m": d.ten_length.tolist(), "force_n": d.actuator_force[:4].tolist(),
            "stroke": float(self.model.jnt_range[0, 1]),
        }
