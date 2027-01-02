"""Link checked Thumb objects for the two MPS2 simulation targets."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[1] / ".tmp" / "mcu"
BOARDS = {"bare-v7em": "mps2-an386", "rtos-v8m": "mps2-an521"}
STACK = 524288
HEAP = 2097152
SLOT = 4194304


def run_command(port, image):
    """Run a trusted simulation ELF. Native semihosting has host process access."""
    local = TOOLS / "tool/usr/bin/qemu-system-arm"
    qemu = os.environ.get("QEMU_SYSTEM_ARM", str(local) if local.is_file() else "qemu-system-arm")
    return [qemu, "-M", BOARDS[port], "-display", "none", "-serial", "none", "-monitor", "none",
            "-semihosting-config", "enable=on,target=native", "-kernel", os.fspath(image)]


def _environment():
    env = dict(os.environ, LC_ALL="C")
    arm = TOOLS / "arm-gnu-toolchain-13.2.Rel1-x86_64-arm-none-eabi"
    if not arm.exists() and (cc := shutil.which("arm-none-eabi-gcc")):
        arm = Path(cc).resolve().parents[1]
    env.setdefault("GNUARMEMB_TOOLCHAIN_PATH", str(arm))
    env.setdefault("ZEPHYR_BASE", str(TOOLS / "zephyr-3.7.0"))
    env["ZEPHYR_TOOLCHAIN_VARIANT"] = "gnuarmemb"
    binaries = [Path(env["GNUARMEMB_TOOLCHAIN_PATH"]) / "bin", TOOLS / "tool/usr/bin", TOOLS / "zenv/bin"]
    env["PATH"] = os.pathsep.join([*map(str, binaries), "/usr/bin", env["PATH"]])
    return env


def build(port, directory, image, fixture):
    work = Path(directory).resolve(strict=True)
    output = Path(image).resolve()
    env = _environment()
    commands = []

    def run(*args):
        command = list(map(str, args))
        commands.append(command)
        result = subprocess.run(command, cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if result.returncode:
            raise RuntimeError(result.stdout[-2000:])
        return result.stdout.strip()

    bare = port == "bare-v7em"
    cc = "arm-none-eabi-gcc"
    if run(cc, "-dumpmachine") != "arm-none-eabi":
        raise ValueError("Wrong MCU toolchain")
    cpu = ["-mcpu=cortex-m4" if bare else "-mcpu=cortex-m33", "-mthumb", "-mfloat-abi=soft"]
    flags = [*cpu, "-std=gnu11", "-Os", "-ffunction-sections", "-fdata-sections", "-fno-fast-math",
             "-ffp-contract=off", "-DMT_RECEIPT_KEY_SLOTS=1024", f"-DMT_HEAP_BYTES={HEAP}"]
    archives = {}
    for name in ("libc.a", "libm.a", "libgcc.a"):
        path = Path(run(cc, *cpu, "-print-file-name=" + name)).resolve(strict=True)
        archives[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    for source in (["console.c", "startup.c", "an386.ld"] if bare else ["console.c"]):
        shutil.copyfile(HERE / source, work / source)
    if not (work / "host.c").exists():
        shutil.copyfile(HERE.parent / "host.c", work / "host.c")
    layout = ["-include", "layout.h"] if (work / "layout.h").is_file() else []
    run(cc, *flags, *layout, "-Dmain=mt_host_main", f"-DMT_EDGE_FIXTURE={int(fixture)}", "-c", "host.c")
    sources = ["console.c", "mybot_rt.c", "mybot_edge.c", "mt_json.c"]
    if bare:
        sources.append("startup.c")
    run(cc, *flags, "-c", *sources)
    objects = ["host.o", "action.o", *(s[:-2] + ".o" for s in sources)]
    if bare:
        run(cc, *cpu, "-nostartfiles", "--specs=nosys.specs", "-Wl,--gc-sections,--no-undefined,-Map=image.map",
            f"-Wl,--defsym=MT_STACK_BYTES={STACK},--wrap=_read_r,--wrap=_write_r,--wrap=_sbrk_r",
            "-T", "an386.ld", *objects, "-lm", "-o", output)
    else:
        app = work / "zephyr"
        shutil.copytree(HERE / "zephyr", app, dirs_exist_ok=True)
        modules = env.get("ZEPHYR_MODULES", str(TOOLS / "cmsis"))
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            run("cmake", "-GNinja", "-S", app, "-B", tmp, "-DBOARD=mps2/an521/cpu0",
                "-DZEPHYR_MODULES=" + modules, "-DMT_OBJECTS=" + ";".join(str(work / obj) for obj in objects))
            run("ninja", "-C", tmp, "-j4")
            kernel = Path(tmp) / "zephyr"
            shutil.copyfile(kernel / "zephyr.elf", output)
            shutil.copyfile(kernel / "zephyr.map", work / "image.map")
            for f in ("linker.cmd", ".config", "zephyr.dts"):
                shutil.copyfile(kernel / f, app / f)
            shutil.copyfile(Path(env["ZEPHYR_BASE"]) / "VERSION", app / "VERSION")
    if output.stat().st_size > SLOT:
        raise ValueError("MCU image exceeds slot")
    report = {"version": run(cc, "--version").splitlines()[0], "flags": flags, "archives": archives,
              "board": BOARDS[port], "stack_bytes": STACK, "heap_bytes": HEAP, "slot_bytes": SLOT,
              "size": run("arm-none-eabi-size", output), "commands": commands}
    (work / "build.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", choices=BOARDS, required=True)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--fixture", action="store_true")
    args = parser.parse_args()
    build(args.port, args.directory, args.output, args.fixture)
