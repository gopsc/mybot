"""Run the language-schema theorems with python -m formal.run_proofs."""
from __future__ import annotations

from .graph_theorems import graph_theorems
from .model import VerificationError
from .scheduler import scheduling
from .strict_expressions import strict_expressions
from .theorems import (expression_types, floating_point, inductive_resources_and_merge, merge_properties, optimization_lemmas,
                       resources, store_properties, header_and_slot_refinement, json_accounting)


def run_proofs():
    return [proof for group in (expression_types, strict_expressions, floating_point, store_properties, scheduling,
                                merge_properties, resources, inductive_resources_and_merge, optimization_lemmas,
                                header_and_slot_refinement, json_accounting, graph_theorems) for proof in group()]


def main():
    try:
        for proof in run_proofs():
            print(f"{proof.name}: {proof.status} ({proof.scope})")
    except VerificationError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
