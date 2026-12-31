"""CI dependency preflights and isolated sdist/wheel installation verification."""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile


ASSET_SUFFIXES = {"modules": (".lua", ".py"), "robots": (".sql",), "scripts": (".mt",),
                  "skills": (".md",), "prompts": (".md", ".json")}
GUI_ASSETS = ("gui/assets/logo.svg", "gui/assets/robot_scene.qml")
SDIST_REQUIRED_FILES = (
    *(f"pymybot/{path}" for path in GUI_ASSETS),
    "docs/config.toml.example", "docs/dnfs.toml.example", "docs/sim-world-spec.example.toml",
    "demos/gain_workcells/register.mt", "demos/gain_workcells/wrist.mt", "demos/gain_workcells/robot.sql",
    "demos/gain_workcells/modules/WebPress.py", "demos/gain_workcells/modules/DrillWrist.py",
    "demos/industrial_mt/verify_industrial_suite.py", "tools/bench_industrial_mt.py",
    "tests/graph_edge_host.py", "demos/sim_spider/modules/Motion.py", "demos/sim_spider/modules/Steer.py",
    "demos/claw_world.toml", "demos/claw_block.toml",
    "demos/mujoco_collision_world.toml", "demos/collision_push.mt",
    "demos/sim_spider/spider_world.toml", "demos/sim_spider/spider_sim.sql",
    "demos/sim_spider/modules/Camera.py", "demos/sim_spider/scripts/snap.mt",
    "tests/fixtures/assets/modules/lib/HAL.lua", "tests/fixtures/assets/robots/relay-test.sql",
    "tests/fixtures/assets/scripts/relay-test.mt", "tests/fixtures/prompts/manifest.json",
    "tests/fixtures/sim_baseline.json", "tests/known_missing_assets.txt",
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def preflight(mode):
    if mode == "base":
        require(importlib.util.find_spec("pydantic_ai") is None,
                "Base CI must not have pydantic_ai installed")
        if sys.platform.startswith("linux"):
            require(importlib.util.find_spec("smbus2") is not None,
                    "Linux base install must include smbus2")
    else:
        # Missing agent/MCP dependencies must fail rather than silently skip tests.
        for name in ("pydantic_ai", "pymybot.agent", "pytest", "openai", "anthropic",
                     "pydantic_ai.models.function", "pydantic_ai.models.openai",
                     "pydantic_ai.models.anthropic", "pydantic_ai.providers.openai",
                     "pydantic_ai.providers.anthropic", "pydantic_ai.providers.deepseek",
                     "mcp", "pymybot.mcp_server", "pymybot.mcp_client",
                     "pydantic_ai.mcp", "httpx", "bs4", "pymybot.agent_web"):
            importlib.import_module(name)
    print(f"{mode} dependency preflight passed", flush=True)


def asset_manifest(root):
    result = {}
    for directory, suffixes in ASSET_SUFFIXES.items():
        base = root / directory
        if not base.is_dir():
            continue  # migrated asset root absent from this package/checkout
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix in suffixes:
                result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def verify_sdist(path):
    """Check the offline examples and test data from the actual source archive."""
    with tarfile.open(path, "r:gz") as archive:
        files = {member.name.partition("/")[2] for member in archive if member.isfile()}
    root = Path(__file__).resolve().parents[1]
    industrial = {p.relative_to(root).as_posix() for p in (root / "demos/industrial_mt").rglob("*")
                  if p.suffix in {".mt", ".py", ".sql", ".toml", ".md"}}
    missing = sorted((set(SDIST_REQUIRED_FILES) | industrial) - files)
    require(not missing, f"Source distribution is missing required files: {', '.join(missing)}")


def verify_wheel_assets(package, expected):
    """Verify installed resources even when older runtime asset roots are absent."""
    missing_gui = [name for name in GUI_ASSETS if not (package / name).is_file()]
    require(not missing_gui, f"Wheel is missing GUI assets: {', '.join(missing_gui)}")
    actual = asset_manifest(package / "assets")
    missing, extra = sorted(expected.keys() - actual.keys()), sorted(actual.keys() - expected.keys())
    changed = sorted(key for key in expected.keys() & actual.keys() if expected[key] != actual[key])
    require(not (missing or extra or changed),
            f"Wheel assets differ from source: missing={missing}, extra={extra}, changed={changed}")


def smoke_env():
    # Source-tree paths and application settings must not mask packaging failures.
    excluded = {"PYTHONPATH", "PYTHONHOME", "PIP_TARGET", "PIP_PREFIX", "PIP_USER", "PIP_ROOT"}
    prefixes = ("MYBOT_", "BOT4CJ_", "OPENAI_", "ANTHROPIC_", "DEEPSEEK_")
    env = {key: value for key, value in os.environ.items()
           if key.upper() not in excluded and not key.upper().startswith(prefixes)}
    env["PIP_CONFIG_FILE"] = os.devnull
    return env


def run(command, *, cwd, env, timeout=600):
    print("+ " + subprocess.list2cmdline([str(arg) for arg in command]), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True, timeout=timeout)


def frozen_camera_smoke(cli, *, cwd):
    """Exercise the frozen HAL with the external Camera driver and no hardware."""
    import base64

    driver = Path(__file__).resolve().parents[1] / "demos/sim_spider/modules/Camera.py"
    modules = cwd / "modules"
    modules.mkdir()
    shutil.copy2(driver, modules / driver.name)
    structure = cwd / "camera.sql"
    structure.write_text(
        "CREATE TABLE Camera (name String, path String, width Number, height Number, open_on_build Number);\n"
        "INSERT INTO Camera (name, path, width, height, open_on_build) VALUES ('cam', 'sim://camera', 160, 120, 1);\n", encoding="utf-8")
    action = cwd / "photo.mt"
    action.write_text("@Action\ncam.capture;\n1;\n@\n", encoding="utf-8")
    env = smoke_env()
    env["MYBOT_HOME"] = str(cwd / "home")
    common = [*cli, "run", "--source", "filesystem", "--robot", str(structure),
              "--module-path", str(modules), "--input", str(action)]

    def capture():
        result = subprocess.run(common, cwd=cwd, env=env, capture_output=True,
                                text=True, encoding="utf-8", timeout=60)
        require(result.returncode == 0, f"Frozen camera failed: {result.stdout}\n{result.stderr}")
        return json.loads(result.stdout)["outputs"][0]

    photo = capture()
    require(photo["format"] == "png" and base64.b64decode(photo["b64"]).startswith(b"\x89PNG\r\n\x1a\n"),
            "Frozen camera did not return a PNG photo")
    action.write_text("@Action\ncam.frame;\n1;\n@\n", encoding="utf-8")
    frame = capture()
    require(frame.get("format") == "png" and frame.get("frame_ref") and "b64" not in frame,
            "Frozen camera did not publish a shared frame")
    print("Frozen simulated camera: PNG capture and shared frame passed", flush=True)
    if sys.platform == "win32":
        config = cwd / "world.toml"
        # No remote resources are required.
        config.write_text('spec_version = 1\nname = "frozen-camera"\njoints = []\n[physics]\nbackend = "mujoco"\n',
                          encoding="utf-8")
        common.extend(("--world", str(config)))
        action.write_text("@Action\ncam.capture;\n1;\n@\n", encoding="utf-8")
        photo = capture()
        require(photo.get("format") == "png" and photo.get("b64"), "Frozen MuJoCo camera did not render")
        print("Frozen MuJoCo offscreen camera: PNG capture passed", flush=True)


def prompt_smoke(cli, *, cwd, bundle=None):
    """Check bundled defaults and their first-use copy, never the real user home."""
    with tempfile.TemporaryDirectory(prefix="pymybot-prompts-") as temporary:
        home = Path(temporary).resolve() / "home"
        env = smoke_env()
        env["MYBOT_HOME"] = str(home)

        def command(*arguments):
            result = subprocess.run([*cli, *arguments], cwd=cwd, env=env, capture_output=True,
                                    text=True, encoding="utf-8", timeout=60)
            require(result.returncode == 0, f"Prompt smoke failed: {result.stdout}\n{result.stderr}")
            payload = json.loads(result.stdout)
            require(payload.get("ok") is True, f"Prompt command failed: {payload}")
            return payload

        diagnosis = command("doctor")
        bundled = diagnosis["assets"]["prompts"]
        if not bundled.get("valid"):
            print("bundled prompts are absent (migrated to dnfs); skipping prompt smoke", flush=True)
            return
        require(not home.exists(), "doctor initialized the runtime home")
        listed = command("prompts", "list")
        root = Path(listed["root"]).resolve()
        require(root == home / "prompts", "Prompt runtime ignored isolated MYBOT_HOME")
        require(listed["layers"], "No prompt layers were installed")
        defaults = Path(bundled["path"])
        if bundle is not None:
            require(defaults.resolve().is_relative_to(bundle.resolve()),
                    f"Frozen prompts resolved outside the executable bundle: {defaults}")
        for entry in listed["layers"]:
            runtime = root / entry["file"]
            require(runtime.read_bytes() == (defaults / entry["file"]).read_bytes(),
                    f"First-use prompt differs from bundled default: {entry['id']}")
            require(not entry["missing"] and not entry["modified"],
                    f"Fresh prompt layer is missing or modified: {entry['id']}")
            require(hashlib.sha256(runtime.read_bytes()).hexdigest() == entry["sha256"],
                    f"Incorrect runtime prompt hash: {entry['id']}")
        require((root / "manifest.json").read_bytes() == (defaults / "manifest.json").read_bytes(),
                "First-use manifest differs from bundled defaults")
        print(f"Verified {len(listed['layers'])} first-use prompt layers from {defaults}", flush=True)


def wheel_smoke():
    source = Path(__file__).resolve().parents[1]
    expected = asset_manifest(source)
    env = smoke_env()
    with tempfile.TemporaryDirectory(prefix="pymybot-wheel-") as temporary:
        root = Path(temporary).resolve()
        require(not root.is_relative_to(source),
                "Temporary directory must be outside the checkout; set TMPDIR/TEMP accordingly")
        work = root / "work"
        work.mkdir()
        dist = root / "dist"
        # Default build creates the wheel from the sdist, exposing MANIFEST omissions.
        run([sys.executable, "-I", "-m", "build", "--outdir", str(dist), str(source)],
            cwd=work, env=env)
        wheels, sdists = list(dist.glob("*.whl")), list(dist.glob("*.tar.gz"))
        require(len(wheels) == 1 and len(sdists) == 1,
                "Expected exactly one sdist and one wheel in the fresh output directory")
        verify_sdist(sdists[0])
        venv = root / "venv"
        run([sys.executable, "-I", "-m", "venv", str(venv)], cwd=work, env=env)
        python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        run([str(python), "-I", "-m", "pip", "--isolated", "install", "--no-input", str(wheels[0])],
            cwd=work, env=env)
        run([str(python), "-I", "-m", "pip", "--isolated", "check"], cwd=work, env=env)
        manifest = root / "assets.json"
        manifest.write_text(json.dumps({"source": str(source), "assets": expected}), encoding="utf-8")
        # Run the verifier outside the checkout with Python import isolation.
        verifier = work / "ci_smoke.py"
        shutil.copy2(Path(__file__).resolve(), verifier)
        run([str(python), "-I", str(verifier), "installed", "--manifest", str(manifest)],
            cwd=work, env=env, timeout=120)
    print("sdist -> wheel -> clean-venv smoke passed", flush=True)


def installed_smoke(manifest_path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    source = Path(manifest["source"]).resolve()
    require(sys.prefix != sys.base_prefix, "Wheel verification requires a fresh venv")
    require(not Path.cwd().resolve().is_relative_to(source), "Smoke cwd is inside the checkout")
    require(all(not Path(path).resolve().is_relative_to(source) for path in sys.path),
            "Checkout leaked into the smoke import path")
    preflight("base")

    import pymybot
    from pymybot.agent_skills import SkillsLibrary, default_skills_root
    from pymybot.cli import default_scripts_dir
    from pymybot.paths import asset_path
    from pymybot.errors import ScriptError
    from pymybot.robot import Robot, module_roots

    # The base wheel remains usable without the compiler extra. An implicit
    # downgrade here would mask a missing JIT on an operator's machine.
    with Robot("", module_paths=[Path.cwd()]) as robot:
        source = "@if(false)\n@"
        require(robot.run(source, backend="interpreter") == [], "Interpreter unavailable in base wheel")
        if importlib.util.find_spec("llvmlite") is None:
            try:
                robot.run(source)
            except ScriptError as exc:
                require("pymybot[compiler]" in str(exc), "Missing backend installation hint")
            else:
                raise RuntimeError("Default execution silently downgraded without LLVM")
            require(robot.run(source, backend="auto") == [], "Explicit auto fallback failed")

    package = Path(pymybot.__file__).resolve().parent
    require(package.is_relative_to(Path(sys.prefix).resolve()) and not package.is_relative_to(source),
            f"pymybot was not imported from the wheel venv: {package}")
    assets = package / "assets"
    expected = manifest["assets"]
    verify_wheel_assets(package, expected)
    print(f"Verified {len(GUI_ASSETS)} GUI resources and {len(expected)} bundled assets", flush=True)
    env = smoke_env()
    cli = [sys.executable, "-I", "-m", "pymybot"]
    run([*cli, "--help"], cwd=Path.cwd(), env=env, timeout=30)
    if not (assets / "modules").is_dir():
        print("Legacy bundled modules are absent (migrated to dnfs); skipping only legacy example runs", flush=True)
        return
    require(module_roots() == [assets / "modules"], "Default modules did not resolve to wheel assets")
    require(default_scripts_dir() == assets / "scripts", "Default scripts did not resolve to wheel assets")
    require(default_skills_root() == assets / "skills", "Default skills did not resolve to wheel assets")
    require(asset_path("prompts") == assets / "prompts", "Default prompts did not resolve to wheel assets")
    skills = SkillsLibrary(default_skills_root(), required=True)
    require(skills.enabled, "Packaged skills did not load")
    for skill in skills.index()["skills"]:
        for name in skill["files"]:
            skills.read(skill["name"], name)

    def command_json(command):
        result = subprocess.run(command, cwd=Path.cwd(), env=env,
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        if result.returncode:
            print(result.stdout, file=sys.stderr)
            print(result.stderr, file=sys.stderr)
            result.check_returncode()
        payload = json.loads(result.stdout)
        require(payload.get("ok") is True, f"CLI smoke failed: {payload}")
        return payload

    # Also verify the generated console entry point, not just python -m.
    console = Path(sys.executable).parent / ("pymybot.exe" if os.name == "nt" else "pymybot")
    scripts = command_json([str(console), "scripts"])
    require(Path(scripts["scripts_dir"]).resolve() == assets / "scripts", "Console used non-wheel scripts")
    require(scripts["scripts"] == sorted(key.removeprefix("scripts/") for key in expected
                                         if key.startswith("scripts/")), "Packaged script listing is incomplete")
    robot = str(assets / "robots" / "relay-test.sql")
    action = str(assets / "scripts" / "relay-test.mt")
    checked = command_json([*cli, "check", "--robot", robot, "--input", action])
    require(checked.get("valid") is True and checked.get("activated") is False,
            "Packaged quickstart check failed")
    # Only Timer/Relay run; neither hardware permissions nor model access are enabled.
    executed = command_json([*cli, "--no-agent", "--robot", robot, "--input", action, "--timeout", "10"])
    require(executed.get("command") == "run" and executed.get("outputs"), "No-agent execution produced no outputs")
    native = command_json([*cli, "run", "--robot", str(assets / "robots" / "uart-loopback.sql"),
                           "--input", str(assets / "scripts" / "uart-loopback.mt"), "--timeout", "10"])
    require([item.get("rx") for item in native.get("outputs", [])] == [0, 127, 255],
            "Packaged Python drivers did not complete UART loopback")
    prompt_smoke(cli, cwd=Path.cwd())
    preflight("base")
    print(f"Verified legacy no-agent CLI from {package}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("base", "agent", "wheel", "installed", "frozen"))
    parser.add_argument("--manifest", type=Path, help="internal: expected assets for the installed verifier")
    parser.add_argument("--executable", type=Path, help="frozen: path to the built pymybot executable")
    args = parser.parse_args()
    if args.mode == "frozen":
        if args.executable is None or not args.executable.is_file():
            parser.error("frozen requires --executable pointing to a built pymybot executable")
        with tempfile.TemporaryDirectory(prefix="pymybot-frozen-") as temporary:
            executable = args.executable.resolve()
            cwd = Path(temporary)
            frozen_camera_smoke([str(executable)], cwd=cwd)
            prompt_smoke([str(executable)], cwd=cwd, bundle=executable.parent)
    elif args.mode == "installed":
        if args.manifest is None:
            parser.error("installed requires --manifest")
        installed_smoke(args.manifest.resolve())
    elif args.mode == "wheel":
        wheel_smoke()
    else:
        preflight(args.mode)


if __name__ == "__main__":
    main()
