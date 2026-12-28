"""Replay QSBG sensor archives with MyBot's timestamp and mixing kernels.

Run from the checkout with python -m tools.replay_qsbg_sensors ARTIFACT_DIR.
Only this archive reader needs NumPy. No reference Python code is imported.
"""
from __future__ import annotations

import argparse
from hashlib import file_digest
import json
from pathlib import Path

from pymybot.gain_graph import (
    _history, _identity, analyze_gain_graph, deadline_ancestors, selected_packets,
)

# From QuaternionConsensus-Artifact/SHA256SUMS. Freeze trial populations,
# recorded packet calendars, edge order, coefficients and drop histories.
ARCHIVES = {
    "saturated": ("sensor-series.npz", "f4b0b77286dd8e0575854c665920fafcc17290e7ae769b672694ce5eea3df1b1"),
    "retained_half": ("retained-series.npz", "91b350bbe7e83cdf14c3d13a34aedea591e47a4a5846dc0e9d54a7e3886be9ff"),
    "maximin_4link": ("weighted-series.npz", "19878406859e296c036faf0258b87efad1a8c9f2fb9a27c94c4554e0abc4b140"),
    "maximin_endpoint": ("endpoint/weighted-series.npz",
                         "595f07379aa93abb69597e4f4b0d07aa1bcc8631b62bcec5e61f400c9e09d2ef"),
}


def replay(directory, preset):
    import numpy as np

    name, expected_digest = ARCHIVES[preset]
    with (directory / name).open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
        if digest != expected_digest:
            raise ValueError(f"Unexpected SHA-256 for {name} ({digest})")
        stream.seek(0)
        with np.load(stream, allow_pickle=False) as data:
            profiles = data["profiles"].tolist()
            wires = data["edges_sender_receiver"].tolist()
            latency, dropped = data["edge_latency_slots"], data["edge_dropped"]
            timestamps, weights = data["edge_selected_round"], data["final_weights"]

    graph = analyze_gain_graph({
        "algebra": "quaternion", "preset": preset, "root": "r",
        "communication_root": "b" if preset == "maximin_endpoint" else "r",
        "nodes": [{"id": node, "frame": _identity(4)[i]} for i, node in enumerate("rab")],
        "edges": [{"from": "rab"[j], "to": "rab"[i], "weight": 1} for j, i in wires],
    })
    counts = dict.fromkeys(profiles, 0)
    max_error = 0.0
    for index in np.ndindex(*weights.shape[:3]):
        selected = selected_packets(latency[index].tolist(), dropped[index].tolist())
        if selected != timestamps[index].tolist():
            raise ValueError(f"Incorrect packet selection for {name} at {index}")
        actual = _history(graph, selected, _identity(3), False, None)
        err = float(np.max(np.abs(weights[index] - actual)))
        if not err <= 1e-12:
            raise ValueError(f"Mixing error {err} in {name} at {index}")
        max_error = max(max_error, err)
        support = deadline_ancestors(graph, selected)
        if support != (weights[index][0] > 0).tolist():
            raise ValueError(f"Incorrect root participation for {name} at {index}")
        counts[profiles[index[1]]] += int(all(support))
    return dict(sha256=digest, frames=int(np.prod(weights.shape[:3])),
                full_participation=counts, max_abs_error=max_error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path, help="Path to QuaternionConsensus-Artifact")
    args = parser.parse_args()
    try:
        results = {preset: replay(args.artifact, preset) for preset in ARCHIVES}
    except (ImportError, OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps({"frames": sum(r["frames"] for r in results.values()), "archives": results}))


if __name__ == "__main__":
    main()
