"""Local commands and an optional agent; stdout remains one JSON result."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stdout
import faulthandler
import importlib
import importlib.metadata
import math
import os
from pathlib import Path
import platform
import signal
import sys
import threading
import time

from . import __version__
from . import config as userconfig
from .errors import AgentInterrupted, ScriptError
from .hardware import Budget, NativeStopEvent, ensure_ok, safe_ident
from .include import expand_includes
from .matrix import parse_matrices
from .paths import asset_path, frozen
from .robot import MAX_BINDING_BYTES, Robot, module_roots
from .security import MAX_BODY, SecurityError, checked_text, dumps, read_file

MAX_TIMEOUT = 3600
MAX_SAMPLES = 1000
MAX_INTERVAL_MS = 60000


class UsageError(ValueError):
    pass


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def bounded_int(low, high):
    def parse(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError("must be an integer") from None
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be in {low}..{high}")
        return number
    return parse


def positive_timeout(value):
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number of seconds") from None
    if not math.isfinite(number) or not 0 < number <= MAX_TIMEOUT:
        raise argparse.ArgumentTypeError(f"must be positive and at most {MAX_TIMEOUT} seconds")
    return number


def variable(value):
    name, separator, text = value.partition("=")
    try:
        if not separator:
            raise ValueError("expected NAME=VALUE")
        return safe_ident(name), checked_text(text, MAX_BINDING_BYTES)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def variable_env(value):
    name, separator, env_name = value.partition("=")
    try:
        if not separator:
            raise ValueError("expected NAME=ENVVAR")
        if not env_name or env_name.strip() != env_name or "=" in env_name:
            raise ValueError("environment variable name must be non-empty without whitespace or '='")
        return safe_ident(name), env_name
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def session_bindings(args):
    """Merge config bindings, --var/--var-env once, before any robot is constructed."""
    bindings = dict(getattr(args, "config_bindings", None) or {})
    explicit = set()
    for name, value in getattr(args, "var", None) or []:
        if name in explicit:
            raise UsageError("--var/--var-env names must be distinct")
        explicit.add(name)
        bindings[name] = value
    for name, env_name in getattr(args, "var_env", None) or []:
        if name in explicit:
            raise UsageError("--var/--var-env names must be distinct")
        if env_name not in os.environ:
            raise UsageError(f"--var-env {name}: environment variable {env_name} is not set")
        try:
            bindings[name] = checked_text(os.environ[env_name], MAX_BINDING_BYTES)
        except SecurityError as exc:
            raise UsageError(f"--var-env {name}: {exc}") from None
    return bindings


def parser():
    p = ArgumentParser(
        prog="pymybot", allow_abbrev=False,
        description="GUI-first robot controller. Without a command it opens the PySide6 agent window; "
                    "use --no-gui for the command-line interface (agent REPL or direct controller commands). "
                    "Command-line results are JSON on stdout.",
        epilog="Use only trusted Lua modules: LuaJIT FFI is not malicious-code isolation. "
               "Activation itself may write to devices, including when sampling. "
               "Examples: pymybot --robot robot.sql   (GUI) | "
               "pymybot --no-gui --robot robot.sql --task 'List hardware'   (terminal agent)")
    p.add_argument("--no-gui", action="store_true",
                   help="command-line interface instead of the GUI (the GUI is the default)")
    p.add_argument("--no-agent", action="store_true",
                   help="bypass models; with --robot use --input to run a script (implies --no-gui)")
    p.add_argument("--config", metavar="FILE",
                   help="operator config.toml (default: MYBOT_CONFIG, else $MYBOT_HOME/config.toml,"
                        " else a .mybot beside the executable, else ~/.mybot/config.toml);"
                        " accepted before or after the command, and shared by every entry point")
    commands = p.add_subparsers(dest="command", required=True)
    descriptions = {
        "check": "Statically validate structure SQL and action syntax, types and references",
        "edge": "Build, install or run signed ARM simulation packages",
        "compile": "Compile an action script for an edge controller without activating hardware",
        "discover": "Enumerate host UART/FTDI/I2C/SPI devices read-only and suggest structure SQL",
        "hardware": "List declared hardware without probing or activating it",
        "scripts": "List relative .mt script paths without executing Lua",
        "query": "Read structure tables using SELECT * or SHOW TABLES, without activation",
        "run": "Activate, execute an action script and deactivate (virtual-only by default)",
        "sample": "Activate and read a named variable; activation itself may write to devices",
        "apply-sql": "Apply SQL to a temporarily active robot; does not write the structure file",
        "agent": "PydanticAI task or interactive session on the terminal (see --no-gui)",
        "gui": "PySide6 agent window (the default entry; no command required)",
        "serve": "Long-lived stdio JSON-RPC 2.0 server for IDE frontends (one JSON object per line)",
        "mcp": "Standard MCP server over stdio or Streamable HTTP (read-only unless --allow-execution)",
        "doctor": "Check the interpreter, optional dependencies and bundled assets without touching hardware",
        "sessions": "List or prune conversation transcripts under the runtime directory",
        "prompts": "List or restore runtime prompt layers without a robot or model",
        "roles": "Create, inspect and clear self-contained Agent roles under the runtime directory",
        "new": "Create a runnable robot SQL/MT/driver skeleton in the current directory",
        "assets": "List and read bundled robots/modules/scripts asset files",
        "dnfs": "List or scaffold dnfs.toml robot mappings and inspect the remote tree",
        "config": "Show, edit or export the shared operator configuration file",
    }
    p.subparsers = {}
    for name, description in descriptions.items():
        command = commands.add_parser(name, help=description, description=description, allow_abbrev=False)
        p.subparsers[name] = command
        if name == "edge":
            from .edge.cli import arguments
            arguments(command)
            continue
        if name == "config":
            command.add_argument("--no-agent", action="store_true",
                                 help="accepted for CLI consistency; config never uses a model")
            actions = command.add_subparsers(dest="config_action", required=True)
            actions.add_parser("show", help="print the merged configuration with secrets redacted",
                               allow_abbrev=False)
            scaffold = actions.add_parser("init", help="write an annotated config.toml template",
                                          allow_abbrev=False)
            scaffold.add_argument("--path", metavar="FILE", help="target path (default: the runtime config.toml)")
            scaffold.add_argument("--force", action="store_true", help="overwrite an existing file")
            setter = actions.add_parser("set", help="set or remove one dotted key", allow_abbrev=False)
            setter.add_argument("key", help="dotted key, for example agent.model or devices.uart_arm")
            setter.add_argument("value", nargs="?", help="TOML scalar; omit with --unset")
            setter.add_argument("--unset", action="store_true", help="remove the key instead of setting it")
            exporter = actions.add_parser("export", help="write a portable copy without secrets",
                                          allow_abbrev=False)
            exporter.add_argument("--path", required=True, metavar="FILE")
            exporter.add_argument("--force", action="store_true", help="overwrite an existing file")
            importer = actions.add_parser("import", help="merge another config file into this one",
                                          allow_abbrev=False)
            importer.add_argument("file", metavar="FILE")
            continue
        if name == "roles":
            command.add_argument("--no-agent", action="store_true",
                                 help="accepted for CLI consistency; role management never uses a model")
            actions = command.add_subparsers(dest="role_action", required=True)
            actions.add_parser("list", help="list valid roles", allow_abbrev=False)
            create = actions.add_parser("create", help="create a role from the bundled prompt baseline",
                                        allow_abbrev=False)
            create.add_argument("name", help="role directory and display name")
            create.add_argument("--description", default="", help="operator description (not a prompt)")
            create.add_argument("--skills-dir", metavar="DIR", help="import Markdown skills from this root")
            create.add_argument("--mcp-config", metavar="FILE", help="import an mcpServers JSON configuration")
            show = actions.add_parser("show", help="show role paths and bound capabilities", allow_abbrev=False)
            show.add_argument("name")
            clear = actions.add_parser("clear-history", help="clear a role's persistent model history",
                                       allow_abbrev=False)
            clear.add_argument("name")
            clear.add_argument("--yes", action="store_true", help="confirm permanent history removal")
            continue
        if name == "prompts":
            command.add_argument("--no-agent", action="store_true",
                                 help="accepted for CLI consistency; prompts never uses a model")
            actions = command.add_subparsers(dest="prompt_action", required=True)
            actions.add_parser("list", help="list runtime layers, hashes and modification status", allow_abbrev=False)
            restore = actions.add_parser("restore", help="restore bundled defaults", allow_abbrev=False)
            mode = restore.add_mutually_exclusive_group()
            mode.add_argument("--missing-only", action="store_true",
                              help="refill missing files, preserving existing edits (default)")
            mode.add_argument("--all", action="store_true", dest="restore_all",
                              help="back up runtime prompts and restore all bundled defaults")
            restore.add_argument("--yes", action="store_true",
                                 help="approve --all without an interactive confirmation")
            continue
        if name == "new":
            command.add_argument("name", help="robot name, for example mybot-arm")
            command.add_argument("--dir", default=".", metavar="DIR",
                                 help="workspace root (default: current directory)")
            command.add_argument("--force", action="store_true", help="overwrite existing generated files")
            continue
        if name == "assets":
            kinds = ("robots", "modules", "scripts")
            actions = command.add_subparsers(dest="asset_action", required=True)
            listing = actions.add_parser("list", help="list asset files under a kind root", allow_abbrev=False)
            listing.add_argument("--kind", choices=kinds + ("all",), default="all",
                                 help="which asset root to list (default: all)")
            reader = actions.add_parser("read", help="read one asset file as UTF-8 text", allow_abbrev=False)
            reader.add_argument("--kind", choices=kinds, required=True)
            reader.add_argument("--path", required=True, metavar="REL",
                                help="path relative to the kind's asset root")
            continue
        if name == "dnfs":
            command.add_argument("--no-agent", action="store_true",
                                 help="accepted for CLI consistency; dnfs helpers never use a model")
            actions = command.add_subparsers(dest="dnfs_action", required=True)
            listing = actions.add_parser("list", help="list robots defined in dnfs.toml", allow_abbrev=False)
            listing.add_argument("--dnfs-config", metavar="FILE",
                                 help="default: the runtime dnfs.toml or MYBOT_DNFS_CONFIG")
            scaffold = actions.add_parser("init", help="write an annotated dnfs.toml template",
                                          allow_abbrev=False)
            scaffold.add_argument("--path", metavar="FILE", help="target path (default: the runtime dnfs.toml)")
            scaffold.add_argument("--force", action="store_true", help="overwrite an existing file")
            groups = actions.add_parser("groups", help="list remote child nodes under a pid (read-only)",
                                        allow_abbrev=False)
            groups.add_argument("--pid", type=bounded_int(0, 2 ** 31 - 1), default=0,
                                help="parent node id (default: 0, the root)")
            groups.add_argument("--base-url", metavar="URL", help="dnfs base URL (default: https://qsont.me)")
            groups.add_argument("--dnfs-config", metavar="FILE", help="read base_url from this dnfs.toml")
            continue
        if name == "discover":
            command.add_argument("--buses", default="all",
                                 help="comma-separated subset of i2c,spi,uart,ftdi or all (default: all)")
            command.add_argument("--probe", action="store_true",
                                 help="briefly open each real UART port to report in-use state;"
                                      " nothing is written, but DTR/RTS may pulse")
            continue
        if name in {"agent", "gui"}:
            command.add_argument("--role", metavar="NAME",
                                 help="load prompts, skills, MCP and persistent history from roles/NAME in the runtime directory")
            command.add_argument("--no-prompt-stats", action="store_true",
                                 help="disable automatic host-generated prompt statistics")
        if name == "gui":
            # The window is always agent-centric: no agent/controller mode switch.
            command.add_argument("--robot", metavar="FILE", help="structure SQL file to open with")
            command.add_argument("--source", choices=("filesystem", "dnfs"),
                                 help="override the GUI's configured robot source")
            command.add_argument("--world", metavar="FILE",
                                 help="use this local world for the initial local robot")
            command.add_argument("--dnfs-config", metavar="FILE",
                                 help="dnfs.toml manifest used when source is dnfs")
            command.add_argument("--task", help="pre-fill the prompt box (not sent automatically)")
            command.add_argument("--send-task", action="store_true",
                                 help="send --task automatically once serve is ready")
            command.add_argument("--no-splash", action="store_true",
                                 help="skip the entry screen and open the main window immediately")
            command.add_argument("--workspace-dir", metavar="DIR", help="workspace root (default: current directory)")
            command.add_argument("--module-path", action="append", metavar="DIR", help="trusted Lua module root; repeatable")
            command.add_argument("--camera-src-dir", metavar="DIR", help="local camera image root")
            command.add_argument("--scripts-dir", metavar="DIR", help="trusted .mt script root offered to the agent")
            command.add_argument("--skills-dir", metavar="DIR", help="operator skill directories")
            command.add_argument("--mcp-config", metavar="FILE",
                                 help="initial operator mcpServers JSON file (saved as a preference)")
            command.add_argument("--model", help="provider:model; defaults to MYBOT_MODEL")
            command.add_argument("--base-url", help="provider endpoint; defaults to MYBOT_BASE_URL")
            command.add_argument("--api-key-env", help="environment variable holding the API key")
            command.add_argument("--read-var", action="append", default=[], metavar="NAME", help="allowlist a readable variable; repeatable")
            command.add_argument("--camera-var", action="append", default=[], metavar="NAME", help="allow image capture from this Camera variable; repeatable")
            command.add_argument("--allow-actions", action="store_true", help="start with agent action approval disabled")
            command.add_argument("--allow-hardware", action="store_true", help="start with physical device access checked")
            command.add_argument("--max-requests", type=bounded_int(1, 100), default=20, help="model requests per task (default: 20)")
            command.add_argument("--max-tool-calls", type=bounded_int(1, 1000), default=40, help="tool calls per task (default: 40)")
            command.add_argument("--prompt-file", metavar="FILE",
                                 help="additional operator prompt/profile (UTF-8, max 8 KiB); does not replace runtime USER")
            command.add_argument("--context-bytes", type=bounded_int(0, 64 * 1024), default=4 * 1024,
                                 help="bounded project-context budget; 0 disables it (default: 4096)")
            command.add_argument("--intent", choices=("auto", "off", "chat", "inspect", "control",
                                                      "author", "diagnose"), default="auto",
                                 help="intent routing: auto restricts tools by the request; off disables it")
            command.add_argument("--sandbox", choices=("off", "auto", "bwrap"), default="auto",
                                 help="shell sandbox: protected prompts require usable bubblewrap; off blocks agent shell")
            command.add_argument("--web", action="store_true",
                                 help="enable web_fetch and (with --search-endpoint) web_search; needs pymybot[web]")
            command.add_argument("--allow-web", action="store_true",
                                 help="preapprove web requests; requires --web")
            command.add_argument("--search-endpoint", metavar="URL",
                                 help="SearXNG base URL for web_search; requires --web")
            command.add_argument("--timeout", type=positive_timeout, default=180, metavar="SECONDS",
                                 help="per-task wall-clock budget (default: 180)")
            continue
        if name == "mcp":
            command.add_argument("--transport", choices=("stdio", "http"), default="stdio",
                                 help="MCP transport: stdio (default) or Streamable HTTP")
            command.add_argument("--host", metavar="ADDR", default=None,
                                 help="HTTP bind address (default: 127.0.0.1; requires --transport http)")
            command.add_argument("--port", type=bounded_int(1, 65535), metavar="PORT", default=None,
                                 help="HTTP listen port (default: 8765; requires --transport http)")
            command.add_argument("--robot", metavar="FILE",
                                 help="structure SQL file (at most 8 MiB); defaults to the config file")
            command.add_argument("--module-path", action="append", metavar="DIR",
                                 help="trusted Lua module root; repeatable")
            command.add_argument("--camera-src-dir", metavar="DIR", help="explicit local camera image root")
            command.add_argument("--scripts-dir", default=default_scripts_dir(), metavar="DIR",
                                 help="trusted .mt script root; default: packaged assets/scripts, else source scripts")
            command.add_argument("--skills-dir", default=asset_path("skills"), metavar="DIR",
                                 help="operator skill root; default: packaged assets/skills, else source skills")
            command.add_argument("--allow-execution", action="store_true",
                                 help="permit action scripts, variable reads and camera capture; "
                                      "static tools stay available either way")
            command.add_argument("--debug-tool-errors", action="store_true",
                                 help="include bounded driver diagnostics on stderr only (may contain secrets)")
            command.add_argument("--allow-hardware", action="store_true",
                                 help="permit physical devices; requires --allow-execution")
            command.add_argument("--read-var", type=safe_ident, action="append", default=[], metavar="NAME",
                                 help="allowlist a readable variable; repeatable")
            command.add_argument("--camera-var", type=safe_ident, action="append", default=[], metavar="NAME",
                                 help="allow image capture from this declared Camera variable; repeatable")
            command.add_argument("--timeout", type=positive_timeout, default=180, metavar="SECONDS",
                                 help=f"cooperative execution budget, >0 and <={MAX_TIMEOUT} (default: 180)")
            command.add_argument("--var", type=variable, action="append", default=[], metavar="NAME=VALUE",
                                 help="session alias binding and Alias/Vars structure override; repeatable")
            command.add_argument("--var-env", type=variable_env, action="append", default=[], metavar="NAME=ENVVAR",
                                 help="session alias binding read from an environment variable at run time; repeatable")
            command.add_argument("--source", choices=("filesystem", "dnfs"), default="filesystem",
                                 help="load structure/drivers/scripts from the local filesystem or dnfs")
            command.add_argument("--world", metavar="FILE",
                                 help="world spec (TOML) describing the simulated body; "
                                      "with --source dnfs the robot's own world is used")
            command.add_argument("--dnfs-config", metavar="FILE",
                                 help="dnfs.toml manifest (default: the runtime dnfs.toml or MYBOT_DNFS_CONFIG)")
            command.add_argument("--dnfs-robot", metavar="NAME", help="robot name in dnfs.toml (default: --robot)")
            command.add_argument("--refresh", action="store_true", help="force re-download of the dnfs cache")
            command.add_argument("--cached-only", action="store_true",
                                 help="reuse a complete dnfs cache without contacting the server")
            continue
        if name == "sessions":
            command.add_argument("--no-agent", action="store_true",
                                 help="accepted for CLI consistency; sessions never uses a model")
            command.add_argument("--prune", action="store_true",
                                 help="delete old transcripts instead of listing them")
            command.add_argument("--delete", action="append", default=[], metavar="ID",
                                 help="delete one session directory by id; repeatable")
            command.add_argument("--keep", type=bounded_int(1, 10_000), default=20,
                                 help="keep the newest N sessions (default: 20)")
            command.add_argument("--older-than", type=bounded_int(0, 3650), metavar="DAYS",
                                 help="only prune sessions at least DAYS old")
            command.add_argument("--dry-run", action="store_true",
                                 help="show what --prune/--delete would remove")
            command.add_argument("--yes", action="store_true",
                                 help="confirm deletion (required with --prune/--delete)")
            continue
        command.add_argument("--no-agent", action="store_true",
                             help="disable agent.* methods" if name == "serve"
                             else "bypass the model; agent entry requires --input MT")
        if name in {"serve", "agent"}:
            command.add_argument("--no-session-log", action="store_true",
                                 help="do not write conversation transcripts under the runtime sessions directory")
        if name == "scripts":
            command.add_argument("--scripts-dir", help="default: packaged assets/scripts, else source scripts")
            continue
        if name in {"serve", "doctor"}:
            continue
        command.add_argument("--robot", metavar="FILE", help="structure SQL file (at most 8 MiB);"
                             " with --source dnfs this is the robot name from dnfs.toml."
                             " Defaults to the config file")
        command.add_argument("--module-path", action="append", metavar="DIR", help="trusted Lua module root; repeatable")
        command.add_argument("--camera-src-dir", metavar="DIR", help="explicit local camera image root")
        command.add_argument("--source", choices=("filesystem", "dnfs"), default="filesystem",
                             help="where to load structure/drivers/scripts from (default: filesystem)")
        command.add_argument("--world", metavar="FILE",
                             help="world spec (TOML) describing the simulated body; "
                                  "with --source dnfs the robot's own world is used")
        command.add_argument("--dnfs-config", metavar="FILE",
                             help="dnfs.toml manifest (default: ~/.mybot/dnfs.toml or MYBOT_DNFS_CONFIG)")
        command.add_argument("--dnfs-robot", metavar="NAME",
                             help="robot name in dnfs.toml (default: the --robot value)")
        command.add_argument("--refresh", action="store_true",
                             help="force re-download of the dnfs cache instead of reusing a matching fingerprint")
        command.add_argument("--cached-only", action="store_true",
                             help="reuse a complete dnfs cache without contacting the server; "
                                  "only an incomplete cache falls back to the network")
        if name in {"check", "run", "compile", "agent"}:
            command.add_argument("--input", metavar="MT", help="direct action script (agent entry requires --no-agent);"
                                 " defaults to the config file for run")
        if name == "compile":
            command.add_argument("--emit", choices=("cir", "ll", "bc", "obj", "so"), required=True)
            command.add_argument("--target", help="LLVM target triple (defaults to host)")
            command.add_argument("--opt", type=bounded_int(0, 3), default=2)
            command.add_argument("--verify-z3", action="store_true", help="run SMT and per-program checks")
            command.add_argument("--stats", action="store_true", help="include lowering counts and proof names in stdout JSON")
            command.add_argument("-o", "--output", help="output file (defaults to input with format suffix)")
        if name == "run":
            command.add_argument("--backend", choices=("auto", "interpreter", "llvm"), default="llvm",
                                 help="MT execution backend (default: strict llvm, auto allows availability fallback)")
        if name in {"run", "agent"}:
            schedule = command.add_argument_group("MT Parallel (operator settings for action scripts)")
            schedule.add_argument("--parallel-depth", choices=("shared", "path"),
                                  help="shared nesting limit (default) or per-path depth")
            schedule.add_argument("--parallel-yield", choices=("row", "action"),
                                  help="yield per row (default) or skip redundant Reflex returns")
            schedule.add_argument("--parallel-wait", choices=("blocking", "timer"),
                                  help="blocking (default) or cooperative pure Lua Timer waits")
        if name in {"query", "apply-sql"}:
            command.add_argument("--sql", required=True, metavar="TEXT", help="SQL text (at most 8 MiB)")
        if name in {"run", "sample", "apply-sql", "agent"}:
            command.add_argument("--allow-hardware", action="store_true",
                                 help="permit physical devices; activation itself may write, even for sample")
        if name in {"run", "sample", "agent"}:
            command.add_argument("--timeout", type=positive_timeout, default=180, metavar="SECONDS",
                                 help=f"cooperative execution/task budget, >0 and <={MAX_TIMEOUT} (default: 180)")
        command.add_argument("--var", type=variable, action="append", default=[], metavar="NAME=VALUE",
                             help="session alias binding (text) and Alias/Vars structure override;"
                                  " repeat with distinct names")
        command.add_argument("--var-env", type=variable_env, action="append", default=[], metavar="NAME=ENVVAR",
                             help="session alias binding read from an environment variable at run time;"
                                  " repeat with distinct names")
        if name == "sample":
            command.add_argument("--name", required=True, help="declared variable name")
            command.add_argument("--count", type=bounded_int(1, MAX_SAMPLES), default=1,
                                 help=f"number of samples, 1..{MAX_SAMPLES} (default: 1)")
            command.add_argument("--interval-ms", type=bounded_int(0, MAX_INTERVAL_MS), default=0,
                                 help=f"delay between samples, 0..{MAX_INTERVAL_MS} (default: 0)")
        if name == "agent":
            command.add_argument("--task", help="one natural-language task; omit for interactive TTY mode")
            command.add_argument("--model", help="provider:model; defaults to MYBOT_MODEL")
            command.add_argument("--base-url", help="provider endpoint; defaults to MYBOT_BASE_URL")
            command.add_argument("--api-key-env", help="environment variable holding the API key (never the key itself)")
            command.add_argument("--scripts-dir", help="trusted root of existing .mt scripts available to the agent")
            command.add_argument("--skills-dir", metavar="DIR",
                                 help="trusted root of operator skill directories (SKILL.md + markdown references);"
                                      " default: packaged assets/skills, else source skills")
            command.add_argument("--read-var", action="append", default=[], metavar="NAME", help="allowlist a readable variable; repeatable")
            command.add_argument("--camera-var", action="append", default=[], metavar="NAME", help="allow image capture from this declared Camera variable; repeatable")
            command.add_argument("--allow-actions", action="store_true",
                                 help="preapprove agent scripts/reads/capture for this session; does NOT imply --allow-hardware")
            command.add_argument("--enable-dnfs", action="store_true",
                                 help="expose dnfs tree-note tools (list/read/add/update/delete); writes always need approval. "
                                      "Configure [server] in --dnfs-config (default: the runtime dnfs.toml)")
            command.add_argument("--debug-tool-errors", action="store_true",
                                 help="include a bounded, sanitized driver error reason on stderr and in the tool receipt; "
                                      "operator opt-in, may reveal driver text")
            command.add_argument("--dnfs-prompts", metavar="NODE",
                                 help="load Agent prompt layers from this dnfs node (id or 'mybot/spider_prompts'); "
                                      "numbered children compose in order with no hash checks, and edits flush back on clean exit")
            command.add_argument("--workspace-dir", metavar="DIR",
                                 help="enable file tools in this existing directory; file contents may be sent to the model")
            command.add_argument("--enable-shell", action="store_true",
                                 help="enable host shell execution (requires --workspace-dir); uses the --sandbox backend")
            command.add_argument("--allow-shell", action="store_true",
                                 help="preapprove shell commands; requires --enable-shell; grants host-user permissions")
            command.add_argument("--allow-file-writes", action="store_true",
                                 help="preapprove workspace file creation/edits; requires --workspace-dir")
            command.add_argument("--max-requests", type=bounded_int(1, 100), default=20, help="model requests per task (default: 20)")
            command.add_argument("--max-tool-calls", type=bounded_int(1, 1000), default=40, help="tool calls per task (default: 40)")
            command.add_argument("--history-turns", type=bounded_int(1, 20), default=6,
                                 help="retained complete conversation turns (default: 6)")
            command.add_argument("--max-history-bytes", type=bounded_int(64 * 1024, 64 * 1024 * 1024),
                                 default=4 * 1024 * 1024,
                                 help="upper bound for retained conversation history (default: 4 MiB)")
            command.add_argument("--max-context-tokens", type=bounded_int(1024, 2 * 1024 * 1024),
                                 default=None,
                                 help="model context window including input, output and reserve; disabled by default")
            command.add_argument("--context-reserve-tokens", type=bounded_int(0, 64 * 1024), default=2048,
                                 help="safety reserve inside --max-context-tokens (default: 2048)")
            command.add_argument("--summarize-context", action="store_true",
                                 help="summarize the oldest turns before pruning when over --max-context-tokens;"
                                      " provider-agnostic, falls back to plain pruning on failure")
            command.add_argument("--summary-target-tokens", type=bounded_int(128, 4096), default=1024,
                                 help="max tokens for the generated summary (default: 1024)")
            command.add_argument("--summary-keep-recent-turns", type=bounded_int(0, 10), default=2,
                                 help="recent complete turns kept verbatim when summarizing (default: 2)")
            command.add_argument("--prompt-file", metavar="FILE",
                                 help="additional operator prompt/profile (UTF-8, max 8 KiB); does not replace runtime USER")
            command.add_argument("--context-bytes", type=bounded_int(0, 64 * 1024), default=4 * 1024,
                                 help="bounded project-context budget; 0 disables it (default: 4096)")
            command.add_argument("--intent", choices=("auto", "off", "chat", "inspect", "control",
                                                      "author", "diagnose"), default="auto",
                                 help="intent routing: auto restricts tools by the request; off disables it")
            command.add_argument("--sandbox", choices=("off", "auto", "bwrap"), default="auto",
                                 help="shell sandbox: protected prompts require usable bubblewrap; off blocks agent shell")
            command.add_argument("--web", action="store_true",
                                 help="enable web_fetch and (with --search-endpoint) web_search; needs pymybot[web]")
            command.add_argument("--allow-web", action="store_true",
                                 help="preapprove web requests; requires --web")
            command.add_argument("--search-endpoint", metavar="URL",
                                 help="SearXNG base URL for web_search; requires --web")
            command.add_argument("--mcp-config", metavar="FILE",
                                 help="operator mcpServers JSON file; exposes external MCP tools to the model")
            command.add_argument("--allow-mcp-tools", action="store_true",
                                 help="preapprove external MCP tool calls; requires --mcp-config")
    return p


ROBOT_COMMANDS = {"compile", "check", "hardware", "query", "run", "sample", "apply-sql", "agent", "mcp"}
BINDING_COMMANDS = ROBOT_COMMANDS | {"scripts"}


def _extract_config_option(arguments):
    """Pull ``--config FILE`` from anywhere in argv; it applies to every command."""
    value = None
    kept = []
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token == "--config":
            if index + 1 >= len(arguments):
                raise UsageError("--config requires a FILE argument")
            value = arguments[index + 1]
            index += 2
            continue
        if token.startswith("--config="):
            value = token.split("=", 1)[1]
            index += 1
            continue
        kept.append(token)
        index += 1
    return kept, value


def _seed_defaults(settings, command, preset, agent_options=True):
    """Config values become argparse defaults, so explicit flags still win."""
    seed = {}
    defaults = settings.section("defaults")
    # A role owns its skills and MCP configuration; seeding those too would trip
    # the "--role cannot be combined" validation.
    role = preset.get("role") or defaults.get("role")
    if command in ROBOT_COMMANDS:
        if defaults.get("source"):
            seed["source"] = defaults["source"]
        for key in ("dnfs_robot",):
            if preset.get(key) or defaults.get(key):
                seed[key] = preset.get(key) or defaults[key]
        if preset.get("timeout") is not None:
            seed["timeout"] = preset["timeout"]
    if command in {"agent", "mcp"} and agent_options:
        for key in ("read_var", "camera_var"):
            value = preset.get(key) or defaults.get(key)
            if value:
                seed[key] = list(value)
    paths = settings.section("paths")
    for dest, key in (("module_path", "module_path"), ("scripts_dir", "scripts_dir"),
                      ("skills_dir", "skills_dir"), ("camera_src_dir", "camera_src_dir")):
        if dest == "skills_dir" and role:
            continue
        value = preset.get(key) if preset.get(key) is not None else paths.get(key)
        if not value:
            continue
        seed[dest] = ([settings.resolve(item) for item in value]
                      if dest == "module_path" else settings.resolve(value))
    if command in {"agent", "mcp"} and not role:
        value = preset.get("mcp_config") or paths.get("mcp_config")
        if value:
            seed["mcp_config"] = settings.resolve(value)
    dnfs_config = preset.get("dnfs_config") or defaults.get("dnfs_config")
    if dnfs_config and command in ROBOT_COMMANDS | {"dnfs"}:
        seed["dnfs_config"] = settings.resolve(dnfs_config)
    if command != "agent" or not agent_options:
        return seed
    if role:
        seed["role"] = role
    agent = settings.section("agent")
    fallbacks = userconfig.agent_fallbacks(settings)
    for dest, value in (("model", fallbacks["model"]), ("base_url", fallbacks["base_url"]),
                        ("api_key_env", fallbacks["api_key_env"])):
        if value:
            seed[dest] = value
    if "timeout" in agent:
        seed["timeout"] = agent["timeout"]
    for dest in ("max_requests", "max_tool_calls", "history_turns", "max_history_bytes",
                 "max_context_tokens", "context_reserve_tokens", "summarize_context",
                 "summary_target_tokens", "summary_keep_recent_turns", "prompt_file",
                 "context_bytes", "intent", "sandbox", "web", "search_endpoint",
                 "enable_dnfs", "dnfs_prompts", "debug_tool_errors"):
        if dest in agent:
            seed[dest] = agent[dest]
    # File tools and the shell both need a workspace. [agent].workspace_dir names
    # one directly; otherwise enable_file_tools/enable_shell are a switch over
    # [paths].workspace, mirroring the GUI's single file-tools toggle.
    if agent.get("workspace_dir"):
        seed["workspace_dir"] = settings.resolve(agent["workspace_dir"])
    elif agent.get("enable_file_tools") or agent.get("enable_shell"):
        workspace = paths.get("workspace")
        if not workspace:
            raise UsageError(
                "[agent] enable_file_tools/enable_shell need a directory: set "
                f"[paths].workspace or [agent].workspace_dir in {settings.path}")
        # [paths].workspace is the base for every other relative path here, so it
        # must anchor at the config directory instead of re-anchoring at itself.
        base = Path(workspace).expanduser()
        seed["workspace_dir"] = str(base if base.is_absolute() else settings.path.parent / base)
    if agent.get("enable_shell"):
        seed["enable_shell"] = True
    if not agent.get("auto_stats", True):
        seed["no_prompt_stats"] = True
    if not agent.get("session_log", True):
        seed["no_session_log"] = True
    return seed


def _expand_user_paths(args):
    """Expand a quoted ``~`` once: the shell does not do it for ``'~/x'``."""
    for name in ("robot", "input", "camera_src_dir", "scripts_dir", "skills_dir",
                 "mcp_config", "workspace_dir", "prompt_file", "dnfs_config", "python"):
        value = getattr(args, name, None)
        if isinstance(value, str) and value.startswith("~"):
            setattr(args, name, str(Path(value).expanduser()))
    paths = getattr(args, "module_path", None)
    if isinstance(paths, list):
        args.module_path = [str(Path(item).expanduser()) if isinstance(item, str) else item
                            for item in paths]


def parse_args(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    arguments, config_path = _extract_config_option(arguments)
    if arguments in (["--version"], ["-V"]):
        print(f"pymybot {__version__}")
        raise SystemExit(0)
    commands = {"edge", "compile", "check", "hardware", "scripts", "query", "run", "sample", "apply-sql",
                 "agent", "gui", "serve", "mcp", "doctor", "sessions", "prompts", "roles", "new",
                 "discover", "assets", "dnfs", "config"}
    # --no-gui is a top-level switch: the GUI is the default entry, so drop it
    # before choosing a command, and let a subcommand keep its own semantics.
    no_gui = "--no-gui" in arguments
    if no_gui:
        arguments = [token for token in arguments if token != "--no-gui"]
    # --no-agent only means something to the command-line controller, so a
    # top-level use selects the CLI instead of failing against the GUI.
    head = []
    for token in arguments:
        if token in commands:
            break
        head.append(token)
    if "--no-agent" in head:
        no_gui = True
    if len(arguments) > 1 and arguments[0] == "--no-agent" and arguments[1] in commands:
        arguments[:2] = [arguments[1], "--no-agent"]
    if not arguments or arguments[0] not in commands | {"--help", "-h"}:
        arguments.insert(0, "agent" if no_gui else "gui")
    command = arguments[0]
    if command == "config":
        # `config init` must be able to repair a file that does not parse yet.
        settings = userconfig.Settings(
            Path(config_path).expanduser() if config_path else userconfig.default_path())
    else:
        try:
            settings = userconfig.load(config_path)
        except userconfig.ConfigError as exc:
            raise UsageError(str(exc)) from None
    defaults = settings.section("defaults")
    preset = settings.preset(defaults.get("robot", "")) if command in ROBOT_COMMANDS else {}
    build = parser()
    seed = _seed_defaults(settings, command, preset, agent_options="--no-agent" not in arguments)
    # --module-path replaces the search path, so a config default must not be
    # appended to; apply it after parsing only when the flag is absent.
    module_path = seed.pop("module_path", None)
    if command in build.subparsers:
        build.subparsers[command].set_defaults(**seed)
    args = build.parse_args(arguments)
    # Resolve config-derived paths only after argparse has chosen the source.
    # Relative input in DNFS mode is a name within the materialised scripts tree,
    # whereas explicitly supplied filesystem paths retain their CWD semantics.
    if command in ROBOT_COMMANDS:
        def config_path_or_name(value):
            return settings.resolve_or_keep(value) if args.source != "dnfs" else value

        robot = preset.get("robot") or defaults.get("robot")
        if args.robot is None and robot:
            args.robot = config_path_or_name(robot)
        with_input = command in {"run", "check", "compile"} or (command == "agent" and args.no_agent)
        if with_input and args.input is None and preset.get("input"):
            args.input = config_path_or_name(preset["input"])
    if module_path and not getattr(args, "module_path", None):
        args.module_path = module_path
    _expand_user_paths(args)
    args.config_path = str(settings.path)
    try:
        args.config_bindings = settings.bindings(preset) if command in BINDING_COMMANDS else {}
    except userconfig.ConfigError as exc:
        raise UsageError(str(exc)) from None
    args.api_key = (userconfig.agent_fallbacks(settings)["api_key"]
                    if command == "agent" and not getattr(args, "no_agent", False) else None)
    if (command in ROBOT_COMMANDS and not getattr(args, "robot", None)
            and not (command == "check" and args.input)):
        raise UsageError(f"--robot is required; pass it or set [defaults] robot / [robots.<name>] robot in "
                         f"{settings.path}")
    if command in {"compile", "run"} and not getattr(args, "input", None):
        raise UsageError(f"--input is required for {command}; pass it or set robots.<name>.input in {settings.path}")
    # --robot/--input default to the bundled asset roots: an absolute path or a
    # path that already exists relative to CWD wins, otherwise a bare or relative
    # name resolves under the bundled robots/scripts root. With --source dnfs the
    # values are robot/script *names* in dnfs.toml, so leave them untouched.
    if getattr(args, "source", "filesystem") != "dnfs":
        if getattr(args, "robot", None):
            args.robot = resolve_asset_relative(args.robot, "robots")
        if getattr(args, "input", None):
            args.input = resolve_asset_relative(args.input, "scripts")
    if args.command == "mcp":
        if args.allow_hardware and not args.allow_execution:
            raise UsageError("--allow-hardware requires --allow-execution")
        if args.transport == "http":
            if args.host is None:
                args.host = "127.0.0.1"
            elif (not args.host.strip() or args.host != args.host.strip()
                  or any(character.isspace() for character in args.host)):
                raise UsageError("--host must be a non-empty host name or address without whitespace")
            if args.port is None:
                args.port = 8765
        else:
            if args.host is not None or args.port is not None:
                raise UsageError("--host/--port require --transport http")
            args.host = "127.0.0.1"
            args.port = 8765
        return args
    if args.command != "agent":
        return args  # Existing subcommands always bypass the model.
    if args.no_agent:
        if (args.task is not None or args.model or args.base_url or args.api_key_env
                or args.allow_actions or args.read_var or args.camera_var or args.workspace_dir
                or args.enable_shell or args.allow_shell or args.allow_file_writes
                 or args.mcp_config or args.allow_mcp_tools or args.prompt_file or args.no_prompt_stats
                 or args.role or args.intent != "auto" or args.web or args.allow_web or args.search_endpoint):
            raise UsageError("--no-agent cannot be combined with model/task/agent tool options")
        if not args.input:
            raise UsageError("--no-agent requires --input MT; or use check/hardware/query/run/sample directly")
        args.command = "run"
        return args
    if (args.enable_shell or args.allow_file_writes) and not args.workspace_dir:
        raise UsageError("--enable-shell/--allow-file-writes require --workspace-dir")
    if args.role and (args.skills_dir or args.mcp_config):
        raise UsageError("--role owns its skills and MCP configuration; do not combine it with --skills-dir/--mcp-config")
    if args.allow_shell and not args.enable_shell:
        raise UsageError("--allow-shell requires --enable-shell")
    if args.allow_web and not args.web:
        raise UsageError("--allow-web requires --web")
    if args.search_endpoint and not args.web:
        raise UsageError("--search-endpoint requires --web")
    if args.allow_mcp_tools and not (args.mcp_config or args.role):
        raise UsageError("--allow-mcp-tools requires --mcp-config or --role")
    if args.input:
        raise UsageError("--input requires --no-agent or the run command; use --task for an agent")
    if args.task is None and not sys.stdin.isatty():
        raise UsageError("Non-interactive agent mode requires --task; use --no-agent --input for direct execution")
    if args.task is not None:
        checked_text(args.task, 16 * 1024)
        if not args.task.strip():
            raise UsageError("--task must not be empty")
    for name in [*args.read_var, *args.camera_var]:
        safe_ident(name)
    args.scripts_dir = args.scripts_dir or default_scripts_dir()
    return args


def default_scripts_dir():
    return asset_path("scripts")


ASSET_SUFFIXES = {"robots": (".sql",), "modules": (".py", ".lua"), "scripts": (".mt",)}


def resolve_asset_relative(value, kind):
    """Resolve a possibly-relative --robot/--input against its bundled asset root.

    Absolute paths and paths that already exist relative to CWD are returned
    unchanged; any other relative name resolves under the bundled asset root.
    """
    if value is None:
        return None
    path = Path(value)
    if path.is_absolute() or path.exists():
        return value
    return str(asset_path(kind) / value)


def _asset_root(kind):
    root = asset_path(kind)
    if not root.is_dir():
        raise UsageError(f"Asset root for '{kind}' does not exist: {root}")
    return root.resolve()


def _asset_target(kind, rel):
    """Resolve a relative asset path safely under its kind root."""
    if not isinstance(rel, str) or not rel or rel.strip() != rel:
        raise UsageError("Asset path must be a non-empty, trimmed relative path")
    candidate = Path(rel)
    if candidate.is_absolute():
        raise UsageError("Asset path must be relative to the asset root")
    root = _asset_root(kind)
    target = (root / candidate).resolve()
    if target != root and root not in target.parents:
        raise UsageError("Asset path escaped the asset root")
    if target.suffix not in ASSET_SUFFIXES[kind]:
        raise UsageError(
            f"Asset path for '{kind}' must end in one of {', '.join(ASSET_SUFFIXES[kind])}")
    return root, target


def assets_command(args):
    """List or read bundled robots/modules/scripts files."""
    action = args.asset_action
    if action == "list":
        kinds = ("robots", "modules", "scripts") if args.kind == "all" else (args.kind,)
        listed = {}
        for kind in kinds:
            root = _asset_root(kind)
            files = sorted(
                path.relative_to(root).as_posix()
                for path in root.rglob("*")
                if path.suffix in ASSET_SUFFIXES[kind]
                and path.is_file() and not path.is_symlink())
            listed[kind] = {"root": str(root), "files": files}
        if args.kind == "all":
            return {"assets": listed, "activated": False}
        return {"kind": args.kind, **listed[args.kind], "activated": False}
    root, target = _asset_target(args.kind, args.path)
    relative = target.relative_to(root).as_posix()
    if not target.is_file() or target.is_symlink():
        raise UsageError(f"Asset is not an existing regular file: {relative}")
    content = read_file(target)
    return {"kind": args.kind, "path": relative,
            "bytes": len(content.encode("utf-8")), "content": content}


def agent_report(settings):
    """Model/key-variable state without a request and without the key value."""
    if settings is None:
        return {"model": None, "base_url": None, "api_key_env": None, "api_key_present": False}
    fallbacks = userconfig.agent_fallbacks(settings)
    env_name = fallbacks["api_key_env"]
    present = bool(fallbacks["api_key"]) or bool(env_name and os.environ.get(env_name, "").strip())
    return {"model": fallbacks["model"] or None, "base_url": fallbacks["base_url"],
            "api_key_env": env_name, "api_key_present": present,
            "api_key_in_file": settings.has_secret()}


def device_report(settings):
    """Read-only existence/permission checks for configured device bindings."""
    if settings is None:
        return {"configured": 0, "items": []}
    try:
        devices = settings.devices(settings.preset(settings.get("defaults.robot", "")))
    except userconfig.ConfigError as exc:
        return {"configured": 0, "items": [], "error": str(exc)}
    items = []
    for name, path in sorted(devices.items()):
        entry = {"name": name, "path": path}
        if path.startswith("/"):
            target = Path(path)
            entry["exists"] = target.exists()
            if entry["exists"] and sys.platform != "win32":
                entry["writable"] = os.access(target, os.W_OK)
                if not entry["writable"]:
                    group = ("dialout" if "/tty" in path else
                             "i2c" if path.startswith("/dev/i2c") else
                             "spi" if path.startswith("/dev/spidev") else "")
                    entry["hint"] = (f"add the user to the {group} group, or fix udev permissions"
                                     if group else "the device exists but is not writable")
        items.append(entry)
    return {"configured": len(items), "items": items}


def doctor():
    """Report the interpreter, dependencies and assets without hardware I/O."""
    required = [
        ("lupa", "lupa", "Lua runtime"),
        ("sqlparse", "sqlparse", "SQL tokenizer"),
        ("serial", "pyserial", "UART"),
        ("pyftdi", "pyftdi", "I2C/SPI"),
        ("PIL", "pillow", "image codecs"),
    ]
    optional = [
        ("av", "av", "camera capture", "pip install pymybot[camera]"),
        ("pydantic_ai", "pydantic-ai-slim", "agent mode", "pip install pymybot[agent]"),
        ("mcp", "mcp", "MCP server and agent client", "pip install pymybot[mcp]"),
        ("PySide6.QtWidgets", "PySide6", "GUI", "pip install pymybot[gui]"),
        ("httpx", "httpx", "web fetch", "pip install pymybot[web]"),
        ("bs4", "beautifulsoup4", "HTML extraction", "pip install pymybot[web]"),
    ]

    def module_check(module, distribution, label, *, optional_check=False, hint=""):
        entry = {"name": module, "label": label, "optional": optional_check}
        try:
            importlib.import_module(module)
        except Exception as exc:
            entry["status"] = "warning" if optional_check else "missing"
            if hint:
                entry["hint"] = hint
            entry["error"] = type(exc).__name__
            return entry
        entry["status"] = "ok"
        if distribution:
            try:
                entry["version"] = importlib.metadata.version(distribution)
            except importlib.metadata.PackageNotFoundError:
                pass
        return entry

    checks = [module_check(module, distribution, label) for module, distribution, label in required]
    checks.extend(module_check(module, distribution, label, optional_check=True, hint=hint)
                  for module, distribution, label, hint in optional)
    if checks[0]["status"] == "ok":
        try:
            from .runtime import LUA_BACKEND, LUA_FFI
        except Exception as exc:
            checks[0]["status"] = "missing"
            checks[0]["error"] = type(exc).__name__
            checks[0]["hint"] = "Install a lupa wheel with LuaJIT or standard Lua support"
        else:
            checks[0]["backend"] = LUA_BACKEND
            if not LUA_FFI:
                checks.append({"name": "lua.ffi", "label": "LuaJIT FFI", "optional": True,
                               "status": "warning",
                               "detail": "LuaJIT is unavailable; standard Lua fallback is active; "
                                         "FFI-based drivers are unsupported"})
    if sys.platform.startswith("linux"):
        # smbus2 ships in the base Linux install; spidev stays opt-in because it
        # usually builds from source. Report both before a driver open fails.
        i2c = module_check("smbus2", "smbus2", "I2C (/dev/i2c-*)")
        if i2c["status"] != "ok":
            i2c["hint"] = "Install the Linux I2C dependency: pip install 'smbus2>=0.5'"
        checks.append(i2c)
        checks.append(module_check(
            "spidev", "spidev", "SPI (/dev/spidev*)", optional_check=True,
            hint="SPI needs spidev: pip install 'spidev>=3.6' "
                 "(source checkout: pip install -e '.[linux]')"))
    from .sandbox import backend_status
    checks.append(backend_status())

    suffixes = {"modules": (".py", ".lua"), "robots": (".sql",), "scripts": (".mt",),
                "skills": (".md",), "prompts": (".md", ".json")}
    assets = {}
    for name, extensions in suffixes.items():
        path = asset_path(name)
        count = sum(1 for suffix in extensions for _ in path.rglob("*" + suffix)) if path.is_dir() else 0
        assets[name] = {"path": str(path), "exists": path.is_dir(), "files": count}
    # Validate the bundle, never initialize or consult the operator's runtime home.
    try:
        from .prompts import PromptLibrary
        defaults = asset_path("prompts")
        validation = PromptLibrary(home=defaults, defaults=defaults).validate_defaults()
        assets["prompts"].update(valid=True, validation=validation)
    except Exception as exc:
        assets["prompts"].update(valid=False, error={"type": type(exc).__name__, "message": str(exc)})
    python_ok = sys.version_info >= (3, 11)
    settings = None
    try:
        settings = userconfig.load()
        config_report = {"path": str(settings.path), "exists": settings.exists,
                         "sections": sorted(settings.data),
                         "api_key_env": settings.get("agent.api_key_env") or None,
                         "api_key_in_file": settings.has_secret(),
                         "warnings": settings.warnings}
    except userconfig.ConfigError as exc:
        config_report = {"path": str(userconfig.default_path()), "exists": True,
                         "error": str(exc), "warnings": []}
    # Bundled assets/prompts may be migrated to dnfs and absent from the checkout;
    # the health verdict tracks interpreter/dependency checks, not demo assets.
    healthy = python_ok and all(
        item["status"] == "ok" for item in checks if not item["optional"])
    try:
        module_path_list = [str(path) for path in module_roots()]
    except Exception:
        module_path_list = []
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "healthy": healthy,
        "python_supported": python_ok,
        "config": config_report,
        "agent": agent_report(settings),
        "devices": device_report(settings),
        "assets": assets,
        "module_paths": module_path_list,
        "checks": checks,
    }


def list_scripts(directory):
    root = Path(directory).resolve(strict=True)
    if not root.is_dir():
        raise SecurityError("Scripts root must be an existing directory")
    scripts = []
    def walk_error(error):
        raise error
    for base, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        dirs[:] = [name for name in dirs if not (Path(base) / name).is_symlink()]
        for name in files:
            path = Path(base) / name
            if path.suffix == ".mt" and not path.is_symlink() and path.is_file():
                scripts.append(path.relative_to(root).as_posix())
    return {"scripts_dir": str(root), "scripts": sorted(scripts), "activated": False}


def sample(robot, args, stop):
    budget = Budget(stop, args.timeout)
    # Referenced variables may also read Lua; give them the same deadline.
    previous = [(var, var.budget) for var in robot.registry.values() if hasattr(var, "budget")]
    samples, size = [], 0
    try:
        for var, _ in previous:
            var.budget = budget
        target = robot.registry.require(args.name)
        last_count = 0
        for index in range(args.count):
            budget.check()
            if index:
                remaining = max(0, budget.deadline - time.monotonic())
                stop.wait(min(args.interval_ms / 1000, remaining))
                budget.check()
            if target.kind == "daemon":
                value = target.wait_for_sample(after=last_count, timeout=max(0, budget.deadline - time.monotonic()))
                last_count = value["count"]
            else:
                value = target.read()
            budget.check()
            if isinstance(value, dict):
                ensure_ok(value, f"sample {args.name}")
            size += len(dumps(value).encode("utf-8"))
            if size > MAX_BODY:
                raise SecurityError("Samples exceed the 8 MiB result budget")
            samples.append(value)
        return {"name": args.name, "samples": samples}
    finally:
        for var, old_budget in previous:
            var.budget = old_budget


def prompt_command(args):
    """Operator-only management; approve destructive recovery before opening the library."""
    if args.prompt_action == "restore" and args.restore_all and not args.yes:
        if not sys.stdin.isatty():
            raise UsageError("prompts restore --all requires --yes in non-interactive mode")
        print("Back up all runtime prompts and replace them with bundled defaults? [y/N] ",
              end="", file=sys.stderr, flush=True)
        if sys.stdin.readline().strip().lower() not in {"y", "yes"}:
            raise UsageError("Prompt restore cancelled; use --all --yes to confirm")
    from .prompts import PromptLibrary
    library = PromptLibrary()
    if args.prompt_action == "list":
        if not library.home.exists():
            library.ensure_home()
        return {"root": str(library.home), "layers": library.list_layers()}
    return library.restore(missing_only=not args.restore_all)


def role_command(args):
    from .roles import clear_role_history, create_role, list_roles, load_role, roles_root
    if args.role_action == "list":
        return {"root": str(roles_root()), "roles": list_roles()}
    if args.role_action == "create":
        return create_role(args.name, description=args.description,
                           skills_from=args.skills_dir, mcp_from=args.mcp_config).info()
    if args.role_action == "show":
        return load_role(args.name).info()
    if not args.yes:
        raise UsageError("roles clear-history requires --yes")
    return clear_role_history(args.name)


def _apply_dnfs_source(args):
    """When --source dnfs is set, materialise the robot and rewrite path args."""
    from .source import DnfsSource, SourceError, load_dnfs_config
    robot_name = getattr(args, "dnfs_robot", None) or args.robot
    refresh = bool(getattr(args, "refresh", False))
    cached_only = bool(getattr(args, "cached_only", False))
    if refresh and cached_only:
        raise UsageError("--refresh and --cached-only are mutually exclusive")
    try:
        config = load_dnfs_config(getattr(args, "dnfs_config", None))
        layout = DnfsSource(config, refresh=refresh, cached_only=cached_only).prepare(robot_name)
    except SourceError as exc:
        raise UsageError(str(exc)) from None
    spec = config.robots.get(robot_name)
    if spec is not None and spec.prompts and not getattr(args, "dnfs_prompts", None):
        args.dnfs_prompts = spec.prompts
    args.robot = str(layout.structure)
    args.structure_base = layout.scripts_dir
    args.module_path = [str(path) for path in layout.module_paths]
    if getattr(args, "world", None) is None and layout.world is not None:
        args.world = str(layout.world)
        args.cached_world = True
        args.instance_modules = layout.instance_modules
    if getattr(args, "input", None):
        try:
            args.input = str(layout.resolve_input(args.input))
        except SourceError as exc:
            raise UsageError(str(exc)) from None
    if hasattr(args, "scripts_dir"):
        args.scripts_dir = str(layout.scripts_dir)


DNFS_INIT_TEMPLATE = """\
# dnfs.toml -- operator-owned map from a robot to its dnfs tree nodes.
# Load a robot's structure/drivers/scripts from qsont.me with --source dnfs.
# Default path: ~/.mybot/dnfs.toml (override: --dnfs-config or MYBOT_DNFS_CONFIG).
# Read public nodes needs no credentials; set [server].username + export
# MYBOT_DNFS_PASSWORD only to read private nodes or to push changes.

[server]
base_url   = "https://qsont.me"
target_url = "http://127.0.0.1:8006"

# root      : robot subtree root -- int pid or a title under pid 0 (e.g. "mybot").
# structure : structure SQL node, located by "/"-separated child titles from root.
# modules   : driver groups; each child TITLE is a module-relative path
#             (e.g. "lib/hal/i2c.lua" -> <modules>/lib/hal/i2c.lua).
# scripts   : action-script groups, written under <scripts>/<subdir>/<title>.
#             "spider" == { group = "spider", subdir = "spider" }.
[robots.example]
root      = 869
structure = "A2/spider1.sql"
modules   = ["basic"]
scripts   = ["spider"]
"""


def dnfs_command(args):
    from .source import SourceError, default_config_path, discover_config_path, load_dnfs_config
    action = args.dnfs_action
    if action == "list":
        path = Path(args.dnfs_config).expanduser() if getattr(args, "dnfs_config", None) else discover_config_path()
        try:
            config = load_dnfs_config(path)
        except SourceError as exc:
            raise UsageError(str(exc)) from None
        robots = [{"name": robot.name, "root": robot.root, "structure": robot.structure,
                   "world": robot.world, "prompts": robot.prompts,
                   "modules": list(robot.modules),
                   "scripts": [{"group": item.group, "subdir": item.subdir} for item in robot.scripts]}
                  for robot in config.robots.values()]
        return {"config": str(path), "base_url": config.base_url,
                "cache_root": str(config.cache_root), "robots": robots}
    if action == "init":
        target = Path(args.path).expanduser() if getattr(args, "path", None) else default_config_path()
        if target.exists() and not args.force:
            raise UsageError(f"{target} already exists; use --force to overwrite")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(DNFS_INIT_TEMPLATE, encoding="utf-8")
        return {"written": str(target)}
    # groups: read-only remote tree inspection to help author the mapping.
    from .qsont_notes import DEFAULT_BASE_URL, QsontNotesClient, QsontNotesError
    base_url = args.base_url
    if not base_url and getattr(args, "dnfs_config", None):
        try:
            base_url = load_dnfs_config(args.dnfs_config).base_url
        except SourceError as exc:
            raise UsageError(str(exc)) from None
    client = QsontNotesClient(base_url or DEFAULT_BASE_URL, timeout=30.0)
    try:
        children = [{"id": node["id"], "title": node.get("title"),
                     "child_count": node.get("child_count"), "sp_type": node.get("sp_type")}
                    for node in client.iter_children(args.pid)]
    except QsontNotesError as exc:
        raise UsageError(f"dnfs groups: {exc}") from None
    return {"base_url": client.base_url, "pid": args.pid, "children": children}


def config_command(args):
    """Operator-owned config.toml; no robot or model is touched."""
    action = args.config_action
    path = (Path(args.config_path).expanduser() if getattr(args, "config_path", None)
            else userconfig.default_path())
    if action == "show":
        try:
            settings = userconfig.load(path)
        except userconfig.ConfigError as exc:
            raise UsageError(str(exc)) from None
        fallbacks = userconfig.agent_fallbacks(settings)
        return {"path": str(settings.path), "exists": settings.exists,
                "sections": userconfig.redacted(settings), "warnings": settings.warnings,
                "effective": {"model": fallbacks["model"], "base_url": fallbacks["base_url"],
                              "api_key_env": fallbacks["api_key_env"],
                              "api_key": "***" if fallbacks["api_key"] else None}}
    if action == "init":
        target = Path(args.path).expanduser() if getattr(args, "path", None) else path
        if target.exists() and not args.force:
            raise UsageError(f"{target} already exists; use --force to overwrite")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(userconfig.template(), encoding="utf-8")
        userconfig.restrict(target)
        return {"written": str(target)}
    if action == "set":
        if args.unset == (args.value is not None):
            raise UsageError("config set needs a VALUE, or --unset without one")
        changes = {args.key: None if args.unset else userconfig.parse_value(args.value)}
        try:
            userconfig.set_values(path, changes)
        except userconfig.ConfigError as exc:
            raise UsageError(str(exc)) from None
        return {"path": str(path), "key": args.key, "unset": bool(args.unset)}
    if action == "export":
        try:
            settings = userconfig.load(path)
        except userconfig.ConfigError as exc:
            raise UsageError(str(exc)) from None
        target = Path(args.path).expanduser()
        if target.resolve() == Path(path).expanduser().resolve():
            raise UsageError("config export refuses to overwrite the live configuration; choose another path")
        if target.exists() and not args.force:
            raise UsageError(f"{target} already exists; use --force to overwrite")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(userconfig.canonical(settings), encoding="utf-8")
        userconfig.restrict(target)
        return {"path": str(target), "secrets": False}
    source = Path(args.file).expanduser()
    if not source.is_file():
        raise UsageError(f"config import: {source} is not an existing file")
    try:
        settings = userconfig.load(source)
        changes = userconfig.flatten(settings.data)
        userconfig.set_values(path, changes)
    except userconfig.ConfigError as exc:
        raise UsageError(str(exc)) from None
    return {"path": str(source), "target": str(path), "keys": len(changes)}


def execute(args, stop):
    if args.command == "edge":
        from .edge.cli import execute as edge_command
        return edge_command(args)
    if args.command == "new":
        from .scaffold import create_robot
        return create_robot(args.dir, args.name, force=args.force)
    if args.command == "assets":
        return assets_command(args)
    if args.command == "dnfs":
        return dnfs_command(args)
    if args.command == "config":
        return config_command(args)
    if args.command == "discover":
        from .discover import DiscoveryError, discover, parse_buses
        try:
            return discover(parse_buses(args.buses), probe=args.probe)
        except DiscoveryError as exc:
            raise UsageError(str(exc)) from None
    if args.command == "doctor":
        return doctor()
    if args.command == "prompts":
        return prompt_command(args)
    if args.command == "roles":
        return role_command(args)
    if args.command == "sessions":
        from .session_log import delete_sessions, list_sessions, prune_sessions, session_root
        if args.prune and args.delete:
            raise UsageError("--prune and --delete are mutually exclusive")
        if args.delete or args.prune:
            if args.dry_run and args.yes:
                raise UsageError("choose --dry-run or --yes, not both")
            if not args.yes and not args.dry_run:
                raise UsageError("--prune/--delete require --yes or --dry-run")
            if args.delete and (args.keep != 20 or args.older_than is not None):
                raise UsageError("--keep/--older-than require --prune")
            try:
                if args.delete:
                    return delete_sessions(args.delete, dry_run=args.dry_run)
                return prune_sessions(keep=args.keep, older_than_days=args.older_than,
                                      dry_run=args.dry_run)
            except ValueError as exc:
                raise UsageError(str(exc)) from None
        if (args.keep != 20 or args.older_than is not None
                or args.dry_run or args.yes):
            raise UsageError("--keep/--older-than/--dry-run/--yes require --prune/--delete")
        return {"root": str(session_root()), "sessions": list_sessions()}
    if args.command == "scripts":
        return list_scripts(args.scripts_dir or default_scripts_dir())
    if args.command == "gui":
        hide_console_window()
        from .gui import GuiUnavailable, run_gui
        try:
            return run_gui(args)
        except GuiUnavailable as exc:
            raise RuntimeError(
                f"Cannot open the GUI ({exc}); pass --no-gui for the command-line interface"
            ) from None
    if args.command == "serve":
        from .serve import run_server
        return run_server(stop, enable_agent=not args.no_agent,
                          enable_session_log=not args.no_session_log,
                          config_path=getattr(args, "config_path", None) or None)
    if args.command == "mcp":
        try:
            from .mcp_server import run_server
        except ModuleNotFoundError as exc:
            raise RuntimeError(f"MCP dependencies unavailable ({exc}); install pymybot[mcp] "
                               "(source checkout: pip install -e '.[mcp]')") from exc
        if getattr(args, "source", "filesystem") == "dnfs":
            _apply_dnfs_source(args)
        bindings = session_bindings(args)
        return run_server(stop, robot_path=args.robot, scripts_dir=args.scripts_dir,
                          module_paths=args.module_path, camera_src_root=args.camera_src_dir,
                          vars=bindings, allow_execution=args.allow_execution,
                          allow_hardware=args.allow_hardware, read_vars=args.read_var,
                          camera_vars=args.camera_var, timeout=args.timeout,
                          debug_tool_errors=args.debug_tool_errors,
                          skills_dir=args.skills_dir, structure_base=getattr(args, "structure_base", None),
                          transport=args.transport, host=args.host, port=args.port)
    bindings = session_bindings(args)
    if getattr(args, "source", "filesystem") == "dnfs":
        _apply_dnfs_source(args)
    if args.command == "agent":
        try:
            from .agent import run_cli_agent
        except ModuleNotFoundError as exc:
            raise RuntimeError(f"Agent dependencies unavailable ({exc}); install pymybot[agent] "
                               "(source checkout: pip install -e '.[agent]'), "
                               "or use --no-agent --input MT") from exc
        args.bindings = bindings
        return asyncio.run(run_cli_agent(args, stop))
    action, base_dir, matrices = None, None, None
    if getattr(args, "input", None):
        path = Path(args.input).absolute()
        action, base_dir = read_file(path), path.parent
        if args.command in {"check", "compile"}:
            from .compiler.ast import parse_source
            parsed = parse_source(action).to_matrices()
        else:
            parsed = parse_matrices(action)
        matrices = expand_includes(parsed, base_dir, bindings)
        if args.command == "compile":
            from .compiler.backend import emit
            from .sql import load_structure
            suffix = {"cir": ".cir.json", "obj": ".o"}.get(args.emit, "." + args.emit)
            output = Path(args.output).expanduser() if args.output else path.with_suffix(suffix)
            if output.resolve() in {path.resolve(), Path(args.robot).resolve()}:
                raise UsageError("Compiler output would overwrite an input")
            tables = load_structure(read_file(args.robot),
                                    base_dir=getattr(args, "structure_base", Path(args.robot).parent))
            if output.resolve() in tables.import_paths:
                raise UsageError("Compiler output would overwrite an imported MT script")
            return emit(matrices, tables, bindings, output=output,
                        kind=args.emit, target=args.target, opt=args.opt, verify_z3=args.verify_z3, stats=args.stats)
        if args.command == "check" and not args.robot:
            from .compiler.sema import check_matrices
            check_matrices(matrices, bindings=bindings)
            return {"valid": True, "activated": False, "tables": [], "action_blocks": [m.name for m in matrices]}
    if hasattr(args, "sql"):
        checked_text(args.sql)
    if args.command == "sample":
        safe_ident(args.name)
        if (args.count - 1) * args.interval_ms / 1000 >= args.timeout:
            raise UsageError("Sample intervals exhaust --timeout; reduce count/interval or increase timeout")
    world_spec = None
    world_path = getattr(args, "world", None)
    if world_path:
        from .world_spec import WorldSpecError, load_world_spec
        try:
            world_spec = load_world_spec(world_path, model_root=Path(world_path).parent,
                                         instance_structures=getattr(args, "cached_world", None))
        except WorldSpecError as exc:
            raise UsageError(str(exc)) from None
    robot = Robot(read_file(args.robot), module_paths=args.module_path,
                  camera_src_root=args.camera_src_dir, stop_event=stop,
                  allow_hardware=getattr(args, "allow_hardware", False), vars=bindings,
                  world_spec=world_spec, base_dir=getattr(args, "structure_base", Path(args.robot).parent),
                  _instance_modules=getattr(args, "instance_modules", None))
    robot._validate(robot.tables)
    if args.command == "check":
        if matrices is not None:
            from .compiler.sema import check_matrices
            check_matrices(matrices, robot.tables, bindings)
        return {"valid": True, "activated": False, "tables": list(robot.tables),
                "action_blocks": [matrix.name for matrix in matrices] if matrices is not None else None}
    if args.command == "hardware":
        hardware = [{"name": name, "type": table.name,
                     "metadata": {col: table.inherited(row, i) for i, col in enumerate(table.header) if col != "name"}}
                    for name, (table, row) in robot._rows(robot.tables).items()
                    if table.name not in {"Alias", "Vars"}]
        return {"hardware": hardware, "activated": False}
    if args.command == "query":
        return {"output": robot.query_sql(args.sql), "activated": False}
    if args.command == "sample" and args.name not in robot._rows(robot.tables):
        raise ScriptError(f"Hardware variable '{args.name}' is not defined")
    try:
        robot.active()
        if args.command == "run":
            return {"outputs": robot.run(action, base_dir=str(base_dir), vars=bindings, timeout=args.timeout,
                                         backend=getattr(args, "backend", "llvm"),
                                         parallel_depth=args.parallel_depth or "shared",
                                         parallel_yield=args.parallel_yield or "row",
                                         parallel_wait=args.parallel_wait or "blocking")}
        if args.command == "sample":
            return sample(robot, args, stop)
        return {"output": robot.apply_sql(args.sql)}
    finally:
        # A signal is an operator stop: try the drivers' safe() hooks before
        # releasing. Ordinary failures keep the historical destroy-only cleanup.
        if stop.is_set():
            try:
                robot.abort("cli-signal")
            except Exception as exc:
                print(f"Abort failed: {exc}", file=sys.stderr)
                robot.deactivate()
        else:
            # Also required when active() fails after opening only some devices.
            robot.deactivate()


def hide_console_window():
    """A double-clicked frozen exe should show the GUI, not a console behind it."""
    if os.name != "nt" or not frozen():
        return
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except (AttributeError, OSError):
        pass


def disable_windows_faulthandler():
    """LuaJIT on Windows x64 raises every Lua error() as SEH exception 0xE24C4A02.

    CPython's faulthandler only whitelists MSVC/COM codes, so it treats each one as a
    crash and walks all thread stacks inside the exception handler. With daemon
    threads running that races and can segfault, breaking the one-JSON contract.
    """
    if sys.platform == "win32" and faulthandler.is_enabled():
        faulthandler.disable()
        print("pymybot: faulthandler disabled on Windows (LuaJIT SEH errors are not crashes)",
              file=sys.stderr)


def utf8_streams():
    """stdout/stderr are UTF-8 regardless of the console/pipe locale.

    Windows pipes default to the ANSI code page (e.g. GBK): Chinese results reached
    consumers as GBK bytes, and characters outside that code page made print() raise
    before any JSON was written. RFC 8259 requires UTF-8 for the JSON channel; stderr
    follows so callers decode both streams one way (as Python's UTF-8 mode, the
    default from 3.15 per PEP 686, would). stderr keeps backslashreplace.
    """
    # Windowed builds have no console streams; print() must not raise there.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="backslashreplace")
    for stream, errors in ((sys.stdout, "strict"), (sys.stderr, "backslashreplace")):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "").replace("_", "")
        reconfigure = getattr(stream, "reconfigure", None)
        if encoding != "utf8" and reconfigure is not None:
            reconfigure(encoding="utf-8", errors=errors)


def main(argv=None):
    utf8_streams()
    disable_windows_faulthandler()
    stop = NativeStopEvent()
    handlers = {}
    args = None
    # Detect the protocol command before parsing: even usage errors must not
    # write CLI JSON onto the MCP channel.
    requested = list(sys.argv[1:] if argv is None else argv)
    protocol = bool(requested) and requested[0] == "mcp"
    try:
        args = parse_args(argv)
        # MCP reserves stdout for JSON-RPC: no final CLI JSON on that channel.
        protocol = args.command == "mcp"
        if (args.command in {"run", "sample", "apply-sql", "agent", "serve", "mcp"}
                and threading.current_thread() is threading.main_thread()):
            for sig in (signal.SIGINT, signal.SIGTERM):
                handlers[sig] = signal.signal(sig, lambda *_: stop.set())
        # Python prints and Lua diagnostics must not contaminate the JSON channel.
        with redirect_stdout(sys.stderr):
            result = execute(args, stop)
        if protocol:
            return 0
        output = dumps({"ok": True, "command": args.command, **result})
        code = 1 if args.command == "edge" and result.get("ok") is False else 0
    except (KeyboardInterrupt, AgentInterrupted) as exc:
        stop.set()
        if protocol:
            return 130
        extra = {key: getattr(exc, key) for key in ("tool_events", "cleanup_errors") if hasattr(exc, key)}
        output = dumps({"ok": False, "error": {"type": "KeyboardInterrupt", "message": "Interrupted"}, **extra})
        code = 130
    except Exception as exc:
        print(f"pymybot: {exc}", file=sys.stderr)
        code = 2 if isinstance(exc, UsageError) else 1
        if protocol:
            return code
        extra = {key: getattr(exc, key) for key in ("tool_events", "cleanup_errors") if hasattr(exc, key)}
        if getattr(args, "command", None) == "edge" and args.operation == "start":
            extra["state"] = "unknown"
        output = dumps({"ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}, **extra})
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    print(output)
    return code
