"""Compare fresh closed-loop runs with the QSBG trial archives, including every sample."""
from concurrent.futures import ProcessPoolExecutor
import argparse
import json
import math
from pathlib import Path

import numpy as np

from pymybot.gain_graph import rotation_error
from pymybot.robot import Robot
from pymybot.sql import apply_statement, parse_sql
from pymybot.world_spec import load_world_spec


HERE = Path(__file__).resolve().parent
SCRIPTS = (HERE / "polishing_run.mt").read_text(encoding="utf-8")
SQL = (HERE / "polishing.sql").read_text(encoding="utf-8")


def simulate(job):
    trial, method, preset, backend = job
    spec = load_world_spec(HERE / "polishing_world.toml")
    for device in spec.devices:
        if device.type == "quat_imu":
            device.params["trial"] = trial
    robot = Robot(SQL, module_paths=[HERE / "modules"], world_spec=spec)
    update, = parse_sql(f"UPDATE Polisher SET trial={trial} WHERE name='rig';")
    apply_statement(robot.tables, update, allow_mutations=True)
    with robot:
        output = robot.run(SCRIPTS, base_dir=HERE, backend=backend,
                           vars={"METHOD": method, "PRESET": preset, "PREDICT": "1"})
    frames = [r for r in output if "participants" in r]
    samples = [r for r in output if "sample" in r]
    if len(frames) != 500 or any(r["participants"] != 3 for r in frames):
        raise ValueError(f"{job} failed full participation")
    contact = [r["load"] for r in samples if r["sample"]["phase"] == "polish"]
    if len(samples) != 501 or len(contact) != 350 or min(contact) <= 0.1:
        raise ValueError(f"{job} lost contact")
    return dict(attitude_error_deg=[math.degrees(math.hypot(*rotation_error(r["truth"], r["sample"]["q_d"])))
                                    for r in samples],
                normal_force_n=[r["load"] for r in samples],
                acquisition_index=[r["source_tick"] for r in output if "q_pred" in r],
                root_weights=[r["weights"] for r in frames])


def replay(executor, file, preset, backend="llvm"):
    with np.load(file, allow_pickle=False) as data:
        profile = data["profiles"].tolist().index("burst_cap2")
        path = data["paths"].tolist().index("cascade")
        prediction = data["modes"].tolist().index("predict")
        signs = data["conditions"].tolist().index("flips")
        methods = data["methods"].tolist()
        if set(methods) != {"aligned", "markley"}:
            raise ValueError(f"Unexpected estimator list in {file}")
        observed = data["attitude_error_deg"][:, :, profile, path, prediction, signs]
        loads = data["normal_force_n"][:, :, profile, path, prediction, signs]
        sources = data["acquisition_index"][:, path]
        weights = data["final_weights"][:, profile, :, 0]
    jobs = [(i, m, preset, backend) for i in range(32) for m in methods]
    errors = {}
    for (i, method, _, _), actual in zip(jobs, executor.map(simulate, jobs), strict=True):
        j = methods.index(method)
        expected = dict(attitude_error_deg=observed[i, j], normal_force_n=loads[i, j],
                        acquisition_index=sources[i], root_weights=weights[i])
        for name, values in actual.items():
            np.testing.assert_allclose(values, expected[name], atol=1e-8, rtol=0)
            errors[name] = max(errors.get(name, 0), float(np.max(np.abs(values - expected[name]))))
    return {"runs": len(jobs), "full_frames": 500 * len(jobs), "contact_samples": 350 * len(jobs),
            "max_abs_delta": errors}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="QuaternionConsensus-Artifact directory")
    parser.add_argument("--backend", choices=["llvm", "interpreter"], default="llvm")
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        print(json.dumps({preset: replay(pool, args.archive / file, preset, args.backend)
                          for preset, file in (("retained_half", "retained-series.npz"),
                                               ("maximin_4link", "weighted-series.npz"))}))
