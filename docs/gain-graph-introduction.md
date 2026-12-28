# How robots agree and move

[简体中文](gain-graph-introduction.zh-CN.md) · [MyBot documentation](README.md)

## An introduction to complex and quaternion consensus

Three robots surround a target. If they average their positions and drive to the result, they all head for the same spot. How can they agree on a plan that keeps them apart?

Now imagine three sensors bolted to one polishing tool. They face different ways, yet we need a single estimate of the tool's orientation. How do we combine their readings without confusing the angle of a sensor with the angle of the tool?

Both problems use **gain graphs**. In MyBot, complex numbers describe a direction in a plane. Quaternions describe an orientation in space. The same idea works for both.

> Express the readings in a common frame, combine them, then work out what each robot should do.

### Start with two arrows

Two robots stand on opposite sides of a target. Their readings along a line are +1 m and −2 m, measured from the target. They want equal distances on opposite sides. An ordinary average gives −0.5 m. Sending both robots there would spoil the formation.

Give each robot a **signature**, the rotation assigned to its place in the formation. For robot B, a half turn reverses the arrow. Give the two readings equal weight.

| Step | Robot A · 0° | Robot B · 180° |
| --- | --- | --- |
| Read the position | +1 m | −2 m |
| Undo each robot's rotation | +1 m | +2 m |
| Average in the common frame | +1.5 m | +1.5 m |
| Restore each rotation | +1.5 m | −1.5 m |

Both robots now agree on a distance of 1.5 m. Their assigned rotations put them on opposite sides. This is **consensus** in a shared frame.

### What the graph contributes

A **node** represents a robot or sensor. An arrow B → A means A receives a message from B. The arrow's **gain** rotates B's value into A's frame. Its **weight** determines how much that value counts. A node's `self_weight` tells it how much of its own previous value to keep.

In a MyBot script, `@GainGraph` combines measurements. `@GraphControl` uses the result to calculate a command. The robot moves, sensors measure again, and the next command responds to what actually happened. That repeated correction closes the feedback loop.

## Complex numbers keep a triangle in formation

Think of a complex number as an arrow on a map. MyBot writes it as `[re, im]`. Here Y points up, so the two entries represent X and Z on the floor. Multiplying by a complex number of length one rotates the arrow. For example, multiplying `[1, 0]` by `[0, 1]` gives `[0, 1]`, a quarter turn.

The three robots have signatures of 0°, 120° and 240°. They send messages around a ring. Each keeps half its value and takes half from its neighbor after rotation. All 24 rounds use the same position readings. At the end, `unit_phase` keeps the direction of each result. The controller sets the radius to 0.6 m.

![Top view of the three measured paths, with open circles at the starts and filled circles at the ends.](figures/gain-formation.svg)

*The dashed circle marks the requested radius. The robots can rotate as a group. Only the relative angles are fixed.*

### Why keep half?

The three 120° turns add up to a full turn. A message going around the ring returns to its original frame. This consistency is called **structural balance**. If each robot simply copied its neighbor, however, the three values could circle forever. Keeping half lets the readings mix.

### Follow the first robot for 50 ms

1. **Measure.** The first robot starts at (0.160, 0.210) m. The graph returns three directions at about 19°, 139° and 259°. Their 120° spacing leaves room for all three robots.
2. **Choose a goal.** The first direction is `[0.9441, 0.3296]`. Multiplying by 0.6 m gives a goal near (0.5665, 0.1977) m, about 0.407 m away.
3. **Move and measure again.** The speed limit is 0.4 m/s, so a 50 ms step covers at most 2 cm. The next reading is (0.180, 0.209) m. The controller recalculates from there.

After 100 steps, or five simulated seconds, all three reported radii are within **2.2 mm** of 0.6 m. The graph's `spread` measures agreement after removing the assigned rotations. The controller's `formation_err` measures the distance left to travel. A robot can know its goal before it gets there.

## Three sensors, one wrist orientation

A polishing pad has to tilt with the wrist while it presses against a surface. A single arrow can tell us where the pad points, but the pad can still twist around that arrow. A **quaternion** records the full orientation. MyBot uses four numbers in the order `[w, x, y, z]`, where the squares of the four entries add up to one.

### Why two opposite readings can both be right

Suppose two calibrated sensors report `[1, 0, 0, 0]` and `[-1, 0, 0, 0]`. Both describe zero rotation. Their ordinary average is `[0, 0, 0, 0]`, which describes no valid orientation. This happens because **q and −q represent the same rotation**.

First, the graph removes each sensor's mounting rotation. Order matters in 3D. Tip a book forward around a fixed horizontal axis, then turn it about a vertical axis. Start again and reverse the order around those same two axes. The book ends up facing a different way. MyBot applies each frame correction on the left.

The polishing demo offers two ways to handle the remaining sign ambiguity.

| Method | How it combines readings |
| --- | --- |
| `aligned` | Choose compatible signs before averaging. In the example, flip the second reading and both copies agree. Normalize the result to length one. |
| `markley` | Average products of coordinate pairs. Flipping both signs leaves every product unchanged. Recover the best-supported orientation. If two leading choices are too close, the graph reports an error. |

### From an estimate to a gentle correction

The wrist uses Z as its vertical axis. It turns in yaw, pitch and roll. The controller compares its estimated orientation with the requested one, chooses the shorter rotation and uses measured joint rates to damp the motion. Each commanded joint torque is limited to 3 N·m in magnitude.

A second loop adjusts height every 20 ms. Suppose the force sensor reads 14 N against a target of 12 N. In one step the controller raises the pad’s target by 0.04 mm per excess newton. Starting from zero offset, 2 N of extra force gives **0.08 mm** of lift. The offset is limited to ±2 mm and resets outside the polishing phase.

## Did every reading arrive in time?

A sensor reading makes two journeys. First it travels through the graph to the sensor that reports the combined estimate, called the **root**. Then the estimate travels from the root to the wrist. Each journey has its own timing.

### Twelve slots to hear from everyone

Divide a 20 ms control step into 12 short intervals called slots. Keeping some of its own value lets each node carry earlier contributions forward as it waits for new messages.

Sensor b is farthest from the root. Its shortest route is `b → a → r`. On each link, up to two consecutive sends can be lost and a successful send can take four slots. With positive self-weights, the two hops need at most **2 × (2 + 4) = 12 slots**. Allow three losses in a row and the bound becomes 14 slots. The 12-slot guarantee no longer holds.

At tick 159, the wrist was still using an estimate from tick 142. All three sensors had contributed, but the wrist had been moving for **17 ticks (340 ms)** since that measurement.

![Normal force during polishing with prediction enabled and disabled, against the 12 N target.](figures/gain-force.svg)

*Same simulated trial and packet losses. With prediction, the wrist uses stored joint rates to estimate the motion since the last measurement. With prediction off, it holds the last received orientation.*

### Read the two signals separately

In trial 0, both runs had full participation in all 500 graph frames. With prediction, the pad stayed above the 0.1 N contact threshold at **350 of 350** scheduled polishing samples. Holding the delayed estimate gave **339 of 350**.

Check `all_participated` for missing sources and `age_ticks` for stale estimates. The first tells you whether every sensor contributed. The second tells you how much time has elapsed since the measurement.

## Try the two simulations

Run these commands in a Bash shell from the MyBot checkout, with its Python environment active. The formation uses the built-in simulator. The wrist also needs MuJoCo. To install the project with both, run `python -m pip install -e '.[mujoco]'`. The commands save JSON results in the current directory.

### 1. Watch the triangle settle

```sh
demo=demos/sim_formation
pymybot run --robot "$demo/formation.sql" --module-path "$demo/modules" \
  --world "$demo/formation_world.toml" --input "$demo/formation_run.mt" \
  --backend interpreter > formation.json
```

Open the [formation script](../demos/sim_formation/formation_run.mt). The row below passes the measured positions to `triangle` and saves its returned `states` in `goals`. The next action uses those goals to steer each robot.

```mt
triangle.obs triangle.out;
$(sample.obs) $goals=states;
```

### 2. Change only the prediction setting

```sh
demo=demos/sim_polishing
for p in 0 1; do
  pymybot run --robot "$demo/polishing.sql" --module-path "$demo/modules" \
    --world "$demo/polishing_world.toml" --input "$demo/polishing_run.mt" \
    --backend interpreter --var METHOD=aligned --var PRESET=retained_half \
    --var PREDICT=$p > "wrist-$p.json"
done
```

Print the final radii and count contact samples. The simulator's `load` records actual contact force. The controller receives a noisy reading in `sample.force_n`.

```sh
python - <<'PY'
import json, math
from pathlib import Path

def rows(name):
    return json.loads(Path(name).read_text())["outputs"]

poses = rows("formation.json")[-1]["sample"]["poses"]
print([round(math.hypot(x, z), 4) for x, z, yaw in poses])
for p in (0, 1):
    data = rows(f"wrist-{p}.json")
    loads = [r["load"] for r in data
             if r.get("sample", {}).get("phase") == "polish"]
    print(p, sum(f > 0.1 for f in loads), "/", len(loads))
PY
```

Expect radii near `[0.5978, 0.6021, 0.5982]` meters. Our contact counts were `0 339 / 350` and `1 350 / 350`. Each line starts with the prediction setting.

### Where to go next

The [formation](../demos/sim_formation/README.md) and [polishing](../demos/sim_polishing/README.md) guides explain the settings. The [language reference](mt-formal-spec.md) covers graph checks and controller inputs. The [verification guide](../formal/README.md) connects the Lean and Z3 results to the tests. The measurements here describe one simulated trial. Real hardware needs its own calibration and safety checks.
