from pathlib import Path
from shutil import copy2, rmtree

from setuptools.command.build_py import build_py


class BuildPy(build_py):
    def run(self):
        super().run()
        root = Path(__file__).parent
        destination = Path(self.build_lib) / "pymybot" / "assets"
        if destination.exists():
            rmtree(destination)
        for name in ("edge/host.c", "docs/mt-edge/manifest.schema.json"):
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            copy2(root / name, target)
        for source in (root / "edge/mcu").rglob("*"):
            if source.is_file() and source.suffix in {".py", ".ld", ".conf", ".txt", ".c"} and source.name != "test_mcu.py":
                target = destination / source.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                copy2(source, target)
        for name, suffix in (
            ("modules", ".py"), ("modules", ".lua"),
            ("robots", ".sql"), ("scripts", ".mt"), ("skills", ".md"),
            ("prompts", ".md"), ("prompts", ".json"),
        ):
            for source in sorted((root / name).rglob("*" + suffix)):
                target = destination / source.relative_to(root)
                target.parent.mkdir(parents=True, exist_ok=True)
                copy2(source, target)
