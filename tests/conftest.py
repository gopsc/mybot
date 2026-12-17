from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    # pytest enables faulthandler for the whole session. On Windows every Lua error()
    # surfaces as SEH exception 0xE24C4A02; faulthandler treats it as fatal and walks
    # all thread stacks mid-unwind, which segfaults daemon tests intermittently. See
    # pymybot.cli.disable_windows_faulthandler. Other platforms keep faulthandler.
    if sys.platform == "win32":
        import faulthandler
        faulthandler.disable()


@pytest.fixture(autouse=True)
def no_session_logs(monkeypatch, tmp_path):
    """Keep persistent agent state out of the operator's home."""
    monkeypatch.setenv("MYBOT_SESSION_LOG", "0")
    monkeypatch.setenv("MYBOT_HOME", str(tmp_path / "mybot-home"))


FIXTURE_PROMPTS = ROOT / "tests" / "fixtures" / "prompts"
FIXTURE_ASSETS = ROOT / "tests" / "fixtures" / "assets"


@pytest.fixture(autouse=True)
def fixture_module_roots(monkeypatch):
    """Point default module resolution at the versioned fixture snapshot.

    The top-level ``modules/`` moved to dnfs. Code paths that omit an explicit
    module path (CLI defaults, RobotExecutor, direct Robot construction) used to
    pick up that checkout directory; they now resolve to the in-repo snapshot so
    the suite stays offline and deterministic. Explicit paths still win.
    """
    if (ROOT / "modules").is_dir():
        return
    monkeypatch.setenv("BOT4CJ_MODULE_PATH", str(FIXTURE_ASSETS / "modules"))


@pytest.fixture(autouse=True)
def prompt_bundle_fallback(monkeypatch):
    """Use the test prompt bundle once the repo ``prompts/`` was migrated to dnfs.

    Agent/serve/gui tests still need a valid layered bundle as infrastructure; the
    environment variable also reaches serve/gui child processes. Prompt-mechanism
    tests against the deleted local bundle are retired in favour of test_prompt_dnfs.
    """
    if (ROOT / "prompts" / "000_safety_prefix.md").is_file():
        return
    if FIXTURE_PROMPTS.is_dir():
        monkeypatch.setenv("PYMB_PROMPTS_BUNDLE", str(FIXTURE_PROMPTS))


KNOWN_MISSING_ASSETS = ROOT / "tests" / "known_missing_assets.txt"


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Skip tests that need the migrated top-level assets (modules/robots/scripts).

    Those directories were moved to dnfs; the remaining function-level nodeids
    that still depend on them are recorded in tests/known_missing_assets.txt.
    Most asset-dependent tests now run offline against the versioned snapshot in
    tests/fixtures/assets. The legacy GUI suite uses the repo's example
    robots/scripts and would otherwise block on a "choose a structure" modal.
    Self-contained GUI cases can run without those assets.
    """
    if ((ROOT / "modules").is_dir() and (ROOT / "robots").is_dir()
            and (ROOT / "scripts").is_dir()):
        return
    gui_marker = pytest.mark.skip(reason="GUI tests need the migrated example robots/scripts")
    known = set()
    if KNOWN_MISSING_ASSETS.is_file():
        known = {line.strip() for line in
                 KNOWN_MISSING_ASSETS.read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")}
    marker = pytest.mark.skip(reason="requires migrated top-level assets (modules/robots/scripts); "
                                     "see tests/known_missing_assets.txt")
    # Self-contained GUI cases: they build a window with a stubbed ServeClient and
    # never read the example robots/scripts, so a missing assets tree is irrelevant.
    self_contained = {
        "test_editor_run_targets_live_scene_and_stop_cancels_request",
        "test_bindings_menu_tracks_configure",
        "test_sidebars_start_collapsed_and_expand_independently",
        "test_gui_has_no_dnfs_sync_controls",
        "test_dnfs_load_uses_cache_and_clears_loading_overlay",
        "test_dnfs_loading_and_restart_suppress_world_weather",
        "test_compact_sim_state_reuses_cached_scene_until_revision_changes",
        "test_startup_refreshes_hardware_without_dnfs_sync",
        "test_binding_selection_routes_only_current_instance",
        "test_instance_binding_buffers_second_half_press_after_current_action",
        "test_camera_follow_binding_dispatches_while_action_or_agent_busy",
        "test_move_binding_dispatches_gui_move_and_stops_original_instance",
        "test_keep_binding_refires_only_after_its_run_completes",
    }
    for item in items:
        if item.nodeid.startswith("tests/test_gui.py"):
            if item.name not in self_contained:
                item.add_marker(gui_marker)
        elif item.nodeid.split("[", 1)[0] in known:
            item.add_marker(marker)


def usable_symlink(link, target):
    """Create a symlink and report whether the result is actually usable.

    Windows has two failure modes: ``OSError`` when the account lacks
    SeCreateSymbolicLinkPrivilege (Developer Mode off), and a silent no-op that
    leaves an entry which neither ``is_symlink()`` nor ``exists()`` can resolve.
    Both mean the platform cannot express the fixture, so callers skip instead
    of asserting on a link that was never created.
    """
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        return False
    return link.is_symlink() and link.exists()

PRELUDE = '''
dofile(__mpath.resolve("lib/drv_common.lua"))
local function sample(count, tag, data)
    if data.fail_call == "yes" then return err("synthetic sample failure") end
    if data.reply == "scalar" then return 42 end
    if data.reply == "empty" then return {} end
    if data.reply == "status" then return {result="UNKNOWN"} end
    return {result="OK", COUNT=count, VALUE=count / 4, TAG=tag, WORD="synthetic",
            CRC_OK=data.reply == "crc" and 0 or 1}
end
local function built(ctx, data)
    ctx.state.fd = ctx.fd
    ctx.state.direct = data.proto == "virt"
    if data.fail_build == "yes" then return err("synthetic build failure") end
    return {result="OK"}
end
local function cleanup(ctx, data)
    if ctx.state.direct then
        local close = ({i2c=i2c_close, spi=spi_close, uart=uart_close})[ctx.name]
        close(ctx.state.fd)
    end
    if data.fail_destroy == "yes" then error("synthetic destroy failure") end
    return {result="OK"}
end
'''

I2C_DRIVER = '''
SyntheticI2C_VIRT = {BUS="i2c"}
function SyntheticI2C_VIRT.new(options)
    options = options or {}
    local base = options.count or 40961
    local dev = {registers={}, pointer=0, nack=false, read_nack=false}
    function dev:virt_tick(n)
        local count = base + n
        self.registers[0] = math.floor(count / 256) % 256
        self.registers[1] = count % 256
    end
    function dev.write(bytes)
        if dev.nack then return false end
        dev.pointer = bytes[1]
        for i=2,#bytes do dev.registers[dev.pointer + i - 2] = bytes[i] end
        return true
    end
    function dev.read(n)
        if dev.nack or dev.read_nack then return nil end
        local bytes = {}
        for i=1,n do bytes[i] = dev.registers[dev.pointer + i - 1] or 0 end
        dev.pointer = dev.pointer + n
        return bytes
    end
    dev:virt_tick(0)
    return dev
end
require_driver("i2c", {
    name="i2c",
    build=function(ctx, data)
        if not i2c_write_reg(ctx.fd, 4, tonumber(data.tag) or 7) then
            return err("synthetic I2C write NACK")
        end
        return built(ctx, data)
    end,
    call=function(ctx, data)
        local count = i2c_read_multi(ctx.fd, 0, 2)
        local tag = i2c_read_reg(ctx.fd, 4)
        if count < 0 or tag < 0 then return err("synthetic I2C read NACK") end
        return sample(count, tag, data)
    end,
    destroy=cleanup,
})
'''

SPI_DRIVER = '''
SyntheticSPI_VIRT = {BUS="spi"}
function SyntheticSPI_VIRT.new()
    local dev = {count=40961, tag=0, fail=false}
    function dev:virt_tick(n) self.count = 40961 + n end
    function dev.xfer(tx)
        if dev.fail then return nil end
        if tx[1] == 1 and #tx == 2 then
            dev.tag = tx[2]
            return {0, dev.tag}
        end
        if tx[1] == 2 and #tx == 4 then
            return {0, math.floor(dev.count / 256) % 256, dev.count % 256, dev.tag}
        end
        return false
    end
    return dev
end
require_driver("spi", {
    name="spi",
    build=function(ctx, data)
        if data.proto == "virt" then
            __BOT4CJ_VIRTBUS.attach_spi("synthetic", data.path, SyntheticSPI_VIRT.new())
        end
        if spi_write_multi(ctx.fd, {1, tonumber(data.tag) or 7}) ~= 0 then
            return err("synthetic SPI write failed")
        end
        return built(ctx, data)
    end,
    call=function(ctx, data)
        local bytes = spi_xfer_full(ctx.fd, {2, 0, 0, 0})
        if not bytes then return err("synthetic SPI transfer failed") end
        return sample(bytes[2] * 256 + bytes[3], bytes[4], data)
    end,
    destroy=cleanup,
})
'''

UART_DRIVER = '''
SyntheticUART_VIRT = {}
function SyntheticUART_VIRT.new()
    local dev = {BUS="uart", count=40961, tag=0, fail=false, silent=false}
    function dev:virt_tick(n) self.count = 40961 + n end
    function dev.on_write(bytes)
        if dev.fail then return false end
        if bytes[1] == 1 and #bytes == 2 then
            dev.tag = bytes[2]
        elseif bytes[1] == 2 and #bytes == 1 then
            if dev.silent then return nil end
            return {math.floor(dev.count / 256) % 256, dev.count % 256, dev.tag}
        else
            return false
        end
    end
    return dev
end
require_driver("uart", {
    name="uart",
    build=function(ctx, data)
        if uart_write(ctx.fd, {1, tonumber(data.tag) or 7}) ~= 2 then
            return err("synthetic UART write failed")
        end
        return built(ctx, data)
    end,
    call=function(ctx, data)
        if uart_write(ctx.fd, {2}) ~= 1 then return err("synthetic UART write failed") end
        local first = uart_read(ctx.fd, 1, 0)
        local rest = uart_read(ctx.fd, 2, 0)
        if not first or not rest then return err("synthetic UART read failed") end
        if #first ~= 1 or #rest ~= 2 then return err("synthetic UART timeout") end
        return sample(first[1] * 256 + rest[1], rest[2], data)
    end,
    destroy=cleanup,
})
'''


def legacy_module_root(tmp_path):
    """Legacy ``modules/`` root: the checkout's copy, or the in-repo fixture snapshot.

    The top-level assets migrated to dnfs. Tests that need the old drivers and
    ``lib/*.lua`` helpers use the small snapshot under ``tests/fixtures/assets``,
    which is versioned here so the suite stays offline and deterministic.
    """
    root = ROOT / "modules"
    if root.is_dir():
        return root
    return FIXTURE_ASSETS / "modules"


@pytest.fixture
def synthetic_modules(tmp_path):
    for name, source in (("SyntheticI2C", I2C_DRIVER), ("SyntheticSPI", SPI_DRIVER),
                         ("SyntheticUART", UART_DRIVER)):
        (tmp_path / (name + ".lua")).write_text(PRELUDE + source, encoding="utf-8")
    return [tmp_path, legacy_module_root(tmp_path)]


@pytest.fixture
def single_consumer_modules(synthetic_modules):
    path = synthetic_modules[0] / "SyntheticI2C.lua"
    path.write_text('SINGLE_CONSUMER = "synthetic request stream"\n' + PRELUDE + I2C_DRIVER,
                    encoding="utf-8")
    return synthetic_modules
