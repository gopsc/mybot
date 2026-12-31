"""Print the measured results. Use the Python API for the full trace."""
import argparse
import json

from . import CASES, run_case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("llvm", "interpreter"), default="llvm")
    args = parser.parse_args()
    print(json.dumps({name: run_case(name, args.backend)["metrics"] for name in CASES}, allow_nan=False))


if __name__ == "__main__":
    main()
