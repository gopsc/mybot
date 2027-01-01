"""Optional workstation commands. Imports of build dependencies stay lazy."""
from contextlib import contextmanager
import json
from pathlib import Path
import secrets


def arguments(parser):
    actions = parser.add_subparsers(dest="operation", required=True)
    build = actions.add_parser("build", help="build and sign one image per profile")
    for field in ("robot", "input", "key", "out"):
        build.add_argument("--" + field, required=True)
    build.add_argument("--profile", action="append", required=True, help="board profile JSON or simulation port")
    build.add_argument("--bindings", help="JSON file of nonsecret build-time bindings")
    build.add_argument("--fixture", help="JSON array of [device, parameters, receipt] triples")
    init = actions.add_parser("provision", help="prepare a new private Linux supervisor directory")
    for field in ("device", "root", "public-key", "robot", "profile"):
        init.add_argument("--" + field, required=True)
    init.add_argument("--runner", help="trusted JSON argv prefix for emulation, omit for native ARM Linux")
    for op in ("describe", "install", "start", "status", "stop", "events"):
        cmd = actions.add_parser(op)
        cmd.add_argument("--device", required=True)
        source = cmd.add_mutually_exclusive_group(required=True)
        source.add_argument("--local-root")
        source.add_argument("--ssh", help="user@host with mt-edge forced command")
        cmd.add_argument("--supervisor", default="mt-edge")
        cmd.add_argument("--known-hosts")
        cmd.add_argument("--identity")
        cmd.add_argument("--port", type=int, default=22)
        if op in ("install", "start"):
            cmd.add_argument("--package", required=True, help="package directory for install, manifest ID for start")
        if op == "start":
            cmd.add_argument("--run", help="fresh 32-digit lowercase hexadecimal ID")
            cmd.add_argument("--ticket", help="new ticket file, defaults to <run>.ticket.json")
            cmd.add_argument("--robot", help="simulation bridge SQL")
            cmd.add_argument("--module-path", action="append")
            cmd.add_argument("--world")
            cmd.add_argument("--trace", help="save a new bridge trace file")
        if op in ("status", "stop", "events"):
            cmd.add_argument("--ticket", help="saved ticket JSON, or specify --boot, --seq and --run")
            for key in ("boot", "seq", "run"):
                cmd.add_argument("--" + key)
        if op == "events":
            cmd.add_argument("--after", default="0")


@contextmanager
def _trace(path):
    if path:
        with open(path, "xb") as stream:
            yield stream
    else:
        yield None


def execute(args):
    from . import digest, provision, unique
    from .client import Client, ssh_command

    def read(path):
        return json.loads(Path(path).read_bytes(), object_pairs_hook=unique) if path else None

    op = args.operation
    if op == "build":
        from .build import build
        return build(robot=args.robot, input=args.input, profiles=args.profile, out=args.out, key=args.key,
                     bindings=read(args.bindings), fixture=read(args.fixture))
    if op == "provision":
        from .build import hal_contract
        return provision(args.root, device=args.device, key=args.public_key, profile=args.profile,
                         hal=hal_contract(args.robot), runner=json.loads(args.runner) if args.runner else ())
    command = (ssh_command(args.ssh, args.known_hosts, args.identity, args.port) if args.ssh else
               [args.supervisor, "--root", args.local_root, "serve"])
    client = Client(args.device, command, remote=bool(args.ssh))
    if op == "install":
        return client.install(args.package)
    if op == "describe":
        return client.call(op)
    if op != "start":
        fields = ("boot", "seq", "run")
        values = vars(args)
        if args.ticket:
            values = read(args.ticket)
            if values["device"] != args.device or any(getattr(args, k) for k in fields):
                raise ValueError("use a matching ticket or supply all three ticket fields")
        params = {k: values[k] for k in fields}
        if not all(params.values()):
            raise ValueError("ticket required")
        if op == "events":
            params["after"] = args.after
        return client.call(op, **params)
    run = args.run or secrets.token_hex(16)
    ticket = args.ticket or f"{run}.ticket.json"
    if args.robot:
        from .build import hal_contract
        from ..robot import Robot
        from ..world_spec import load_world_spec

        world = load_world_spec(args.world) if args.world else None
        with (
            _trace(args.trace) as trace,
            Robot.from_file(args.robot, module_paths=args.module_path, world_spec=world, allow_hardware=False) as plant,
        ):
            result = client.start(args.package, run, ticket_path=ticket, trace=trace,
                                  hal_sha256=digest(hal_contract(args.robot)),
                                  dispatch=lambda device, params: plant.registry.require(device).play(params))
            result.pop("simulation", None)
    else:
        if args.trace or args.world or args.module_path:
            raise ValueError("bridge options require --robot")
        result = client.start(args.package, run, ticket_path=ticket)
    return dict(result, ticket=str(ticket), ok=result["state"] == "succeeded")
