"""Native Qt window over the long-lived ``pymybot serve`` process."""
from __future__ import annotations

import json
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QEventLoop, QPropertyAnimation, Qt, QTimer,
                            QUrl, Signal)
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QFont, QFontDatabase, QFontMetrics,
                           QKeySequence, QShortcut, QTextCharFormat, QTextCursor, QTextDocument)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog,
    QLabel,
    QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QScrollArea, QSpinBox, QSplitter, QStackedWidget, QTabWidget, QTextBrowser, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..bindings import BindingError, BindingRule, resolve_binding_script
from ..paths import source_root
from ..robot import module_roots
from ..roles import create_role as create_role_profile, list_roles, role_path
from ..session_log import session_root
from . import GuiUnavailable
from .branding import logo_icon, logo_pixmap
from ..config import ConfigError as UserConfigError, default_path as user_config_path
from .config import GuiConfig, default_workspace, merge_args
from .dialogs import (AboutDialog, CommandDialog, DoctorDialog, McpConfigDialog,
                      PromptPanel, ResourcePanel, SessionsDialog)
from .bindings import BindingController, BindingPanel
from .editor import ParallelOptions, ScriptEditorPanel
from .scene3d import RobotScene3D
from .music import BackgroundMusic
from ..sim import spider_joint_args
from .protocol import CANCELLED, CliCall, RpcError, ServeClient, cli_args, resolve_python
from .splash import SplashScreen
from .theme import PALETTE, apply_theme as _apply_theme
from .udp_preview import UdpPreview

TITLE = "mybot · 智能体"
MAX_DIALOG_ARGS = 4000
INTENT_LABELS = {"auto": "自动", "off": "关闭", "chat": "闲聊", "inspect": "查看",
                 "control": "控制", "author": "编写", "diagnose": "诊断"}
INTENT_CHOICES = (("auto", "自动（推荐）"), ("off", "关闭"), ("chat", "闲聊（只读）"),
                  ("inspect", "查看（只读）"), ("control", "控制（硬件动作）"),
                  ("author", "编写（文件）"), ("diagnose", "诊断（含 Shell）"))
SANDBOX_CHOICES = (("auto", "自动（bubblewrap 可用时）"), ("off", "关闭（仅工作区牢笼）"),
                   ("bwrap", "强制 bubblewrap"))


def _brief(value, limit=160):
    if value is None:
        return ""
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=False)
    except (TypeError, ValueError):
        text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _last_line(text, limit=240):
    """The last non-empty line of a child's stderr, trimmed to ``limit``.

    A command's stderr collects whatever the environment printed around it --
    hooks and their prompts included -- so the tail is the only part that ever
    describes the failure itself.
    """
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return ""
    tail = " ".join(lines[-1].split())
    return tail if len(tail) <= limit else tail[:limit - 1] + "…"


def _prompt_nodes(value):
    """Read the prompt node setting into a list of node paths.

    The setting accepts several nodes, one per line or separated by commas, and
    they compose in the order written: a shared set of layers first, a
    deployment's own added after it. A single node behaves exactly as before.
    """
    if not value:
        return []
    items = value if isinstance(value, (list, tuple)) else re.split(r"[\n,]", str(value))
    return [item.strip() for item in items if str(item).strip()]


def _absolute(path, root):
    text = str(path or "").strip()
    if not text:
        return ""
    candidate = Path(text).expanduser()
    return str(candidate if candidate.is_absolute() else Path(root or ".").absolute() / candidate)


def _dnfs_config(cfg, workspace=None):
    """The dnfs.toml path to display/use, or '' to let the backend discover it.

    An explicitly configured path (from CLI/config file) still wins and is
    made absolute. When unset, return '' so child processes fall back to
    ``discover_config_path()``; GUI code that reads the manifest itself calls
    :func:`_dnfs_config_for_read` instead.
    """
    return _absolute(getattr(cfg, "dnfs_config", ""), workspace or default_workspace())


def _dnfs_config_for_read(cfg, workspace=None):
    """Resolve a concrete dnfs.toml path for the GUI's own manifest reads."""
    explicit = _dnfs_config(cfg, workspace)
    if explicit:
        from ..source import resolve_config_path
        return str(resolve_config_path(explicit))
    from ..source import discover_config_path
    return str(discover_config_path())


def _parse_bindings(text):
    bindings = {}
    for line in str(text).splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and name.strip().isidentifier():
            bindings[name.strip()] = value
    return bindings


def _label(text="", *, secondary=False):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if secondary:
        label.setObjectName("secondaryText")
    return label


def _button(text, callback, *, role=None):
    button = QPushButton(text)
    if role:
        button.setProperty("role", role)
    button.clicked.connect(callback)
    return button


def _spin(value, maximum, fractional=False):
    box = QDoubleSpinBox() if fractional else QSpinBox()
    box.setRange(0.01 if fractional else 1, maximum)
    box.setValue(value)
    return box


class ChatTranscript(QTextBrowser):
    """Read-only transcript that never loads resources referenced by Markdown."""

    def loadResource(self, _resource_type, _url):
        return None


class App(QMainWindow):
    closed = Signal()

    def __init__(self, config: GuiConfig, config_path: Path, *, world=None, defer_start=False):
        super().__init__()
        self.cfg = config
        self.config_path = Path(config_path)
        workspace = config.workspace or default_workspace()
        self._launch_world = (_absolute(config.robot, workspace), _absolute(world, workspace)) if world else None
        self.queue = queue.Queue()
        self.serve: ServeClient | None = None
        self.starting = False
        self._restart_pending = False
        self._retiring = False
        self.generation = 0
        self._preview_id = 0
        self._gui_load = False
        self._loading_robot = None
        self._robot_active = False
        self._robot_loaded = False
        self._loaded_hardware = []
        self._startup_ready = False
        self._deferred_start = bool(defer_start)
        self._game_started = not defer_start
        self._starting_game = False
        self._editor_run = None
        self._deferred_reload = False
        self.greeted = False
        self.serve_state = "未启动"
        self.agent_available = False
        self.mcp_available = False
        self.busy = False
        self.turn_id = None
        self.turn_text = 0
        self.at_line_start = True
        self._assistant_start = None
        self._assistant_markdown = ""
        self.pending_task = ""
        self.last_task = ""
        self.last_failed = False
        self._resource_roots = None
        self._confirmed_grants = set()
        self._in_permission = False
        self._stopping = False
        self._lifecycle_lock = threading.Lock()
        self._clients = {}
        self._lifecycle_workers = []
        self._hardware_calls = set()
        self._hardware_generation = 0
        self._dialogs = set()
        self._sim_scene = None
        self._music_started = False
        self.font_mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)

        self.setWindowIcon(logo_icon())
        _apply_theme(self)
        self._build()
        self.music = BackgroundMusic(self)
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(lambda: self.status_notice.setText(""))
        self._pump_timer = QTimer(self)
        self._pump_timer.timeout.connect(self._pump)
        self._pump_timer.start(16)
        self._start_timer = QTimer(self)
        self._start_timer.setSingleShot(True)
        self._start_timer.timeout.connect(self._start_server)
        self._hardware_timer = QTimer(self)
        self._hardware_timer.setSingleShot(True)
        self._hardware_timer.timeout.connect(self._refresh_hardware)
        self._load_role_list()
        self._load_robot_list()
        self._refresh_hardware()
        self.sync_editor()
        self._start_timer.start(120)
        self.task_box.setPlainText(self.cfg.task.strip())
        self._refresh_status()
        self._sync_weather_enabled()

    def _build(self):
        self.setWindowTitle(TITLE)
        self.resize(1180, 780)
        self.setMinimumSize(900, 600)
        self._build_menu()
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(12)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        layout.addLayout(toolbar)
        brand = QLabel()
        brand.setPixmap(logo_pixmap(24))
        brand.setFixedSize(24, 24)
        brand.setToolTip("MYBOT robot control station")
        toolbar.addWidget(brand)
        toolbar.addWidget(_button("打开工作区", self.pick_workspace))
        self.workspace_label = _label()
        self.workspace_label.setWordWrap(False)
        self.workspace_label.setMaximumWidth(180)
        toolbar.addWidget(self.workspace_label)
        toolbar.addWidget(_label("角色"))
        self.role_box = QComboBox()
        self.role_box.setMinimumWidth(130)
        self.role_box.activated.connect(self.on_role_changed)
        toolbar.addWidget(self.role_box)
        self.create_role_button = _button("新建", self.new_role)
        toolbar.addWidget(self.create_role_button)
        toolbar.addWidget(_label("结构"))
        self.robot_box = QComboBox()
        self.robot_box.setMinimumWidth(160)
        self.robot_box.activated.connect(self.on_robot_changed)
        toolbar.addWidget(self.robot_box, 1)
        toolbar.addWidget(_button("刷新", self.refresh_context))
        self.manage_button = QToolButton()
        self.manage_button.setText("管理")
        self.manage_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.manage_button.setMenu(self._manage_menu())
        toolbar.addWidget(self.manage_button)
        toolbar.addWidget(_button("命令", self.open_console))
        self.new_button = _button("新对话", self.new_conversation)
        self.stop_button = _button("停止对话", self.stop_turn, role="danger")
        self.abort_button = _button("急停", self.abort_all, role="danger")
        self.abort_button.setToolTip("停止当前动作并调用驱动的 safe()；不是硬件急停")
        toolbar.addWidget(self.new_button)
        toolbar.addWidget(self.stop_button)
        toolbar.addWidget(self.abort_button)
        toolbar.addWidget(_button("设置", self.open_settings))

        body = QSplitter(Qt.Orientation.Horizontal)
        body.setHandleWidth(6)
        body.setChildrenCollapsible(False)
        layout.addWidget(body, 1)
        side_scroll = QScrollArea()
        side_scroll.setWidgetResizable(True)
        side_scroll.setMinimumWidth(280)
        side = QWidget()
        side_scroll.setWidget(side)
        self._build_side(side)
        settings_column, _ = self._collapsible_column("设置", side_scroll, body, expanded_width=360)
        body.addWidget(settings_column)
        self.center_tabs = QTabWidget()
        self.center_tabs.setObjectName("centerTabs")
        self.center_tabs.setMinimumWidth(260)
        self.scene3d = RobotScene3D()
        self._active_moves = {}
        self.bindings = BindingController(self, self.scene3d, self._fire_binding,
                                          cancel=self._cancel_binding_run,
                                          follow=self._follow_binding,
                                          move=self._move_binding, log=self._log)
        self.bindings_panel = None
        self._event_instance = None
        self._legacy_bindings = (None, None)
        self._instance_bindings = []
        self.bindings.changed.connect(self._refresh_bindings_panel)
        self.scene_tab = QWidget()
        scene_layout = QVBoxLayout(self.scene_tab)
        scene_layout.setContentsMargins(0, 0, 0, 0)
        instance_row = QHBoxLayout()
        instance_row.addWidget(QLabel("事件目标实例"))
        self.binding_instances = QComboBox()
        self.binding_instances.setEnabled(False)
        self.binding_instances.setToolTip("按键、鼠标和视角事件只发送给选中的实例")
        self.binding_instances.currentIndexChanged.connect(self._select_binding_instance)
        instance_row.addWidget(self.binding_instances, 1)
        scene_layout.addLayout(instance_row)
        scene_layout.addWidget(self.scene3d, 1)
        self.udp_preview = UdpPreview()
        self.center_tabs.addTab(self.scene_tab, "3D 场景")
        self.center_tabs.addTab(self.udp_preview, "图传")
        self.udp_preview.state_changed.connect(self._udp_preview_state_changed)
        self.sim_pages = QStackedWidget()
        self.sim_pages.addWidget(self.center_tabs)
        self.dnfs_loading_page = QWidget()
        self.dnfs_loading_page.setObjectName("dnfsLoadingPage")
        self.dnfs_loading_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.dnfs_loading_page.setStyleSheet(
            "QWidget#dnfsLoadingPage { background-color: black; }"
            "QLabel#dnfsLoadingMessage { background-color: transparent; color: white; }")
        loading_layout = QVBoxLayout(self.dnfs_loading_page)
        loading_layout.setContentsMargins(24, 24, 24, 24)
        self.dnfs_loading_message = _label()
        self.dnfs_loading_message.setObjectName("dnfsLoadingMessage")
        self.dnfs_loading_message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        loading_layout.addWidget(self.dnfs_loading_message)
        self.sim_pages.addWidget(self.dnfs_loading_page)
        body.addWidget(self.sim_pages)
        right = QWidget()
        self._build_chat(right)
        chat_column, self._chat_toggle = self._collapsible_column("对话", right, body, expanded_width=520)
        body.addWidget(chat_column)
        body.setStretchFactor(0, 0)
        body.setStretchFactor(1, 1)
        body.setStretchFactor(2, 0)
        body.setSizes([body.widget(0).maximumWidth(), 1500, body.widget(2).maximumWidth()])

        self.status_state = _label()
        self.status_agent = _label()
        self.status_busy = _label()
        self.status_notice = _label()
        self.status_prompt = _label()
        self.status_prompt.setToolTip("本轮实际使用的提示词版本（SHA-256 前 16 位）")
        self.statusBar().addPermanentWidget(self.status_prompt)
        self.busy_progress = QProgressBar()
        self.busy_progress.setRange(0, 0)
        self.busy_progress.setFixedWidth(90)
        self.busy_progress.setTextVisible(False)
        self.busy_progress.hide()
        for label in (self.status_state, self.status_agent, self.status_busy):
            label.setWordWrap(False)
            self.statusBar().addWidget(label)
        self.statusBar().addWidget(self.status_notice)
        self.statusBar().addPermanentWidget(self.busy_progress)

    def _udp_preview_state_changed(self, state):
        index = self.center_tabs.indexOf(self.udp_preview)
        suffix = {"live": " · 实时", "waiting": " · 等待", "stale": " · 断流",
                  "starting": " · 启动中", "stopping": " · 停止中", "error": " · 异常"}
        self.center_tabs.setTabText(index, "图传" + suffix.get(state, ""))

    def _collapsible_column(self, title, content, splitter, *, expanded_width):
        column = QWidget()
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        toggle = QToolButton(column)
        toggle.setText(f"展开{title}")
        toggle.setCheckable(True)
        toggle.setChecked(True)
        layout.addWidget(toggle, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(content, 1)
        content.hide()
        toggle.ensurePolished()
        collapsed_width = toggle.sizeHint().width()
        column.setMaximumWidth(collapsed_width)

        def set_collapsed(collapsed):
            nonlocal expanded_width
            sizes = splitter.sizes()
            index = splitter.indexOf(column)
            if collapsed:
                expanded_width = sizes[index]
            toggle.setText(f"{'展开' if collapsed else '折叠'}{title}")
            content.setVisible(not collapsed)
            if collapsed:
                width = collapsed_width
                column.setMaximumWidth(width)
            else:
                column.setMaximumWidth(16777215)
                desired = max(column.minimumSizeHint().width(), expanded_width)
                available = sizes[index] + max(0, sizes[1] - max(self.center_tabs.minimumWidth(), self.center_tabs.minimumSizeHint().width()))
                width = min(desired, available)
            # Give the released space to the simulator, not to the other panel.
            sizes[1] += sizes[index] - width
            sizes[index] = width
            splitter.setSizes(sizes)

        toggle.toggled.connect(set_collapsed)
        return column, toggle

    def _build_menu(self):
        def action(menu, text, slot, shortcut=None):
            item = QAction(text, self)
            if shortcut:
                item.setShortcut(QKeySequence(shortcut))
            item.triggered.connect(lambda _checked=False, fn=slot: fn())
            menu.addAction(item)
            return item

        bar = self.menuBar()
        files = bar.addMenu("文件")
        action(files, "打开工作区…", self.pick_workspace, "Ctrl+O")
        action(files, "选择结构…", self.pick_robot, "Ctrl+Shift+O")
        action(files, "刷新上下文", self.refresh_context, "F5")
        files.addSeparator()
        action(files, "设置…", self.open_settings, "Ctrl+,")
        files.addSeparator()
        action(files, "退出", self.close, "Ctrl+Q")

        tools = bar.addMenu("工具")
        action(tools, "命令面板…", self.open_console, "Ctrl+Shift+P")
        action(tools, "脚本编辑器", self.show_editor, "Ctrl+E")
        action(tools, "事件绑定…", self.open_bindings)
        action(tools, "MCP 配置…", self.open_mcp)
        action(tools, "会话管理…", self.open_sessions)
        action(tools, "环境诊断…", self.open_doctor)
        action(tools, "资源预览", self.show_resources)
        tools.addSeparator()
        action(tools, "打开会话目录", self.open_sessions_folder)
        action(tools, "清空对话", self.clear_chat)
        action(tools, "复制对话", self.copy_chat)

        help_menu = bar.addMenu("帮助")
        action(help_menu, "使用文档", self.open_docs, "F1")
        action(help_menu, "关于", self.open_about)

    def _manage_menu(self):
        menu = QMenu(self)
        for text, slot in (("命令面板…", self.open_console), ("脚本编辑器", self.show_editor),
                           ("MCP 配置…", self.open_mcp),
                           ("会话管理…", self.open_sessions), ("环境诊断…", self.open_doctor),
                           ("资源预览", self.show_resources), ("清空对话", self.clear_chat)):
            action = QAction(text, menu)
            action.triggered.connect(lambda _checked=False, fn=slot: fn())
            menu.addAction(action)
        return menu

    def _set_workspace_label(self, text):
        self.workspace_label.setToolTip(text)
        self.workspace_label.setText(QFontMetrics(self.workspace_label.font()).elidedText(
            text, Qt.TextElideMode.ElideMiddle, self.workspace_label.maximumWidth()))

    def _build_side(self, side):
        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(12)
        robot = QGroupBox("机器人上下文")
        form = QFormLayout(robot)
        self.context_entries = {}
        fields = (
            ("scripts_dir", "脚本根目录", "dir"), ("skills_dir", "技能目录", "dir"),
            ("module_paths", "模块路径", None), ("camera_src_dir", "图片源目录", "dir"),
            ("mcp_config", "MCP 配置（mcpServers JSON）", "edit"),
            ("source", "内容源 (filesystem/dnfs)", None),
            # dnfs.toml is auto-discovered (beside the executable/script, then
            # the runtime root), so there is no field for it here. Prompts are not set
            # here either: the robot's own ``prompts`` entry in
            # dnfs.toml already names them, and a second field could only
            # disagree with it.
        )
        for name, label, mode in fields:
            row = QHBoxLayout()
            value = getattr(self.cfg, name)
            entry = QLineEdit(os.pathsep.join(value) if name == "module_paths" else value)
            entry.setToolTip(entry.text())
            entry.textChanged.connect(lambda text, e=entry: e.setToolTip(text))
            entry.editingFinished.connect(self._sync_config)
            self.context_entries[name] = entry
            row.addWidget(entry)
            if mode == "dir":
                row.addWidget(_button("…", lambda checked=False, e=entry: self._browse_into(e)))
            elif mode == "edit":
                row.addWidget(_button("编辑", self.open_mcp))
            form.addRow(label, row)
        layout.addWidget(robot)

        hardware = QGroupBox("硬件")
        hw_layout = QVBoxLayout(hardware)
        hw_bar = QHBoxLayout()
        hw_bar.addStretch(1)
        hw_layout.addLayout(hw_bar)
        self.hardware_tree = QTreeWidget()
        self.hardware_tree.setHeaderLabels(["变量", "驱动", "配置"])
        self.hardware_tree.setRootIsDecorated(False)
        self.hardware_tree.setAlternatingRowColors(True)
        self.hardware_tree.setMinimumHeight(140)
        self.hardware_tree.setColumnWidth(0, 90)
        self.hardware_tree.setColumnWidth(1, 80)
        hw_layout.addWidget(self.hardware_tree)
        self.hardware_note = _label("选择结构后自动读取", secondary=True)
        hw_layout.addWidget(self.hardware_note)
        layout.addWidget(hardware)

        guard = QGroupBox("权限与预算（每次启动重新确认）")
        form = QFormLayout(guard)
        self.hardware_toggle = QCheckBox("允许硬件（--allow-hardware）")
        self.hardware_toggle.setChecked(bool(self.cfg.allow_hardware))
        self.hardware_toggle.clicked.connect(self._hardware_access_changed)
        self.actions_toggle = QCheckBox("自动批准动作（不再逐次确认）")
        self.actions_toggle.setChecked(bool(self.cfg.allow_actions))
        for toggle in (self.hardware_toggle, self.actions_toggle):
            toggle.toggled.connect(self.on_permission_toggle)
            form.addRow(toggle)
        self.agent_parallel = ParallelOptions()
        form.addRow(self.agent_parallel)
        self.read_vars_entry = QLineEdit(",".join(self.cfg.read_vars))
        self.camera_vars_entry = QLineEdit(",".join(self.cfg.camera_vars))
        form.addRow("读取变量", self.read_vars_entry)
        form.addRow("相机变量", self.camera_vars_entry)
        self.timeout_box = _spin(self.cfg.timeout, 3600, fractional=True)
        self.requests_box = _spin(self.cfg.max_requests, 100)
        self.tools_box = _spin(self.cfg.max_tool_calls, 1000)
        self.history_box = _spin(self.cfg.history_turns, 20)
        form.addRow("超时（秒）", self.timeout_box)
        form.addRow("请求预算", self.requests_box)
        form.addRow("工具预算", self.tools_box)
        form.addRow("历史轮数", self.history_box)
        layout.addWidget(guard)

        advanced = QGroupBox("高级工具权限（默认关闭）")
        advanced_form = QFormLayout(advanced)
        self.file_tools_toggle = QCheckBox("文件工具（工作区只读）")
        self.file_tools_toggle.setChecked(bool(self.cfg.enable_file_tools))
        self.file_writes_toggle = QCheckBox("允许文件写入（逐次确认）")
        self.file_writes_toggle.setChecked(bool(self.cfg.allow_file_writes))
        self.shell_tools_toggle = QCheckBox("Shell 工具（沙箱可配置）")
        self.shell_tools_toggle.setChecked(bool(self.cfg.enable_shell))
        self.shell_grant_toggle = QCheckBox("自动批准 Shell")
        self.shell_grant_toggle.setChecked(bool(self.cfg.allow_shell))
        self.web_tools_toggle = QCheckBox("联网工具（抓取/搜索）")
        self.web_tools_toggle.setChecked(bool(self.cfg.enable_web))
        self.web_grant_toggle = QCheckBox("自动批准联网请求")
        self.web_grant_toggle.setChecked(bool(self.cfg.allow_web))
        self.mcp_tools_toggle = QCheckBox("自动批准 MCP 工具")
        self.mcp_tools_toggle.setChecked(bool(self.cfg.allow_mcp_tools))
        for toggle in (self.file_tools_toggle, self.file_writes_toggle,
                       self.shell_tools_toggle, self.shell_grant_toggle,
                       self.web_tools_toggle, self.web_grant_toggle, self.mcp_tools_toggle):
            toggle.toggled.connect(self.on_permission_toggle)
            advanced_form.addRow(toggle)
        advanced_form.addRow(_label(
            "Shell 使用设置中的沙箱后端；MCP 是宿主用户权限进程；联网请求默认逐次确认。", secondary=True))
        layout.addWidget(advanced)

        model = QGroupBox("模型（在设置中修改）")
        model_layout = QVBoxLayout(model)
        self.model_label = _label()
        model_layout.addWidget(self.model_label)
        layout.addWidget(model)
        layout.addStretch()
        self._refresh_model_label()

    def _build_chat(self, right):
        layout = QVBoxLayout(right)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.notebook = QTabWidget()
        self.chat = ChatTranscript()
        self.chat.setReadOnly(True)
        self.chat.setOpenLinks(False)
        self.chat.setOpenExternalLinks(False)
        self.chat.setObjectName("chatTranscript")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(self.font_mono)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setObjectName("eventLog")
        self.resources = ResourcePanel()
        workspace = self.cfg.workspace or default_workspace()
        self.editor = ScriptEditorPanel(
            python=resolve_python(workspace, self.cfg.python), cwd=workspace,
            robot=self._robot_path(), scripts_root=self._scripts_root(),
            robots_root=self._robots_root(), module_paths=self._module_paths(),
            camera_src_dir=_absolute(self.cfg.camera_src_dir, workspace),
            timeout=self.cfg.timeout, simulator_run=self._run_editor_in_simulator,
            confirm=lambda title, text: self._message(title, text, confirm=True))
        self.editor.dirty_changed.connect(self._editor_dirty)
        self.editor.script_opened.connect(self._editor_script_opened)
        self.notebook.addTab(self.chat, "对话")
        self.notebook.addTab(self.log, "日志")
        self.notebook.addTab(self.editor, "编辑器")
        self.notebook.addTab(self.resources, "资源")
        self.notebook.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.notebook, 1)
        composer = QHBoxLayout()
        composer.setSpacing(10)
        self.task_box = QPlainTextEdit()
        self.task_box.setPlaceholderText("与机器人对话…")
        self.task_box.setMinimumHeight(64)
        self.task_box.setMaximumHeight(100)
        composer.addWidget(self.task_box, 1)
        buttons = QVBoxLayout()
        buttons.setSpacing(8)
        self.send_button = _button("发送", self.send_task, role="primary")
        buttons.addWidget(self.send_button)
        self.composer_retry = _button("重试", self.retry_task)
        self.composer_retry.setEnabled(False)
        buttons.addWidget(self.composer_retry)
        buttons.addWidget(_label("Ctrl+Enter", secondary=True))
        composer.addLayout(buttons)
        layout.addLayout(composer)
        self.send_shortcuts = []
        for key in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(key), self.task_box)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self.send_task)
            self.send_shortcuts.append(shortcut)

    def _on_tab_changed(self, index):
        if self.notebook.widget(index) is self.resources:
            self.show_resources()
        elif self.notebook.widget(index) is self.editor:
            self.sync_editor()

    def _robots_root(self):
        workspace = Path(self.cfg.workspace or default_workspace()).absolute()
        candidate = workspace / "robots"
        if candidate.is_dir():
            return str(candidate)
        robot = self._robot_path()
        return str(Path(robot).parent) if robot and Path(robot).is_file() else ""

    def show_resources(self):
        modules = self._module_paths() or [str(path) for path in module_roots()]
        roots = (self._scripts_root(), self._skills_root(),
                 self._robots_root(), tuple(modules))
        if roots != self._resource_roots:
            self._resource_roots = roots
            self.resources.set_roots(*roots)
        self._chat_toggle.setChecked(False)
        self.notebook.setCurrentWidget(self.resources)
        self.resources.ensure_loaded()

    def sync_editor(self):
        workspace = self.cfg.workspace or default_workspace()
        self.editor.set_context(python=resolve_python(workspace, self.cfg.python), cwd=workspace,
                                robot=self._robot_path(), scripts_root=self._scripts_root(),
                                robots_root=self._robots_root(), module_paths=self._module_paths(),
                                camera_src_dir=_absolute(self.cfg.camera_src_dir, workspace))

    def _set_binding_instances(self, value=None):
        value = value or {}
        self._legacy_bindings = value.get("bindings"), value.get("scriptsDir")
        self._instance_bindings = value.get("instances") or []
        combo = self.binding_instances
        combo.blockSignals(True)
        combo.clear()
        for index, item in enumerate(self._instance_bindings):
            label = item["id"] or "机器人"
            if index == 0:
                label += "（主实例）"
            elif not item.get("runnable"):
                label += "（无结构）"
            combo.addItem(label)
        combo.setEnabled(combo.count() > 1)
        combo.blockSignals(False)
        self._select_binding_instance(combo.currentIndex())

    def _select_binding_instance(self, index):
        self._event_instance = None
        if index < 0 or index >= len(self._instance_bindings):
            self.bindings.configure(*self._legacy_bindings)
            return
        item = self._instance_bindings[index]
        if index == 0 and not item.get("model"):
            self.bindings.configure(*self._legacy_bindings)
            return
        self._event_instance = item["id"]
        self.bindings.configure_rules(tuple(BindingRule(**rule) for rule in item.get("rules", ())),
                                      path=item.get("model"), scripts_dir=self._legacy_bindings[1],
                                      skipped=item.get("skipped", ()))

    def open_bindings(self):
        if self._stopping or self.bindings_panel is not None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("事件绑定")
        dialog.resize(560, 300)
        layout = QVBoxLayout(dialog)
        self.bindings_panel = BindingPanel(dialog)
        layout.addWidget(self.bindings_panel)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        self._refresh_bindings_panel()
        try:
            self._exec_dialog(dialog)
        finally:
            self.bindings_panel = None

    def _refresh_bindings_panel(self):
        """Mirror the installed rules into the open dialog after every reload."""
        if self.bindings_panel is not None:
            label = self.binding_instances.currentText()
            self.bindings_panel.setTitle(f"事件绑定 · {label}" if label else "事件绑定")
            self.bindings_panel.set_rules(self.bindings.rules, self.bindings.skipped,
                                          self.bindings.path)

    def _cancel_binding_run(self, token):
        """Cancel an in-flight keep binding run by its request token."""
        client = self.serve
        if client is not None:
            client.cancel(token)

    def _follow_binding(self, rule, yaw, pitch):
        """Apply a camera-follow binding to the live simulator body.

        This bypasses ``gui.run`` so it does not take the action script slot:
        the body still turns toward the camera while walking, attacking or an
        editor/agent action is running.
        """
        client = self.serve
        if (self._stopping or client is None or not self._gui_load
                or self._loading_robot is not None or not self._robot_active
                or self._dnfs_blocked() or self.hardware_toggle.isChecked()):
            return False
        params = {"generation": self._preview_id, "yaw": float(yaw), "pitch": float(pitch)}
        if self._event_instance is not None:
            params["instance"] = self._event_instance
        try:
            request_id, future = client.start_request("gui.camera", params)
        except RpcError as exc:
            self._log(f"[binding] 视角跟随：{exc}\n")
            return False

        def done(reply):
            try:
                reply.result()
            except Exception as exc:
                message = f"[binding] 视角跟随：{exc}\n"
                self.post(lambda text=message: self._log(text))

        future.add_done_callback(done)
        return request_id

    @staticmethod
    def _binding_source(rule):
        """Stable per-binding key used to combine/release system movement."""
        if rule.event == "key":
            return f"key:{rule.key}"
        if rule.event == "mouse":
            return f"mouse:{rule.button}"
        if rule.event == "combo":
            return "combo:" + "+".join(getattr(rule, "keys", ()) or ())
        return f"{rule.event}:{rule.script or 'move'}"

    def _move_binding(self, rule, active):
        """Start or release a system-provided movement hold for a binding.

        The simulator world owns the velocity, so this bypasses ``gui.run``
        and does not occupy the action slot; animation scripts keep running
        independently. Stops use the target/generation captured at start so a
        rule reload or instance switch cannot leave motion behind.
        """
        source = self._binding_source(rule)
        client = self.serve
        if not active:
            params = self._active_moves.pop(source, None)
            if params is None or client is None:
                return True
            stop = {key: params[key] for key in ("generation", "source", "instance") if key in params}
            stop["active"] = False
            try:
                _, future = client.start_request("gui.move", stop)
            except RpcError:
                return False

            def finished(reply):
                try:
                    reply.result()
                except Exception:
                    pass

            future.add_done_callback(finished)
            return True
        if (self._stopping or client is None or not self._gui_load
                or self.busy or self._editor_run is not None or self.bindings_panel is not None
                or self._loading_robot is not None or not self._robot_active
                or self._dnfs_blocked() or self.hardware_toggle.isChecked()):
            return False
        params = {"generation": self._preview_id, "source": source, "active": True}
        if self._event_instance is not None:
            params["instance"] = self._event_instance
        move = getattr(rule, "move", {}) or {}
        if "forward" in move:
            params["forward"] = float(move["forward"])
        if "right" in move:
            params["right"] = float(move["right"])
        if "yaw_rate" in move:
            params["yawRate"] = float(move["yaw_rate"])
        try:
            request_id, future = client.start_request("gui.move", params)
        except RpcError as exc:
            self._log(f"[binding] 系统移动：{exc}\n")
            return False
        self._active_moves[source] = params

        def done(reply):
            try:
                reply.result()
            except Exception as exc:
                if client is self.serve:
                    message = f"[binding] 系统移动：{exc}\n"
                    self.post(lambda text=message: self._log(text))

        future.add_done_callback(done)
        return request_id

    def _fire_binding(self, rule, vars):
        """Dispatch a keyboard/mouse/camera binding on the active simulator robot.

        Returns the request id — the token a ``keep`` rule needs to know when
        its run ended — or False when the trigger was dropped because the
        operator is busy, the structure is not active, or hardware access is
        enabled.
        """
        client = self.serve
        if (self._stopping or client is None or not self._gui_load
                or self.busy or self._editor_run is not None or self.bindings_panel is not None
                or self._loading_robot is not None or not self._robot_active
                or self._dnfs_blocked() or self.hardware_toggle.isChecked()):
            return False
        params = {"generation": self._preview_id, "timeout": self.cfg.timeout, "vars": vars}
        if self._event_instance is not None:
            params.update(input=rule.script, instance=self._event_instance)
        else:
            if not self.bindings.scripts_dir:
                return False
            try:
                script = resolve_binding_script(self.bindings.scripts_dir, rule.script)
            except BindingError as exc:
                self._log(f"[binding] {exc}\n")
                return False
            params["input"] = str(script)
        try:
            request_id, future = client.start_request("gui.run", params)
        except RpcError as exc:
            self._log(f"[binding] {rule.script}: {exc}\n")
            return False

        def done(value, error):
            # Advance a held rule before reporting: a keep rule's next run is
            # driven by this completion, not by the key repeating.
            cancelled = isinstance(error, RpcError) and error.code == CANCELLED
            self.bindings.completed(request_id, failed=error is not None and not cancelled,
                                    cancelled=cancelled)
            # ``rule.script`` is the normalized relative path text, not a Path.
            name = Path(rule.script).name
            if cancelled:
                if client is self.serve:
                    self.scene3d.show_activity(f"绑定动作已停止：{name}", duration_ms=1500)
            elif error is not None:
                self._log(f"[binding] {rule.script}: {error}\n")
                if client is self.serve:
                    self.scene3d.show_activity(f"绑定动作失败：{name}", duration_ms=2500)
            elif client is self.serve:
                self.scene3d.show_activity(f"绑定动作完成：{name}", duration_ms=2000)

        self._background(lambda: future.result(), done)
        return request_id

    def _editor_script_opened(self, path):
        if self._loading_robot is None and self._editor_run is None:
            self.scene3d.show_activity(f"脚本已加载：{Path(path).name}", duration_ms=3000)

    def _run_editor_in_simulator(self, script, structure, timeout, schedule, done):
        if self._dnfs_blocked():
            raise RpcError("dnfs 资源尚未就绪")
        client = self.serve
        if self._stopping or client is None or not self._gui_load:
            raise RpcError("模拟器后端未就绪，请等待启动或检查解释器版本")
        if self.busy or self._editor_run is not None:
            raise RpcError("机器人正在执行任务，请先停止或等待完成")
        if self._loading_robot is not None or not self._robot_active:
            raise RpcError("结构尚未激活，请在工具栏选择结构并等待加载（或按 F5 重载）")
        if self.hardware_toggle.isChecked():
            raise RpcError("请关闭主窗口的实体硬件权限，等结构重新加载后在模拟器运行")
        started = time.monotonic()
        params = {"input": script, "generation": self._preview_id, "timeout": timeout,
                  "parallelDepth": schedule["parallel_depth"], "parallelYield": schedule["parallel_yield"],
                  "parallelWait": schedule["parallel_wait"]}
        if structure is not None:
            params["structure"] = structure
        ident, future = client.start_request("gui.run", params)
        self._editor_run = future
        self.center_tabs.setCurrentWidget(self.scene_tab)
        name = Path(script).name
        self.scene3d.show_activity(f"正在加载并运行脚本：{name}")

        def complete(value, error):
            if self._editor_run is not future:
                return
            self._editor_run = None
            if isinstance(error, RpcError) and error.code == CANCELLED:
                result = {"error": "已停止模拟器动作；已执行的动作不会回滚"}
            elif error is not None:
                result = {"error": str(error)}
            else:
                result = {"code": 0, "json": {"ok": True, **value},
                          "duration_ms": int((time.monotonic() - started) * 1000)}
            if isinstance(error, RpcError) and error.code == CANCELLED:
                message = f"脚本已停止：{name}"
            elif error is not None:
                message = f"脚本运行失败：{name} · {_last_line(str(error), 160)}"
            else:
                message = f"脚本运行完成：{name}"
            if client is self.serve and self._robot_active:
                self.scene3d.show_activity(message, duration_ms=5000 if error else 3000)
            done(result)
            if self._deferred_reload:
                self._deferred_reload = False
                self._load_structure()

        self._background(future.result, complete)
        return lambda: client.cancel(ident)

    def show_editor(self):
        if self._stopping:
            return
        self._chat_toggle.setChecked(False)
        self.sync_editor()
        self.notebook.setCurrentWidget(self.editor)

    def _editor_dirty(self, dirty):
        index = self.notebook.indexOf(self.editor)
        if index >= 0:
            self.notebook.setTabText(index, "编辑器 •" if dirty else "编辑器")

    def post(self, callback):
        """Only the Qt timer consumes callbacks; cleanup never depends on it."""
        if not self._stopping:
            self.queue.put(callback)

    def _pump(self):
        for _ in range(200):
            if self._stopping:
                return
            try:
                callback = self.queue.get_nowait()
            except queue.Empty:
                return
            try:
                callback()
            except Exception as exc:
                print(f"pymybot gui: {type(exc).__name__}: {exc}", file=sys.stderr)

    def _background(self, fn, done=None, *, lifecycle=False):
        def run():
            try:
                value = fn()
            except Exception as exc:
                if done is not None:
                    self.post(lambda error=exc: done(None, error))
            else:
                if done is not None:
                    self.post(lambda: done(value, None))

        thread = threading.Thread(target=run, daemon=not lifecycle)
        if lifecycle:
            with self._lifecycle_lock:
                self._lifecycle_workers = [worker for worker in self._lifecycle_workers if worker.is_alive()]
                self._lifecycle_workers.append(thread)
        thread.start()

    def _notice(self, text, seconds=8):
        if self._stopping:
            return
        self.status_notice.setText(text)
        self._notice_timer.start(int(seconds * 1000))

    def _insert_text(self, widget, text, tag=None):
        bar = widget.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        cursor = widget.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        if tag:
            fmt.setForeground(QColor(PALETTE[tag]))
            if tag in {"tool", "toolerr"}:
                fmt.setFont(self.font_mono)
            if tag == "user":
                fmt.setFontWeight(QFont.Weight.Bold)
            if tag == "system":
                fmt.setFontItalic(True)
        cursor.insertText(text, fmt)
        widget.setTextCursor(cursor)
        if at_bottom:
            widget.ensureCursorVisible()

    def _log(self, chunk):
        if chunk and not self._stopping:
            self._insert_text(self.log, chunk if chunk.endswith("\n") else chunk + "\n")

    def _flush_markdown(self):
        """Render the completed assistant segment without re-rendering its deltas."""
        if self._assistant_start is None:
            return
        start, markdown = self._assistant_start, self._assistant_markdown
        self._assistant_start = None
        self._assistant_markdown = ""
        document = QTextDocument()
        document.setDefaultFont(self.chat.font())
        # Qt Markdown otherwise silently interprets/removes raw HTML. Escape it
        # so model output stays literal while Markdown formatting still works.
        document.setMarkdown(markdown.replace("&", "&amp;").replace("<", "&lt;"))
        cursor = self.chat.textCursor()
        cursor.setPosition(start)
        cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
        cursor.insertHtml(document.toHtml())
        end = cursor.position()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(PALETTE["assistant"]))
        cursor.mergeCharFormat(fmt)

    def _chat_line(self, text, tag=None):
        if self._stopping:
            return
        self._flush_markdown()
        self._insert_text(self.chat, ("" if self.at_line_start else "\n") + text + "\n", tag)
        self.at_line_start = True

    def _chat_delta(self, text):
        if text and not self._stopping:
            if self._assistant_start is None:
                cursor = self.chat.textCursor()
                cursor.movePosition(QTextCursor.MoveOperation.End)
                self._assistant_start = cursor.position()
            self._assistant_markdown += text
            self._insert_text(self.chat, text, "assistant")
            self.at_line_start = text.endswith("\n")
            self.turn_text += len(text)

    def _exec_dialog(self, dialog):
        self._dialogs.add(dialog)
        try:
            return dialog.exec()
        finally:
            self._dialogs.discard(dialog)
            dialog.deleteLater()

    def _message(self, title, text, *, confirm=False):
        dialog = QMessageBox(self)
        _apply_theme(dialog)
        dialog.setWindowTitle(title)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(text)
        dialog.setIcon(QMessageBox.Icon.Warning)
        buttons = QMessageBox.StandardButton.Ok
        if confirm:
            buttons |= QMessageBox.StandardButton.Cancel
        dialog.setStandardButtons(buttons)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel if confirm else QMessageBox.StandardButton.Ok)
        return self._exec_dialog(dialog) == QMessageBox.StandardButton.Ok

    def _sync_config(self):
        for name, entry in self.context_entries.items():
            if self.cfg.role and name in {"skills_dir", "mcp_config"}:
                continue
            value = entry.text().strip()
            setattr(self.cfg, name, [item.strip() for item in value.split(os.pathsep) if item.strip()]
                    if name == "module_paths" else value)
        self.cfg.read_vars = self._names(self.read_vars_entry.text())
        self.cfg.camera_vars = self._names(self.camera_vars_entry.text())
        self.cfg.timeout = self.timeout_box.value()
        self.cfg.max_requests = self.requests_box.value()
        self.cfg.max_tool_calls = self.tools_box.value()
        self.cfg.history_turns = self.history_box.value()
        self.cfg.enable_file_tools = self.file_tools_toggle.isChecked()
        self.cfg.enable_shell = self.shell_tools_toggle.isChecked()
        self.cfg.allow_file_writes = self.file_writes_toggle.isChecked()
        self.cfg.allow_shell = self.shell_grant_toggle.isChecked()
        self.cfg.enable_web = self.web_tools_toggle.isChecked()
        self.cfg.allow_web = self.web_grant_toggle.isChecked()
        self.cfg.allow_mcp_tools = self.mcp_tools_toggle.isChecked()
        self.sync_editor()

    def _sync_controls(self):
        for name, entry in self.context_entries.items():
            value = getattr(self.cfg, name)
            entry.setText(os.pathsep.join(value) if name == "module_paths" else value)
        self.read_vars_entry.setText(",".join(self.cfg.read_vars))
        self.camera_vars_entry.setText(",".join(self.cfg.camera_vars))
        self.timeout_box.setValue(self.cfg.timeout)
        self.requests_box.setValue(self.cfg.max_requests)
        self.tools_box.setValue(self.cfg.max_tool_calls)
        self.history_box.setValue(self.cfg.history_turns)
        self.file_tools_toggle.setChecked(bool(self.cfg.enable_file_tools))
        self.shell_tools_toggle.setChecked(bool(self.cfg.enable_shell))
        self.file_writes_toggle.setChecked(bool(self.cfg.allow_file_writes))
        self.shell_grant_toggle.setChecked(bool(self.cfg.allow_shell))
        self.web_tools_toggle.setChecked(bool(self.cfg.enable_web))
        self.web_grant_toggle.setChecked(bool(self.cfg.allow_web))
        self.mcp_tools_toggle.setChecked(bool(self.cfg.allow_mcp_tools))
        self._sync_role_paths()

    def _browse_into(self, entry):
        chosen = QFileDialog.getExistingDirectory(self, "选择目录", self.cfg.workspace or default_workspace())
        if chosen:
            entry.setText(chosen)
            self._sync_config()

    def _refresh_model_label(self):
        model = self.cfg.model or os.environ.get("MYBOT_MODEL", "")
        key_env = self.cfg.api_key_env or "厂商默认变量"
        endpoint = self.cfg.base_url or "厂商默认"
        self.model_label.setText(f"模型：{model or '未设置（需 MYBOT_MODEL）'}\n端点：{endpoint}\n密钥变量：{key_env}")

    def pick_workspace(self):
        chosen = QFileDialog.getExistingDirectory(self, "打开工作区", self.cfg.workspace or default_workspace())
        if not chosen or self._stopping:
            return
        self.cfg.workspace = chosen
        self.cfg.robot = ""
        self.refresh_context(reload_robot=False)
        self._restart_server()

    def pick_robot(self):
        if self._is_dnfs():
            self._pick_dnfs_robot()
            return
        chosen, _ = QFileDialog.getOpenFileName(
            self, "选择机器人结构", self.cfg.workspace or default_workspace(), "SQL (*.sql)")
        if chosen and not self._stopping:
            changed = chosen != self.cfg.robot
            self.cfg.robot = chosen
            self.refresh_context()
            if changed and not self._gui_load:
                self._preview_world()

    def _pick_dnfs_robot(self):
        workspace = self.cfg.workspace or default_workspace()
        config_path = _dnfs_config_for_read(self.cfg, workspace)
        try:
            from ..source import load_dnfs_config
            names = sorted(load_dnfs_config(config_path).robots)
        except Exception as exc:
            self._message("dnfs.toml 不可用", str(exc))
            return
        if not names:
            self._message("没有机器人", "dnfs.toml 里没有 [robots.*]。")
            return
        current = (self.cfg.dnfs_robot or "").strip()
        start = names.index(current) if current in names else 0
        chosen, accepted = QInputDialog.getItem(self, "选择 dnfs 机器人", "机器人名", names, start, False)
        if accepted and chosen and not self._stopping:
            changed = chosen != (self.cfg.dnfs_robot or "").strip()
            self._set_dnfs_robot(chosen)
            self.refresh_context()
            if changed and not self._gui_load:
                # Show the new robot's world at once. Restarting serve would take
                # seconds and would still only rebuild the profile, because the
                # world is built from the session's own structure.
                self._preview_world()

    def _load_role_list(self):
        current = self.cfg.role
        try:
            roles = list_roles()
        except OSError:
            roles = []
        self.role_box.blockSignals(True)
        self.role_box.clear()
        self.role_box.addItem("默认（全局 Prompt）", "")
        for item in roles:
            self.role_box.addItem(item["name"], item["name"])
            index = self.role_box.count() - 1
            self.role_box.setItemData(index, item.get("description") or item["root"],
                                      Qt.ItemDataRole.ToolTipRole)
        index = self.role_box.findData(current)
        self.role_box.setCurrentIndex(index if index >= 0 else 0)
        self.cfg.role = self.role_box.currentData() or ""
        self.role_box.blockSignals(False)
        self._sync_role_paths()

    def _sync_role_paths(self):
        role = self.cfg.role
        if role:
            root = role_path(role)
            values = {"skills_dir": str(root / "skills"), "mcp_config": str(root / "mcp.json")}
        else:
            values = {name: getattr(self.cfg, name) for name in ("skills_dir", "mcp_config")}
        for name, value in values.items():
            entry = self.context_entries[name]
            entry.blockSignals(True)
            entry.setText(value)
            entry.setToolTip(value)
            entry.setEnabled(not role)
            entry.blockSignals(False)
        self.on_permission_toggle()

    def on_role_changed(self):
        self.cfg.role = self.role_box.currentData() or ""
        self._sync_role_paths()
        self._save()
        self._notice(f"已选择角色：{self.cfg.role}" if self.cfg.role else "已使用全局 Prompt 与默认能力")

    def new_role(self):
        if self._stopping or self.busy:
            return
        name, accepted = QInputDialog.getText(self, "新建 Agent 角色", "角色名（字母、数字、中文、_、-、.）：")
        name = name.strip()
        if not accepted or not name:
            return
        workspace = self.cfg.workspace or default_workspace()
        skills = self._skills_root()
        mcp = self._mcp_root()
        try:
            role = create_role_profile(
                name,
                skills_from=skills if skills and Path(skills).is_dir() else None,
                mcp_from=mcp if mcp and Path(mcp).is_file() else None,
            )
        except Exception as exc:
            self._message("新建角色失败", str(exc))
            return
        self.cfg.role = role.name
        self._load_role_list()
        self._save()
        self._notice(f"角色 {role.name} 已创建：{role.root}")
        if workspace:
            self._resource_roots = None

    def _load_robot_list(self):
        if self._is_dnfs():
            self._load_dnfs_robot_list()
            return
        root = Path(self.cfg.workspace or default_workspace()).absolute()
        self._set_workspace_label(str(root))
        found = []
        for base in (root / "robots", root):
            if base.is_dir():
                found.extend(str(path) for path in sorted(base.glob("*.sql")) if path.is_file())
        current = self._robot_path()
        if current and Path(current).is_file():
            found.insert(0, current)
        unique = list(dict.fromkeys(found))
        self.robot_box.clear()
        for path in unique:
            try:
                shown = Path(os.path.relpath(path, root)).as_posix()
            except ValueError:
                shown = path
            self.robot_box.addItem(shown, path)
        index = self.robot_box.findData(current)
        # Discovering a file is not consent to run its drivers.
        self.robot_box.setCurrentIndex(index)
        self.cfg.robot = self.robot_box.currentData() or ""

    def _set_dnfs_robot(self, name):
        self.cfg.dnfs_robot = name or ""
        entry = getattr(self, "context_entries", {}).get("dnfs_robot")
        if entry is not None and entry.text().strip() != self.cfg.dnfs_robot:
            entry.setText(self.cfg.dnfs_robot)

    def _show_dnfs_loading(self, message=""):
        self.dnfs_loading_message.setText(message)
        self.sim_pages.setCurrentWidget(self.dnfs_loading_page if message else self.center_tabs)
        self.center_tabs.setEnabled(not message)
        self.editor.set_commands_locked(bool(message))
        self._sync_weather_enabled()
        self._refresh_status()

    def _dnfs_blocked(self):
        return self.sim_pages.currentWidget() is self.dnfs_loading_page

    def _weather_ready(self):
        """Weather plays only while the simulator backend is up and usable."""
        client = self.serve
        if (client is None or not getattr(client, "alive", True) or self._stopping
                or self.starting or self._retiring or self._restart_pending):
            return False
        if self._dnfs_blocked() or self._loading_robot is not None:
            return False
        return not self._gui_load or self._robot_active

    def _sync_weather_enabled(self):
        """Suppress world-spec rain/thunder when the simulator is not running normally."""
        self.scene3d.set_weather_enabled(self._weather_ready())

    def _load_structure(self):
        client = self.serve
        if not client or self._stopping:
            return
        self._sync_config()
        robot = self._robot_path()
        dnfs = self._is_dnfs() and bool(robot)
        preload = self._deferred_start and not self._game_started
        self._show_dnfs_loading("正在加载 dnfs 资源并激活结构…" if dnfs else "")
        if self.busy or self._editor_run is not None:
            self._deferred_reload = True
            return
        self._preview_id += 1
        generation = self._preview_id
        if self._loading_robot is not None:
            client.cancel(self._loading_robot)
        self._robot_active = False
        self._robot_loaded = False
        self._starting_game = False
        self._set_binding_instances()
        self.udp_preview.release_local_stream()
        self._hardware_generation += 1
        self._hardware_timer.stop()
        self.hardware_tree.clear()
        self.hardware_note.setText("正在加载结构…" if preload else "正在激活结构…")
        workspace = self.cfg.workspace or default_workspace()
        name = Path(robot).name
        self._sync_weather_enabled()
        self.scene3d.show_activity(f"正在加载结构：{name}" if preload and robot
                                   else (f"正在激活结构：{name}" if robot else "当前未选择结构"))
        hardware = bool(robot and self.hardware_toggle.isChecked())
        denied = hardware and not self._confirm_hardware()
        if self._stopping or client is not self.serve or generation != self._preview_id:
            return
        params = {"generation": generation}
        if preload:
            params["preload"] = True
        if robot and not denied:
            params.update(robot=robot, source=self.cfg.source, scriptsDir=self._scripts_root(),
                          modulePaths=self._module_paths(), allowHardware=hardware,
                          cameraSrcDir=_absolute(self.cfg.camera_src_dir, workspace) or None,
                          dnfsConfig=_absolute(self.cfg.dnfs_config, workspace) or None,
                          dnfsRobot=self.cfg.dnfs_robot, vars=self.cfg.vars or None,
                          world=self._local_world(robot))

        def done(value, error):
            if self._stopping or client is not self.serve or generation != self._preview_id:
                return
            self._loading_robot = None
            self._startup_ready = True
            self.scene3d.allow_show(True)
            state = "" if error else str((value or {}).get("state") or "")
            loaded = state in {"Active", "Loaded"}
            self._robot_loaded = loaded
            self._robot_active = state == "Active"
            self._sync_weather_enabled()
            if not loaded:
                self._robot_loaded = False
                reason = str(error) if error else ("未授权实体硬件" if denied else "未选择结构")
                if dnfs:
                    self._show_dnfs_loading()
                self._sync_weather_enabled()
                self.hardware_note.setText("未激活：" + reason)
                self.scene3d.show_activity(f"结构未激活：{_last_line(reason, 160)}")
                self._log(f"[gui] 未激活：{reason}\n")
                self.pending_task = ""
                self._set_binding_instances()
                return
            self._set_binding_instances(value)
            items = value.get("hardware", [])
            self._loaded_hardware = items
            for item in items:
                QTreeWidgetItem(self.hardware_tree, [item["name"], item["type"], _brief(item["metadata"], 80)])
            if self._robot_active:
                self.hardware_note.setText(f"{len(items)} 个变量（已激活）")
                self.scene3d.show_activity(f"结构已激活：{name}", duration_ms=3000)
                self._log(f"[gui] 结构已激活：{robot}\n")
                self.udp_preview.receive_local_stream(items)
            else:
                self.hardware_note.setText(f"{len(items)} 个变量（已加载，等待进入游戏）")
                self.scene3d.show_activity(f"结构已加载：{name}")
                self._log(f"[gui] 结构已加载（等待进入游戏）：{robot}\n")
            if dnfs:
                self._show_dnfs_loading()
            self._sync_weather_enabled()
            if preload and not self._robot_active and self._game_started:
                self._activate_loaded_structure()
                return
            if self.pending_task and self._robot_active:
                task, self.pending_task = self.pending_task, ""
                self._submit_task(task)

        try:
            self._loading_robot, future = client.start_request("gui.load", params)
        except RpcError as exc:
            done(None, exc)
            return
        self._background(lambda: future.result(), done)

    def ready_to_enter(self):
        """Whether startup loading has finished (success or failure)."""
        return self._startup_ready

    def start_background_music(self):
        """Start the looping background track once; safe to call repeatedly."""
        if self._music_started or self._stopping:
            return
        self._music_started = True
        self.music.play()

    def stop_background_music(self):
        self._music_started = False
        self.music.stop()

    def showEvent(self, event):
        super().showEvent(event)
        if self._game_started and not self._stopping:
            self.start_background_music()

    def start_game(self):
        """Start the preloaded game when the operator leaves the entry screen.

        Entry is blocked by the splash until startup loading has finished;
        this activates the preloaded structure's devices, Daemons and
        simulator clock.
        """
        if self._game_started or not self._startup_ready:
            return
        self._game_started = True
        self._deferred_start = False
        self.start_background_music()
        self._sync_weather_enabled()
        if self._loading_robot is not None:
            return
        self._activate_loaded_structure()

    def _activate_loaded_structure(self):
        if self._robot_active or self._starting_game or not self._robot_loaded:
            return
        client = self.serve
        if client is None or self._stopping:
            return
        generation = self._preview_id
        self._starting_game = True
        self.scene3d.show_activity("正在启动游戏…")

        def done(value, error):
            if self._stopping or client is not self.serve or generation != self._preview_id:
                if generation == self._preview_id:
                    self._starting_game = False
                return
            self._starting_game = False
            if error is not None:
                self._log(f"[gui] 启动游戏失败：{error}\n")
                self.scene3d.show_activity(f"启动游戏失败：{_last_line(str(error), 160)}")
                return
            self._robot_active = (value or {}).get("state") == "Active"
            self._robot_loaded = self._robot_active
            self._sync_weather_enabled()
            if not self._robot_active:
                return
            items = (value or {}).get("hardware") or self._loaded_hardware
            self._loaded_hardware = items
            self.hardware_note.setText(f"{len(items)} 个变量（已激活）")
            self.scene3d.show_activity("游戏已启动", duration_ms=2000)
            self._log("[gui] 游戏已启动\n")
            if items:
                self.udp_preview.receive_local_stream(items)
            if self.pending_task and not self._dnfs_blocked():
                task, self.pending_task = self.pending_task, ""
                self._submit_task(task)

        try:
            _, future = client.start_request("gui.start", {"generation": generation})
        except RpcError as exc:
            self._starting_game = False
            self._log(f"[gui] 启动游戏失败：{exc}\n")
            return
        self._background(lambda: future.result(), done)

    def _preview_world(self):
        """Show the selected robot in the 3D view right away.

        Building the world is a local operation, so the viewer switches in
        milliseconds instead of waiting for an agent turn. A failure is only
        reported in the log: the robot itself will say what is wrong when it is
        actually loaded.
        """
        if self._gui_load:
            self._load_structure()
            return
        client = self.serve
        self._log(f"[gui] 预览请求：serve={'有' if client else '无'} "
                  f"stopping={self._stopping} source={self.cfg.source} "
                  f"robot={self.cfg.dnfs_robot!r}\n")
        if client is None or self._stopping:
            return
        workspace = self.cfg.workspace or default_workspace()
        params = {
            "robot": self._robot_path(),
            "world": self._local_world(self._robot_path()),
            "source": self.cfg.source,
            "dnfsConfig": _absolute(self.cfg.dnfs_config, workspace),
            "dnfsRobot": self.cfg.dnfs_robot,
        }

        dnfs = self._is_dnfs() and bool(self._robot_path())
        self._show_dnfs_loading("正在加载 dnfs 资源并构建预览…" if dnfs else "")
        self._preview_id += 1
        request_id = self._preview_id

        def run():
            try:
                return client.request("sim.preview", params)
            except RpcError as exc:
                return {"ok": False, "reason": str(exc)}

        def done(value, error):
            if self._stopping or client is not self.serve or request_id != self._preview_id:
                return
            if not self._gui_load:
                self._startup_ready = True
            if dnfs:
                self._show_dnfs_loading()
            if error is not None:
                self._log(f"[gui] 世界预览失败：{error}\n")
                # Waiting forever is worse than showing the profile: reveal it
                # and let the log carry the reason.
                self.scene3d.allow_show(True)
                return
            info = value or {}
            self._log(f"[gui] 世界预览：ok={info.get('ok')} legs={info.get('legs')} "
                      f"parts={info.get('parts')} world={info.get('world') or '-'}"
                      f"{' 原因=' + str(info.get('reason')) if info.get('reason') else ''}\n")
            # The robot's own world is in place (or there is no better one to
            # wait for), so let the view appear.
            self.scene3d.allow_show(True)
            if dnfs and self.pending_task:
                task, self.pending_task = self.pending_task, ""
                self._submit_task(task)

        self._background(run, done)

    def _load_dnfs_robot_list(self):
        workspace = self.cfg.workspace or default_workspace()
        self._set_workspace_label(str(Path(workspace).absolute()))
        config_path = _dnfs_config_for_read(self.cfg, workspace)
        names, error = [], None
        if config_path:
            try:
                from ..source import load_dnfs_config
                names = sorted(load_dnfs_config(config_path).robots)
            except Exception as exc:  # missing/invalid dnfs.toml stays visible, never silent
                error = str(exc)
        current = (self.cfg.dnfs_robot or "").strip()
        shown = list(names)
        if current and current not in shown:
            shown.insert(0, current)
        self.robot_box.blockSignals(True)
        self.robot_box.clear()
        for name in shown:
            self.robot_box.addItem(f"{name} (dnfs)", name)
        index = self.robot_box.findData(current)
        self.robot_box.setCurrentIndex(index)
        self._set_dnfs_robot(self.robot_box.currentData() or "")
        self.robot_box.blockSignals(False)
        if error:
            self.hardware_note.setText(f"dnfs.toml 读取失败：{error}")

    def on_robot_changed(self):
        previous = self.cfg.dnfs_robot if self._is_dnfs() else self.cfg.robot
        if self._is_dnfs():
            self._set_dnfs_robot(self.robot_box.currentData() or "")
        else:
            self.cfg.robot = self.robot_box.currentData() or ""
        self.sync_editor()
        if not self._gui_load:
            self._hardware_timer.start(140)
        if (self.cfg.dnfs_robot if self._is_dnfs() else self.cfg.robot) != previous:
            # Picking from the toolbar is the usual way a robot is changed, so
            # this is where the viewer has to follow. Without it the world only
            # changed once a conversation activated a session, which is what
            # made the switch feel like it needed a chat turn.
            self._preview_world()

    def _is_dnfs(self):
        return str(getattr(self.cfg, "source", "filesystem")).strip().lower() == "dnfs"

    def _robot_path(self):
        if self._is_dnfs():
            return (self.cfg.dnfs_robot or self.cfg.robot or "").strip()
        return _absolute(self.cfg.robot, self.cfg.workspace or default_workspace())

    def _local_world(self, robot):
        """An explicit launch world wins for its robot, then a same-stem TOML."""
        if self._is_dnfs() or not robot or Path(robot).suffix.lower() != ".sql":
            return None
        if self._launch_world is not None and robot == self._launch_world[0]:
            return self._launch_world[1]
        world = Path(robot).with_suffix(".toml")
        return str(world) if world.is_file() else None

    def _scripts_root(self):
        root = self.cfg.workspace or default_workspace()
        configured = _absolute(self.cfg.scripts_dir, root)
        if configured:
            return configured
        candidate = Path(root).absolute() / "scripts"
        return str(candidate if candidate.is_dir() else Path(root).absolute())

    def _skills_root(self):
        if self.cfg.role:
            return str(role_path(self.cfg.role) / "skills")
        return _absolute(self.cfg.skills_dir, self.cfg.workspace or default_workspace())

    def _mcp_root(self):
        if self.cfg.role:
            return str(role_path(self.cfg.role) / "mcp.json")
        return _absolute(self.cfg.mcp_config, self.cfg.workspace or default_workspace())

    def _module_paths(self):
        root = self.cfg.workspace or default_workspace()
        return [_absolute(item, root) for item in self.cfg.module_paths if str(item).strip()]

    def _stop_client(self, client):
        with self._lifecycle_lock:
            event = self._clients.get(client)
            owner = event is None
            if owner:
                event = self._clients[client] = threading.Event()
        if not owner:
            event.wait()
            return
        try:
            client.stop(grace=1)
        except Exception as exc:
            print(f"pymybot gui: stop failed: {exc}", file=sys.stderr)
        finally:
            with self._lifecycle_lock:
                event.set()
                self._clients.pop(client, None)

    def _start_server(self):
        if self.serve is not None or self.starting or self._retiring or self._stopping:
            return
        self._start_timer.stop()
        self.starting = True
        self._restart_pending = False
        self.generation += 1
        generation = self.generation
        self.serve_state = "启动中…"
        self._sync_weather_enabled()
        self._refresh_status()
        workspace = self.cfg.workspace or default_workspace()
        workspace = str(Path(workspace).expanduser())
        if not Path(workspace).is_dir():
            self.starting = False
            self._startup_ready = True
            self.serve_state = f"工作区不存在：{workspace}"
            self.scene3d.show_activity(self.serve_state)
            if self._dnfs_blocked():
                self._show_dnfs_loading()
            self._log(f"[gui] 工作区不存在或不是目录：{workspace}\n")
            self._chat_line(f"工作区不存在或不是目录：{workspace}", "error")
            self._chat_line("在「设置 → 通用 → 工作区」选择已存在的目录，"
                            "或修改 config.toml 的 paths.workspace。", "system")
            self._refresh_status()
            return
        python = resolve_python(workspace, self.cfg.python)
        serve_args = ["-m", "pymybot", "serve"]
        if not self.cfg.session_log:
            serve_args.append("--no-session-log")
        config_file = Path(self.config_path)
        if config_file.suffix.lower() == ".toml":
            serve_args.append(f"--config={config_file}")

        def work():
            client = ServeClient(
                python, workspace, python_args=tuple(serve_args),
                on_notify=lambda method, params: self.post(lambda: self._on_notify(generation, method, params)),
                on_request=lambda ident, method, params: self.post(
                    lambda: self._on_request(generation, ident, method, params)),
                on_stderr=lambda chunk: self.post(lambda: self._server_log(generation, chunk)),
                on_exit=lambda code: self.post(lambda: self._on_serve_exit(generation, code)),
            )
            with self._lifecycle_lock:
                self._clients[client] = None
                stopping = self._stopping
            try:
                if stopping:
                    raise RpcError("GUI closed during startup")
                info = client.request("initialize", timeout=90)
                if self._stopping:
                    raise RpcError("GUI closed during startup")
                return client, info
            except BaseException:
                self._stop_client(client)
                raise

        self._background(work, lambda value, error: self._server_started(generation, value, error), lifecycle=True)

    def _server_started(self, generation, value, error):
        self.starting = False
        if self._stopping:
            if value is not None:
                self._background(lambda: self._stop_client(value[0]), lifecycle=True)
            return
        if generation != self.generation:
            if value is not None:
                self._start_after_stop(value[0])
            elif self._restart_pending:
                self._schedule_start()
            return
        if error is not None:
            self.serve = None
            self._startup_ready = True
            self._sync_weather_enabled()
            self.serve_state = f"启动失败：{error}"
            self.scene3d.show_activity(f"模拟器后端启动失败：{_last_line(str(error), 160)}")
            if self._dnfs_blocked():
                self._show_dnfs_loading()
            self._log(f"[gui] serve 启动失败：{error}\n")
            self._chat_line(f"无法启动 pymybot serve：{error}", "error")
            self._chat_line("检查 Python 解释器与 pymybot 安装；也可以在设置里指定解释器。", "system")
            self._refresh_status()
            return
        client, info = value
        if not client.alive:
            self._on_serve_exit(generation, "启动时退出")
            return
        self.serve = client
        self._gui_load = bool(info.get("guiLoad"))
        self._loading_robot = None
        self._robot_active = False
        self._robot_loaded = False
        self._sync_weather_enabled()
        self.agent_available = bool(info.get("agent"))
        self._subscribe_sim(client)
        if not self._gui_load:
            self.scene3d.show_activity("")
        # Show the selected robot straight away. Without this the view shows the
        # built-in profile until something else builds a world, and a robot that
        # was picked before launching only appeared after a conversation.
        self._preview_world()
        self.mcp_available = bool(info.get("mcp"))
        self.serve_state = f"就绪（协议 {info.get('protocol')}）"
        self._log(f"[gui] serve 就绪：{json.dumps(info, ensure_ascii=False)}\n")
        if not self.agent_available:
            self._chat_line("智能体不可用：当前解释器缺少 PydanticAI 依赖。", "error")
            self._chat_line("安装 pymybot[agent] 后重启本窗口；或用 --no-gui 走命令行控制器。", "system")
        elif not self.greeted:
            self.greeted = True
            self._chat_line("与机器人对话即可：模型会先列出硬件，再按需运行动作脚本。", "system")
        self._refresh_status()
        if (self.pending_task and not self._dnfs_blocked()
                and not (self._deferred_start and not self._game_started)):
            task, self.pending_task = self.pending_task, ""
            self._submit_task(task)
            self._refresh_status()

    def _schedule_start(self):
        self._restart_pending = False
        if not self._stopping:
            self._start_timer.start(150)

    def _start_after_stop(self, client):
        self._retiring = True
        self._background(lambda: self._stop_client(client), self._retired, lifecycle=True)

    def _retired(self, _value, _error):
        self._retiring = False
        if not self._stopping:
            self._schedule_start()

    def _dismiss_approvals(self):
        for dialog in tuple(self._dialogs):
            if isinstance(dialog, ToolDialog):
                dialog.reject()

    def _restart_server(self):
        if self._stopping:
            return
        self._start_timer.stop()
        client, self.serve = self.serve, None
        self._sim_scene = None
        self.agent_available = False
        self.mcp_available = False
        self.generation += 1
        self._dismiss_approvals()
        self._sync_weather_enabled()
        self.serve_state = "重新启动…"
        self.scene3d.show_activity("正在重新启动模拟器后端…")
        if self.busy:
            self._chat_line("服务重启；上一轮结果未知，检查机器人后再重试。", "error")
        self.turn_id = None
        self.turn_text = 0
        self.at_line_start = True
        self._set_busy(False)
        self._restart_pending = True
        if self.starting or self._retiring:
            return
        if client is None:
            self._schedule_start()
        else:
            self._start_after_stop(client)

    def _on_serve_exit(self, generation, code):
        if generation != self.generation or self._stopping:
            return
        self._startup_ready = True
        self.serve = None
        self._sim_scene = None
        self.agent_available = False
        self.mcp_available = False
        self._dismiss_approvals()
        self._sync_weather_enabled()
        self.serve_state = f"已退出（{code}）"
        self._loading_robot = None
        self._robot_active = False
        if self._dnfs_blocked():
            self._show_dnfs_loading()
        self.scene3d.show_activity(f"模拟器后端已退出（{code}）")
        if self.busy:
            self._chat_line("pymybot serve 已退出；本轮结果未知，检查机器人后再重试。", "error")
        self.turn_id = None
        self._set_busy(False)

    def _server_log(self, generation, chunk):
        if generation == self.generation:
            self._log(chunk)

    def _on_notify(self, generation, method, params):
        if generation != self.generation or self._stopping:
            return
        if method == "session":
            if self._gui_load and self._loading_robot is None and params.get("state") == "Inactive":
                self._robot_active = False
                self._sync_weather_enabled()
                self._set_binding_instances()
                self.udp_preview.release_local_stream()
                self.hardware_note.setText("未激活 · 按 F5 重新加载")
                self.scene3d.show_activity("结构未激活 · 按 F5 重新加载")
            self.agent_available = bool(params.get("agent")) or self.agent_available
            self._refresh_status()
        elif method == "agent.event":
            self._on_agent_event(params)
        elif method == "sample":
            self._log(f"[sample] {_brief(params)}\n")
        elif method == "sim.state":
            self._apply_sim_state(params)

    def _subscribe_sim(self, client):
        try:
            client.start_request("sim.subscribe", {"intervalMs": 33, "compact": True})
        except RpcError as exc:
            self._log(f"[gui] sim 订阅失败：{exc}\n")

    def _apply_sim_state(self, state):
        if not isinstance(state, dict):
            return
        revision = state.get("scene_revision")
        if isinstance(state.get("scene"), dict):
            self._sim_scene = (revision, state["scene"])
        elif self._sim_scene is not None and self._sim_scene[0] == revision:
            state = {**state, "scene": self._sim_scene[1]}
        self._sync_weather_enabled()
        pose = state.get("pose")
        if isinstance(pose, dict):
            self.scene3d.set_pose(pose.get("roll", 0.0), pose.get("pitch", 0.0), pose.get("y"),
                                  pose.get("x"), pose.get("z"), pose.get("yaw"))
        args = spider_joint_args(state.get("joints"))
        if self.scene3d.set_scene(state):
            return
        if args is not None:
            self.scene3d.set_spider(*args)

    def _on_request(self, generation, ident, method, params):
        client = self.serve
        if generation != self.generation or client is None or self._stopping:
            return
        result = {"approved": self._ask_tool(params)} if method == "confirm" else None
        if self._stopping or generation != self.generation or client is not self.serve:
            return
        try:
            client.respond(ident, result)
        except RpcError as exc:
            self._log(f"[gui] 回复失败：{exc}\n")

    def _on_agent_event(self, params):
        if params.get("id") != self.turn_id:
            return
        event = params.get("event") or {}
        kind = event.get("type")
        if kind == "text_delta":
            self._chat_delta(str(event.get("text") or ""))
        elif kind == "prompt_version":
            self._show_prompt_version(event.get("hash"))
        elif kind == "tool_call":
            tool = event.get("tool")
            arguments = ("[提示词内容仅在审批窗口显示]" if tool in {"prompt:update_prompt", "update_prompt"}
                         else _brief(event.get("arguments")))
            self._chat_line(f"→ {tool} {arguments}", "tool")
        elif kind == "tool_result":
            tool, ok, state = event.get("tool"), event.get("ok"), event.get("state")
            status = "" if ok is None else ("ok" if ok else "失败")
            if state:
                status = f"{status} / {state}" if status else str(state)
            self._chat_line(f"⇦ {tool} {status}".rstrip(), "tool" if ok is not False else "toolerr")

    def send_task(self):
        if self._stopping or self._dnfs_blocked():
            return
        task = self.task_box.toPlainText().strip()
        if not task:
            return
        if self.busy:
            self._notice("上一轮还在执行，先点停止或等待完成")
            return
        if self.serve is None:
            self.pending_task = task
            self._notice("正在启动 pymybot serve…")
            self._start_server()
            self._refresh_status()
            return
        self._submit_task(task)

    def _submit_task(self, task):
        if self._dnfs_blocked():
            return
        if self._editor_run is not None:
            self._notice("编辑器正在运行脚本，请先停止或等待完成")
            return
        if self._gui_load and self._loading_robot is not None:
            self.pending_task = task
            return
        if self._gui_load and not self._robot_active:
            if self._starting_game or (self._robot_loaded and self._game_started):
                self.pending_task = task
                return
            self._notice("结构尚未激活，请检查配置并按 F5 重新加载")
            return
        if not self.agent_available:
            self._notice("智能体不可用：缺少 PydanticAI 依赖")
            return
        self._sync_config()
        robot = self._robot_path()
        if self._is_dnfs():
            if not robot:
                self._message("需要 dnfs 机器人", "先在工具栏选择 dnfs 机器人名。")
                return
        elif not robot or not Path(robot).is_file():
            self._message("需要结构文件", "先选择机器人结构（.sql）文件。")
            return
        scripts = self._scripts_root()
        if not Path(scripts).is_dir():
            self._message("脚本目录不存在", f"脚本根目录不存在：\n{scripts}")
            return
        if self._send(task) and self.task_box.toPlainText().strip() == task:
            self.task_box.clear()

    def _prompt_library(self):
        """Pick the same prompt source the agent will use: dnfs when configured,
        otherwise the local library. The nodes come from the selected robot's
        ``prompts`` entry in dnfs.toml, which may name several to compose."""
        nodes = []
        workspace = self.cfg.workspace or default_workspace()
        config_path = _dnfs_config_for_read(self.cfg, workspace)
        if self._is_dnfs():
            try:
                from ..source import load_dnfs_config
                config = load_dnfs_config(config_path)
                robot = (self.cfg.dnfs_robot or self.cfg.robot or "").strip()
                spec = config.robots.get(robot) if config is not None else None
                if spec is not None and spec.prompts:
                    nodes = _prompt_nodes(spec.prompts)
            except Exception:
                nodes = []
        if nodes:
            from types import SimpleNamespace
            from ..prompt_dnfs import DnfsPromptLibrary
            return DnfsPromptLibrary(
                nodes, config=SimpleNamespace(dnfs_config=config_path or None,
                                              timeout=self.cfg.timeout),
                root=spec.root if spec is not None else None), nodes
        from ..prompts import PromptLibrary
        return PromptLibrary(home=role_path(self.cfg.role) / "prompts" if self.cfg.role else None), None

    def _send(self, task):
        client, generation = self.serve, self.generation
        if self._stopping or client is None or not self.agent_available or self.busy:
            return False
        if not self._gui_load and self.hardware_toggle.isChecked() and not self._confirm_hardware():
            return False
        self._sync_config()
        if self.shell_tools_toggle.isChecked() and not self.file_tools_toggle.isChecked():
            self._notice("Shell 工具需要先启用文件工具")
            return False
        for kind, toggle in (("file_writes", self.file_writes_toggle),
                             ("shell", self.shell_grant_toggle),
                             ("web", self.web_grant_toggle),
                             ("mcp", self.mcp_tools_toggle)):
            if toggle.isChecked() and kind not in self._confirmed_grants:
                if not self._confirm_grant(kind):
                    toggle.setChecked(False)
                    return False
                self._confirmed_grants.add(kind)
        if self._stopping or client is not self.serve or generation != self.generation or self.busy:
            return False
        try:
            # Revalidate just before dispatch, including when an earlier turn was
            # valid. Backend validation remains authoritative for any later race.
            library, _node = self._prompt_library()
            library.ensure_home()
            library.compose()
        except Exception as exc:
            self._message("发送已阻止：提示词安全校验失败",
                          f"{exc}\n\n0 / 100 安全层必须保持完整。请到「设置 → 提示词」"
                          "检查，必要时明确确认「恢复全部默认」修复后再发送。")
            return False
        params = self._agent_params(task)
        if self._gui_load:
            params["requireGuiRobot"] = True
        try:
            ident, future = client.start_request("agent.ask", params)
        except RpcError as exc:
            self._chat_line(str(exc), "error")
            return False
        self._chat_line(f"你：{task}", "user")
        self.last_task = task
        self.last_failed = False
        self.turn_id = ident
        self.turn_text = 0
        self.at_line_start = True
        self._set_busy(True)
        self._background(lambda: future.result(),
                         lambda value, error: self._turn_done(generation, ident, value, error))
        return True

    def _agent_params(self, task):
        workspace = self.cfg.workspace or default_workspace()
        use_workspace = self.file_tools_toggle.isChecked() or self.shell_tools_toggle.isChecked()
        schedule = self.agent_parallel.options()
        params = {
            "parallelDepth": schedule["parallel_depth"], "parallelYield": schedule["parallel_yield"],
            "parallelWait": schedule["parallel_wait"],
            "task": task, "role": self.cfg.role or None,
            "robot": self._robot_path(), "scriptsDir": self._scripts_root(),
            "world": self._local_world(self._robot_path()),
            "source": self.cfg.source, "dnfsConfig": _absolute(self.cfg.dnfs_config, workspace),
            "dnfsRobot": self.cfg.dnfs_robot,
            "debugToolErrors": self.cfg.debug_tool_errors,
            "cameraSrcDir": _absolute(self.cfg.camera_src_dir, workspace),
            "skillsDir": "" if self.cfg.role else self._skills_root(),
            "mcpConfig": "" if self.cfg.role else self._mcp_root(),
            "readVars": self.cfg.read_vars, "cameraVars": self.cfg.camera_vars,
            "vars": self.cfg.vars or None,
            "allowActions": self.actions_toggle.isChecked(),
            "allowHardware": self.hardware_toggle.isChecked(),
            "allowMcpTools": self.mcp_tools_toggle.isChecked(),
            "workspaceDir": workspace if use_workspace else "",
            "enableShell": self.shell_tools_toggle.isChecked(),
            "allowShell": self.shell_grant_toggle.isChecked(),
            "allowFileWrites": self.file_writes_toggle.isChecked(),
            "historyTurns": self.cfg.history_turns,
            "maxHistoryBytes": self.cfg.max_history_bytes,
            "maxContextTokens": self.cfg.max_context_tokens,
            "contextReserveTokens": self.cfg.context_reserve_tokens,
            "summarizeContext": self.cfg.context_summarize,
            "summaryTargetTokens": self.cfg.summary_target_tokens,
            "summaryKeepRecentTurns": self.cfg.summary_keep_recent_turns,
            "promptFile": _absolute(self.cfg.prompt_file, workspace),
            "autoStats": self.cfg.auto_stats,
            "contextBytes": self.cfg.context_bytes,
            "intent": self.cfg.intent_mode,
            "sandbox": self.cfg.sandbox_mode,
            "enableWeb": self.cfg.enable_web,
            "allowWeb": self.cfg.allow_web,
            "searchEndpoint": self.cfg.search_endpoint if self.cfg.enable_web else "",
            "timeout": self.cfg.timeout, "maxRequests": self.cfg.max_requests,
            "maxToolCalls": self.cfg.max_tool_calls, "modulePaths": self._module_paths(),
        }
        for key, name in (("model", "model"), ("baseUrl", "base_url"), ("apiKeyEnv", "api_key_env")):
            value = getattr(self.cfg, name)
            if value:
                params[key] = value
        return {key: value for key, value in params.items() if value not in ("", [], None)}

    def _turn_done(self, generation, ident, result, error):
        if self._stopping or generation != self.generation or ident != self.turn_id:
            return
        self.turn_id = None
        self._dismiss_approvals()
        self._set_busy(False)
        if self._deferred_reload:
            self._deferred_reload = False
            self._load_structure()
        if error is not None:
            self.last_failed = True
            if isinstance(error, RpcError) and error.code == CANCELLED:
                self._chat_line("[已停止]", "system")
            else:
                self._chat_line(str(error), "error")
                for event in getattr(error, "tool_events", []):
                    summary = ("prompt:update_prompt [内容已隐藏]"
                               if event.get("tool") in {"prompt:update_prompt", "update_prompt", "read_prompt"}
                               else _brief(event, 200))
                    self._chat_line(f"  {summary}", "system")
            self._refresh_status()
            return
        result = result or {}
        self._show_prompt_version((result.get("prompt_version") or {}).get("hash"))
        if self.turn_text == 0 and result.get("output"):
            self._chat_delta(str(result["output"]))
        usage = result.get("usage") or {}
        intent = result.get("intent") or {}
        if intent.get("name") not in (None, "off"):
            label = INTENT_LABELS.get(intent["name"], intent["name"])
            self._notice(f"意图：{label} · 置信度 {float(intent.get('confidence') or 0):.0%}",
                         seconds=4)
        # One blank line between the answer and the turn summary.
        self._chat_line("", "system")
        self._chat_line(
            "[完成 · 请求 {requests} · 工具 {tool_calls} · tokens {input_tokens}/{output_tokens}]".format(
                requests=usage.get("requests", "?"), tool_calls=usage.get("tool_calls", "?"),
                input_tokens=usage.get("input_tokens", "?"), output_tokens=usage.get("output_tokens", "?")),
            "system")

    def _show_prompt_version(self, digest):
        if isinstance(digest, str) and len(digest) >= 16 and all(c in "0123456789abcdef" for c in digest.lower()):
            self.status_prompt.setText(f"提示词：{digest[:16]}")

    def stop_turn(self):
        self.pending_task = ""
        if self.busy and self.serve is not None and self.turn_id is not None:
            self.serve.cancel(self.turn_id)
            self._dismiss_approvals()
            self._notice("已请求停止…")
        self._refresh_status()

    def abort_all(self):
        """Best-effort stop; no confirmation so it remains usable in a hurry."""
        client = self.serve
        if client is None:
            self._notice("服务未启动，无法发送急停")
            return
        if self.turn_id is not None:
            client.cancel(self.turn_id)
        self._dismiss_approvals()
        self.pending_task = ""
        self._deferred_reload = False
        if self._editor_run is not None:
            self.editor.stop()
        if self._loading_robot is not None:
            client.cancel(self._loading_robot)
        self._notice("已发送急停请求…")
        generation = self.generation
        try:
            _, future = client.start_request("abort", {})
        except RpcError as exc:
            self._notice(f"急停失败：{exc}")
            return
        self._background(lambda: future.result(), lambda value, error: self._abort_done(generation, value, error))

    def _abort_done(self, generation, result, error):
        if generation != self.generation or self._stopping:
            return
        if error is not None:
            self._notice(f"急停失败：{error}", seconds=12)
            return
        result = result or {}
        if result.get("ok") is False:
            self._notice("急停请求失败：" + str((result.get("error") or {}).get("message", "未知错误")), seconds=12)
        elif result.get("aborted") is False:
            self._notice("没有活动硬件会话；当前对话已停止", seconds=8)
        else:
            failures = len(result.get("safe_failures") or [])
            suffix = f"（{failures} 个 safe() 失败）" if failures else ""
            self._notice("急停完成，硬件会话已释放" + suffix, seconds=12)
        self._robot_active = False
        self._sync_weather_enabled()
        self.refresh_context(reload_robot=False)

    def new_conversation(self):
        if self._stopping:
            return
        if self.busy:
            self._notice("先停止当前这一轮")
            return
        if self.serve is None:
            self._start_server()
            return
        generation = self.generation
        params = ({"clearHistory": True, "role": self.cfg.role} if self.cfg.role else {})
        try:
            _, future = self.serve.start_request("agent.reset", params)
        except RpcError as exc:
            self._on_reset(generation, exc)
            return
        self._background(lambda: future.result(), lambda _value, error: self._on_reset(generation, error))

    def _on_reset(self, generation, error):
        if generation != self.generation or self._stopping:
            return
        note = "[新对话，机器人保持运行]" if self._robot_active else "[新对话，硬件已释放]"
        self._chat_line(f"重置失败：{error}" if error else note, "error" if error else "system")

    def retry_task(self):
        if self.busy:
            self._notice("上一轮还在执行，先停止或等待完成")
            return
        task = self.last_task.strip()
        if not task:
            return
        self.task_box.setPlainText(task)
        self.send_task()

    def _update_retry_buttons(self):
        enabled = bool(self.last_task) and not self.busy and not self._stopping and not self._dnfs_blocked()
        self.composer_retry.setEnabled(enabled)

    def clear_chat(self):
        if not self.chat.toPlainText().strip():
            return
        if not self._message("清空对话", "清空窗口中的对话记录？磁盘上的会话转录不受影响。", confirm=True):
            return
        self.chat.clear()
        self.at_line_start = True
        self.turn_text = 0
        self._assistant_start = None
        self._assistant_markdown = ""
        self._notice("对话已清空")

    def copy_chat(self):
        text = self.chat.toPlainText().strip()
        if text:
            QApplication.clipboard().setText(text)
            self._notice("对话已复制到剪贴板")

    def open_mcp(self):
        if self._stopping:
            return
        self._sync_config()
        workspace = self.cfg.workspace or default_workspace()
        path = self._mcp_root()
        dialog = McpConfigDialog(self, path, base_dir=Path(path).parent if self.cfg.role else workspace)
        if self._exec_dialog(dialog) == QDialog.DialogCode.Accepted and dialog.saved_path:
            if not self.cfg.role:
                self.cfg.mcp_config = dialog.saved_path
            self._sync_role_paths()
            self._save()
            self._notice("MCP 配置已保存")

    def open_sessions(self):
        if self._stopping:
            return
        self._exec_dialog(SessionsDialog(self))

    def open_doctor(self):
        if self._stopping:
            return
        self._exec_dialog(DoctorDialog(self))

    def open_console(self):
        if self._stopping:
            return
        if self._dnfs_blocked():
            self._notice("dnfs 资源尚未就绪，暂不能执行命令")
            return
        self._sync_config()
        workspace = self.cfg.workspace or default_workspace()
        dialog = CommandDialog(
            self, python=resolve_python(workspace, self.cfg.python), cwd=workspace,
            robot=self._robot_path(), module_paths=self._module_paths(),
            camera_src_dir=_absolute(self.cfg.camera_src_dir, workspace),
            scripts_dir=self._scripts_root(), timeout=self.cfg.timeout,
            confirm=lambda title, text: self._message(title, text, confirm=True))
        self._exec_dialog(dialog)

    def open_about(self):
        if not self._stopping:
            self._exec_dialog(AboutDialog(self))

    def open_docs(self):
        path = source_root() / "docs" / "README.md"
        if path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            QDesktopServices.openUrl(QUrl("https://github.com/gopsc/mybot/tree/gui-mybot/docs"))

    def open_sessions_folder(self):
        root = session_root()
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._notice(f"无法创建会话目录：{exc}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def on_permission_toggle(self):
        if self._in_permission:
            return
        self._in_permission = True
        try:
            file_tools = self.file_tools_toggle.isChecked()
            self.file_writes_toggle.setEnabled(file_tools)
            self.shell_tools_toggle.setEnabled(file_tools)
            if not file_tools:
                self.file_writes_toggle.setChecked(False)
                self.shell_tools_toggle.setChecked(False)
            shell = self.shell_tools_toggle.isChecked()
            self.shell_grant_toggle.setEnabled(shell)
            if not shell:
                self.shell_grant_toggle.setChecked(False)
            web = self.web_tools_toggle.isChecked()
            self.web_grant_toggle.setEnabled(web)
            if not web:
                self.web_grant_toggle.setChecked(False)
            has_mcp = (Path(self._mcp_root()).is_file() if self.cfg.role
                       else bool(self.context_entries["mcp_config"].text().strip()))
            self.mcp_tools_toggle.setEnabled(has_mcp)
            if not has_mcp:
                self.mcp_tools_toggle.setChecked(False)
        finally:
            self._in_permission = False
        self._refresh_status()

    def _hardware_access_changed(self, checked):
        if self._gui_load:
            if not checked and self.busy:
                self.abort_all()
            else:
                self._load_structure()

    def _confirm_hardware(self):
        return self._message(
            "确认硬件权限",
            "即将以 --allow-hardware 运行：会打开物理设备，激活本身就可能写硬件。\n\n"
            "只对已审阅的可信结构文件与驱动授权。", confirm=True)

    def _confirm_grant(self, kind):
        messages = {
            "file_writes": ("允许文件写入", "模型可以创建或修改工作区文件（含脚本/驱动），仍会逐次弹出审批。"),
            "shell": ("允许 Shell 自动批准",
                      "Shell 使用设置中的沙箱后端；工作区牢笼不是 OS 边界。\n"
                      "只对当前启动授权，关闭窗口即失效。"),
            "web": ("允许联网自动批准",
                    "模型可以抓取 HTTPS 页面并查询已配置的 SearXNG；私网/回环地址会被拒绝。\n"
                    "只对当前启动授权，关闭窗口即失效。"),
            "mcp": ("允许 MCP 工具自动批准",
                    "外部 MCP 服务以宿主用户权限运行，不是沙箱；其输出是不可信数据。\n"
                    "只对当前启动授权，关闭窗口即失效。"),
        }
        title, text = messages[kind]
        return self._message(title, text, confirm=True)

    def _ask_tool(self, params):
        tool = str(params.get("tool") or "?")
        try:
            arguments = json.dumps(params.get("arguments"), indent=2, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            arguments = repr(params.get("arguments"))
        is_prompt = tool == "prompt:update_prompt"
        # Prompt diffs and skill documents can exceed the ordinary small-tool
        # bound. Never truncate approval content; oversized requests are denied.
        limit = 2 * 1024 * 1024 if is_prompt else (512 * 1024 if tool == "create_skill" else MAX_DIALOG_ARGS)
        if len(arguments) > limit:
            self._message("拒绝：参数过长", f"工具 {tool} 的参数超过 {limit} 字符，无法完整审阅，已拒绝。")
            self._chat_line(f"{tool} 已拒绝（参数过长）", "toolerr")
            return False
        diff = None
        if is_prompt:
            try:
                data = params.get("arguments") or {}
                diff = data.get("diff")
                if not isinstance(diff, str):
                    from difflib import unified_diff
                    library, _node = self._prompt_library()
                    library.ensure_home()
                    before = library.read(data["layer"])
                    diff = "".join(unified_diff(
                        before["content"].splitlines(keepends=True),
                        data["content"].splitlines(keepends=True),
                        fromfile=before["file"], tofile=before["file"] + " (proposed)"))
            except Exception:
                self._message("拒绝：缺少完整差异", "无法生成提示词变更的完整 diff，已拒绝；请重新发起请求。")
                return False
        dialog = ToolDialog(self, tool, arguments, diff=diff)
        approved = self._exec_dialog(dialog) == QDialog.DialogCode.Accepted
        self._chat_line(f"{tool} {'已批准' if approved else '已拒绝'}", "tool")
        return approved

    def refresh_context(self, _checked=False, *, reload_robot=True):
        self._sync_config()
        self._hardware_timer.stop()
        self._load_role_list()
        self._load_robot_list()
        if self._gui_load and reload_robot:
            self._load_structure()
        else:
            self._refresh_hardware()
        self.sync_editor()

    def _refresh_hardware(self):
        if self._stopping:
            return
        self._hardware_generation += 1
        generation = self._hardware_generation
        robot = self._robot_path()
        dnfs = self._is_dnfs()
        self.hardware_tree.clear()
        self.hardware_note.setText("正在读取 dnfs 缓存…" if dnfs else "读取中…")
        if not robot or (not dnfs and not Path(robot).is_file()):
            self.hardware_note.setText("未配置 dnfs 机器人" if dnfs else "未选择结构文件")
            return
        workspace = self.cfg.workspace or default_workspace()
        python = resolve_python(workspace, self.cfg.python)
        try:
            args = cli_args("hardware", robot=robot,
                            module_paths=() if dnfs else self._module_paths(),
                            camera_src_dir=_absolute(self.cfg.camera_src_dir, workspace),
                            source=self.cfg.source, dnfs_config=_absolute(self.cfg.dnfs_config, workspace),
                            dnfs_robot=self.cfg.dnfs_robot)
        except ValueError as exc:
            self.hardware_note.setText(str(exc))
            return

        def work():
            call = CliCall(python, args, workspace, on_stderr=lambda line: self.post(lambda: self._log(line)))
            with self._lifecycle_lock:
                self._hardware_calls.add(call)
                stopping = self._stopping
            try:
                if stopping:
                    call.kill()
                return call.wait()
            finally:
                with self._lifecycle_lock:
                    self._hardware_calls.discard(call)

        def done(result, error):
            if self._stopping or generation != self._hardware_generation:
                return
            if error is not None:
                if dnfs:
                    self._show_dnfs_loading()
                self.hardware_note.setText(f"读取失败：{error}")
                return
            payload = result.json or {}
            if not payload.get("ok"):
                message = ((payload.get("error") or {}).get("message")
                           or _last_line(result.stderr)
                           or "未知错误")
                if dnfs:
                    self._show_dnfs_loading()
                self.hardware_note.setText(f"读取失败：{message}")
                return
            if dnfs:
                self._show_dnfs_loading()
            items = payload.get("hardware") or []
            for item in items:
                QTreeWidgetItem(self.hardware_tree, [str(item.get("name", "")), str(item.get("type", "")),
                                                    _brief(item.get("metadata"), 80)])
            self.hardware_note.setText(f"{len(items)} 个硬件（结构预览，非实时状态）"
                                       + (" · 来自本地 dnfs 缓存" if dnfs else ""))

        self._background(work, done, lifecycle=True)

    @staticmethod
    def _names(text):
        names = []
        for item in str(text).replace("，", ",").split(","):
            name = item.strip()
            if name and name.isidentifier() and name not in names:
                names.append(name)
        return names

    def open_settings(self):
        if self._stopping:
            return
        self._sync_config()
        dialog = SettingsDialog(self, self.cfg, self.cfg.workspace or default_workspace(), str(self.config_path))
        if self._exec_dialog(dialog) != QDialog.DialogCode.Accepted or self._stopping:
            return
        before = (self.cfg.workspace, self.cfg.python, self.cfg.session_log)
        def device_settings():
            return (self._robot_path(), self.cfg.source, self.cfg.dnfs_config, self._module_paths(),
                    self._scripts_root(), self.cfg.camera_src_dir, self.cfg.vars)
        previous_devices = device_settings()
        for name, value in dialog.values.items():
            setattr(self.cfg, name, value)
        self.cfg.task = ""
        self._sync_controls()
        saved = self._save()
        self._refresh_model_label()
        self._load_robot_list()
        self.sync_editor()
        if before != (self.cfg.workspace, self.cfg.python, self.cfg.session_log):
            self._restart_server()
        elif self._gui_load:
            if previous_devices != device_settings():
                self._load_structure()
        else:
            self._refresh_hardware()
        self._notice("设置已保存" if saved else "设置已应用，但配置文件写入失败（见日志）")

    def _save(self):
        self._sync_config()
        try:
            self.cfg.store(self.config_path)
        except (OSError, UserConfigError) as exc:
            reason = f"设置保存失败（{self.config_path}）：{exc}"
            print(f"pymybot gui: {reason}", file=sys.stderr)
            self._log(f"[gui] {reason}\n")
            self._notice("配置写入失败，详见日志")
            return False
        self._log(f"[gui] 设置已写入 {self.config_path}\n")
        return True

    def _refresh_status(self):
        self.status_state.setText(f"服务：{self.serve_state}")
        agent = "智能体：可用" if self.agent_available else "智能体：不可用"
        if self.agent_available and self.mcp_available:
            agent += " · MCP：可用"
        self.status_agent.setText(agent)
        flags = []
        if self.hardware_toggle.isChecked():
            flags.append("允许硬件")
        if self.actions_toggle.isChecked():
            flags.append("自动批准动作")
        if self.file_tools_toggle.isChecked():
            flags.append("文件")
        if self.shell_tools_toggle.isChecked():
            flags.append("Shell")
        if self.mcp_tools_toggle.isChecked():
            flags.append("MCP")
        busy = "执行中…" if self.busy else "空闲"
        self.status_busy.setText(busy + ("（" + "、".join(flags) + "）" if flags else ""))
        self.send_button.setEnabled(not self.busy and not self._dnfs_blocked())
        self.stop_button.setEnabled(self.busy or bool(self.pending_task))
        self.abort_button.setEnabled(self.serve is not None)
        self._update_retry_buttons()

    def _set_busy(self, busy):
        self.busy = busy
        self.new_button.setEnabled(not busy)
        self.role_box.setEnabled(not busy)
        self.create_role_button.setEnabled(not busy)
        self.busy_progress.setVisible(busy)
        self._refresh_status()

    def shutdown(self):
        with self._lifecycle_lock:
            if self._stopping:
                return
            self._stopping = True
            self.stop_background_music()
            self._sync_weather_enabled()
            self.editor.stop()
            clients = [client for client, event in self._clients.items() if event is None]
            if self.serve is not None and self.serve not in self._clients:
                clients.append(self.serve)
            calls = list(self._hardware_calls)
        self.generation += 1
        self._restart_pending = False
        self.pending_task = ""
        self.serve = None
        self._start_timer.stop()
        self._notice_timer.stop()
        self._pump_timer.stop()
        self.bindings.shutdown()
        self.udp_preview.shutdown()
        for dialog in tuple(self._dialogs):
            dialog.reject()
        for call in calls:
            call.kill()
        for client in clients:
            self._background(lambda c=client: self._stop_client(c), lifecycle=True)
        self._save()
        while not self.queue.empty():
            try:
                self.queue.get_nowait()
            except queue.Empty:
                break

    def wait_for_shutdown(self, timeout=5):
        deadline = time.monotonic() + timeout
        with self._lifecycle_lock:
            workers = list(self._lifecycle_workers)
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))

    def closeEvent(self, event):
        if not self._stopping and not self.editor.maybe_save():
            event.ignore()
            return
        if not self._stopping and self.busy and not self._message(
                "退出", "本轮仍在执行：退出会取消它，且已派发的动作不会回滚。继续？", confirm=True):
            event.ignore()
            return
        self.shutdown()
        event.accept()
        self.closed.emit()


class ToolDialog(QDialog):
    """Native modal approval; reject, Escape and window close all deny."""

    def __init__(self, parent, tool, arguments, *, diff=None):
        super().__init__(parent)
        _apply_theme(self)
        self.setWindowTitle("智能体请求调用工具")
        self.setModal(True)
        self.resize(620, 400)
        self.setMinimumSize(520, 320)
        layout = QVBoxLayout(self)
        layout.addWidget(_label(f"工具：{tool}"))
        layout.addWidget(_label("下面是模型给出的完整参数；批准后本次调用立即执行。", secondary=True))
        self.arguments = QPlainTextEdit()
        self.arguments.setReadOnly(True)
        self.arguments.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.arguments.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.arguments.setPlainText(arguments)
        layout.addWidget(self.arguments, 1)
        if tool == "prompt:update_prompt":
            self.resize(820, 680)
            self.warning = _label(
                "警告：prompt:update_prompt 将持久修改提示词，影响后续模型行为。\n"
                "请审阅完整差异；本次批准不授予未来自动修改权限。内容仅在此审批窗口显示。")
            layout.addWidget(self.warning)
            self.diff = QPlainTextEdit()
            self.diff.setReadOnly(True)
            self.diff.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            self.diff.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            self.diff.setPlainText(diff if diff else "（无文本差异）")
            layout.addWidget(self.diff, 2)
        row = QHBoxLayout()
        row.addStretch()
        self.approve_button = _button("批准并执行", self.accept)
        self.deny_button = _button("拒绝", self.reject)
        self.approve_button.setAutoDefault(False)
        self.deny_button.setDefault(True)
        row.addWidget(self.approve_button)
        row.addWidget(self.deny_button)
        layout.addLayout(row)
        self.deny_button.setFocus()


class SettingsDialog(QDialog):
    """Tabbed operator settings covering every agent/backend switch."""

    def __init__(self, parent, cfg: GuiConfig, workspace, config_path=""):
        super().__init__(parent)
        _apply_theme(self)
        self.setWindowTitle("设置")
        self.setModal(True)
        available = self.screen().availableGeometry()
        self.resize(min(760, available.width() - 32), min(540, available.height() - 48))
        self.values = None
        self.entries = {}
        self._cfg = cfg
        self._workspace = workspace
        layout = QVBoxLayout(self)
        self.tabs = tabs = QTabWidget()
        layout.addWidget(tabs, 1)

        def add_page(page, title):
            scroll = QScrollArea()
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            tabs.addTab(scroll, title)
            return scroll

        general = QWidget()
        general_form = QFormLayout(general)
        self._field(general_form, cfg, "workspace", "工作区", browse=True)
        self._field(general_form, cfg, "python", "Python 解释器")
        self._field(general_form, cfg, "scripts_dir", "脚本根目录", browse=True)
        self._field(general_form, cfg, "skills_dir", "技能目录", browse=True)
        self._field(general_form, cfg, "camera_src_dir", "图片源目录", browse=True)
        self._field(general_form, cfg, "module_paths", "模块路径（每行一个）", kind="lines")
        self._field(general_form, cfg, "read_vars", "读取变量（逗号分隔）")
        self._field(general_form, cfg, "camera_vars", "相机变量（逗号分隔）")
        add_page(general, "通用")

        model = QWidget()
        model_form = QFormLayout(model)
        self._field(model_form, cfg, "model", "模型（provider:model）")
        self._field(model_form, cfg, "base_url", "端点 Base URL")
        self._field(model_form, cfg, "api_key_env", "API Key 环境变量名")
        self.timeout = _spin(cfg.timeout, 3600, fractional=True)
        self.requests = _spin(cfg.max_requests, 100)
        self.tools = _spin(cfg.max_tool_calls, 1000)
        self.history_turns = _spin(cfg.history_turns, 20)
        self.history_bytes = _spin(max(1, cfg.max_history_bytes // 1024), 65536)
        self.max_context_enabled = QCheckBox("限制模型上下文窗口")
        self.max_context_enabled.setChecked(cfg.max_context_tokens is not None)
        self.max_context_tokens = _spin(cfg.max_context_tokens or 32768, 2 * 1024 * 1024)
        self.max_context_tokens.setMinimum(1024)
        self.context_reserve_tokens = _spin(cfg.context_reserve_tokens, 64 * 1024)
        self.context_reserve_tokens.setMinimum(0)
        self.max_context_tokens.setEnabled(self.max_context_enabled.isChecked())
        self.context_reserve_tokens.setEnabled(self.max_context_enabled.isChecked())
        self.max_context_enabled.toggled.connect(self.max_context_tokens.setEnabled)
        self.max_context_enabled.toggled.connect(self.context_reserve_tokens.setEnabled)
        self.summarize_context = QCheckBox("超预算时摘要压缩上下文（provider-agnostic）")
        self.summarize_context.setChecked(bool(cfg.context_summarize))
        self.summary_target_tokens = _spin(cfg.summary_target_tokens, 4096)
        self.summary_target_tokens.setMinimum(128)
        self.summary_keep_recent_turns = _spin(cfg.summary_keep_recent_turns, 10)
        self.summary_keep_recent_turns.setMinimum(0)
        self.max_context_enabled.toggled.connect(self._update_summary_enabled)
        self.summarize_context.toggled.connect(self._update_summary_enabled)
        for label, widget in (("超时（秒）", self.timeout), ("请求预算", self.requests),
                              ("工具预算", self.tools), ("历史轮数", self.history_turns),
                              ("历史上限（KiB）", self.history_bytes),
                              ("最大上下文（tokens）", self.max_context_tokens),
                              ("上下文预留（tokens）", self.context_reserve_tokens)):
            model_form.addRow(label, widget)
        model_form.addRow("", self.max_context_enabled)
        model_form.addRow(self.summarize_context)
        model_form.addRow("摘要目标（tokens）", self.summary_target_tokens)
        model_form.addRow("摘要保留近期轮数", self.summary_keep_recent_turns)
        self.context_enabled = QCheckBox("注入工程上下文（工作区/结构/脚本清单）")
        self.context_enabled.setChecked(bool(cfg.context_bytes))
        self.context_kib = _spin(max(1, cfg.context_bytes // 1024), 64)
        self.context_enabled.toggled.connect(self.context_kib.setEnabled)
        self.context_kib.setEnabled(self.context_enabled.isChecked())
        context_row = QHBoxLayout()
        context_row.addWidget(self.context_enabled, 1)
        context_row.addWidget(self.context_kib)
        context_row.addWidget(_label("KiB"))
        model_form.addRow("工程上下文", context_row)
        self.intent_box = QComboBox()
        for value, label in INTENT_CHOICES:
            self.intent_box.addItem(label, value)
        index = self.intent_box.findData(cfg.intent_mode)
        self.intent_box.setCurrentIndex(max(0, index))
        model_form.addRow("意图路由", self.intent_box)
        self.sandbox_box = QComboBox()
        for value, label in SANDBOX_CHOICES:
            self.sandbox_box.addItem(label, value)
        sandbox_index = self.sandbox_box.findData(cfg.sandbox_mode)
        self.sandbox_box.setCurrentIndex(max(0, sandbox_index))
        model_form.addRow("Shell 沙箱", self.sandbox_box)
        self.session_log = QCheckBox("保存会话转录（.mybot/sessions）")
        self.session_log.setChecked(bool(cfg.session_log))
        model_form.addRow(self.session_log)
        model_form.addRow(_label("密钥只读取环境变量，窗口不保存也不显示它。", secondary=True))
        add_page(model, "模型与预算")

        permissions = QWidget()
        permission_form = QFormLayout(permissions)
        self.file_tools = QCheckBox("启用文件工具（工作区只读）")
        self.file_writes = QCheckBox("允许文件写入（逐次确认）")
        self.shell_tools = QCheckBox("启用 Shell 工具（沙箱可配置）")
        self.shell_grant = QCheckBox("自动批准 Shell")
        self.web_tools = QCheckBox("启用联网工具（抓取/搜索）")
        self.web_grant = QCheckBox("自动批准联网请求")
        self.mcp_grant = QCheckBox("自动批准 MCP 工具")
        for toggle, value in ((self.file_tools, cfg.enable_file_tools),
                              (self.file_writes, cfg.allow_file_writes),
                              (self.shell_tools, cfg.enable_shell),
                              (self.shell_grant, cfg.allow_shell),
                              (self.web_tools, cfg.enable_web),
                              (self.web_grant, cfg.allow_web),
                              (self.mcp_grant, cfg.allow_mcp_tools)):
            toggle.setChecked(bool(value))
            toggle.toggled.connect(self._permissions_changed)
            permission_form.addRow(toggle)
        permission_form.addRow(_label(
            "Shell 使用设置中的沙箱后端（bubblewrap 或工作区牢笼）；MCP 仍是宿主用户权限进程。\n"
            "自动批准只在本次启动有效；文件写入、Shell 和 MCP 自动批准在首次发送时仍会弹窗确认。", secondary=True))
        add_page(permissions, "权限")

        advanced = QWidget()
        advanced_form = QFormLayout(advanced)
        self._field(advanced_form, cfg, "mcp_config", "MCP 配置（mcpServers JSON）", browse_file=True)
        self._field(advanced_form, cfg, "prompt_file", "可选操作者指导文件（OPERATOR，≤8 KiB）",
                    browse_file=True, caption="选择操作者指导文件",
                    file_filter="Markdown/文本 (*.md *.txt);;所有文件 (*)")
        self._field(advanced_form, cfg, "search_endpoint", "SearXNG 搜索端点（留空仅抓取）")
        self.debug_tool_errors = QCheckBox("工具错误回执附带驱动原因（可能暴露驱动文本）")
        self.debug_tool_errors.setChecked(bool(cfg.debug_tool_errors))
        advanced_form.addRow(self.debug_tool_errors)
        self._field(advanced_form, cfg, "vars", "变量覆盖（NAME=VALUE，每行一个，仅本次运行）", kind="lines")
        advanced_form.addRow(_label(f"配置文件：{config_path or '（默认位置）'}", secondary=True))
        add_page(advanced, "高级 / MCP")

        self.prompts = PromptPanel(
            self, auto_stats=cfg.auto_stats,
            home=role_path(cfg.role) / "prompts" if cfg.role else None,
            operator_path=lambda: _absolute(self.entries["prompt_file"].text(),
                                            self.entries["workspace"].text() or self._workspace),
            dnfs_node=self._prompt_node,
            # The dnfs manifest is auto-discovered (or the one named in the
            # settings this dialog was opened with); it is not a field here.
            dnfs_config=lambda: _dnfs_config_for_read(cfg, self._workspace),
            dnfs_robot=lambda: cfg.dnfs_robot,
            timeout=cfg.timeout)
        prompts_page = add_page(self.prompts, "提示词")
        tabs.currentChanged.connect(
            lambda _index: self.prompts.ensure_loaded() if tabs.currentWidget() is prompts_page else None)

        layout.addWidget(_label("运行时权限以左侧栏为准；这里保存偏好与预算。", secondary=True))
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setProperty("role", "primary")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._permissions_changed()
        self._update_summary_enabled()

    def _prompt_node(self):
        """dnfs prompt nodes for the settings panel, from the robot's entry.

        dnfs.toml is the only place prompts are named. Offering a field here as
        well meant two sources for one fact, and the field silently won.
        """
        robot = (self._cfg.dnfs_robot or "").strip()
        if not robot:
            return ""
        try:
            from ..source import load_dnfs_config
            config_path = _dnfs_config_for_read(self._cfg, self._workspace)
            spec = load_dnfs_config(config_path).robots.get(robot)
            if spec is None or not spec.prompts:
                return ""
            nodes = _prompt_nodes(spec.prompts)
            return "\n".join(nodes)
        except Exception:
            return ""

    def _field(self, form, cfg, name, label, *, kind="text", browse=False, browse_file=False,
               caption="选择 MCP 配置", file_filter="JSON (*.json)"):
        value = getattr(cfg, name)
        if kind == "lines" and name == "module_paths":
            widget = QPlainTextEdit("\n".join(value))
            widget.setMaximumHeight(85)
        elif kind == "lines":
            widget = QPlainTextEdit("\n".join(f"{key}={text}" for key, text in value.items()))
            widget.setMaximumHeight(85)
        else:
            widget = QLineEdit(",".join(value) if isinstance(value, list) else str(value or ""))
        self.entries[name] = widget
        if browse:
            row = QHBoxLayout()
            row.addWidget(widget)
            row.addWidget(_button("…", lambda checked=False, w=widget: self._browse(w)))
            form.addRow(label, row)
        elif browse_file:
            row = QHBoxLayout()
            row.addWidget(widget)
            row.addWidget(_button("…", lambda checked=False, w=widget: self._browse_file(
                w, caption, file_filter)))
            form.addRow(label, row)
        else:
            form.addRow(label, widget)

    def _browse(self, widget):
        chosen = QFileDialog.getExistingDirectory(self, "选择目录", self._workspace)
        if chosen:
            widget.setText(chosen)

    def _browse_file(self, widget, caption="选择 MCP 配置", file_filter="JSON (*.json)"):
        chosen, _ = QFileDialog.getOpenFileName(self, caption, self._workspace, file_filter)
        if chosen:
            widget.setText(chosen)

    def _update_summary_enabled(self):
        enabled = self.max_context_enabled.isChecked()
        self.summarize_context.setEnabled(enabled)
        if not enabled:
            self.summarize_context.setChecked(False)
        active = enabled and self.summarize_context.isChecked()
        self.summary_target_tokens.setEnabled(active)
        self.summary_keep_recent_turns.setEnabled(active)

    def _permissions_changed(self):
        files = self.file_tools.isChecked()
        self.file_writes.setEnabled(files)
        self.shell_tools.setEnabled(files)
        if not files:
            self.file_writes.setChecked(False)
            self.shell_tools.setChecked(False)
        shell = self.shell_tools.isChecked()
        self.shell_grant.setEnabled(shell)
        if not shell:
            self.shell_grant.setChecked(False)
        web = self.web_tools.isChecked()
        self.web_grant.setEnabled(web)
        if not web:
            self.web_grant.setChecked(False)
        entry = self.entries.get("mcp_config")
        has_mcp = bool(entry is not None and entry.text().strip())
        self.mcp_grant.setEnabled(has_mcp)
        if not has_mcp:
            self.mcp_grant.setChecked(False)

    def _save(self):
        mcp_config = self.entries["mcp_config"].text().strip()
        if self.file_writes.isChecked() and not self.file_tools.isChecked():
            self._message("需要文件工具", "允许文件写入前，先启用文件工具。")
            return
        if self.mcp_grant.isChecked() and not mcp_config:
            self._message("需要 MCP 配置", "自动批准 MCP 工具前，先选择 mcpServers JSON 配置文件。")
            return
        if self.shell_grant.isChecked() and not self.shell_tools.isChecked():
            self._message("需要 Shell 工具", "自动批准 Shell 前，先启用 Shell 工具。")
            return
        if self.prompts.editor.document().isModified() and not self.prompts.save():
            return
        values = {}
        for name, widget in self.entries.items():
            if name == "module_paths":
                values[name] = [line.strip() for line in widget.toPlainText().splitlines() if line.strip()]
            elif name == "vars":
                values[name] = _parse_bindings(widget.toPlainText())
            elif name in {"read_vars", "camera_vars"}:
                values[name] = App._names(widget.text())
            else:
                values[name] = widget.text().strip()
        values.update(timeout=self.timeout.value(), max_requests=self.requests.value(),
                      max_tool_calls=self.tools.value(), history_turns=self.history_turns.value(),
                      max_history_bytes=max(64, self.history_bytes.value()) * 1024,
                      max_context_tokens=(self.max_context_tokens.value()
                                          if self.max_context_enabled.isChecked() else None),
                      context_reserve_tokens=self.context_reserve_tokens.value(),
                      context_summarize=(self.summarize_context.isChecked()
                                         if self.max_context_enabled.isChecked() else False),
                      summary_target_tokens=self.summary_target_tokens.value(),
                      summary_keep_recent_turns=self.summary_keep_recent_turns.value(),
                      context_bytes=(max(1, self.context_kib.value()) * 1024
                                     if self.context_enabled.isChecked() else 0),
                      intent_mode=self.intent_box.currentData(),
                      sandbox_mode=self.sandbox_box.currentData(),
                      session_log=self.session_log.isChecked(),
                      auto_stats=self.prompts.auto_stats.isChecked(),
                      enable_file_tools=self.file_tools.isChecked(),
                      enable_shell=self.shell_tools.isChecked(),
                      debug_tool_errors=self.debug_tool_errors.isChecked(),
                      enable_web=self.web_tools.isChecked(),
                      allow_file_writes=self.file_writes.isChecked(),
                      allow_shell=self.shell_grant.isChecked(),
                      allow_web=self.web_grant.isChecked(),
                      allow_mcp_tools=self.mcp_grant.isChecked())
        self.values = values
        self.accept()

    def _message(self, title, text):
        QMessageBox.warning(self, title, text)


def _check_display():
    platform = os.environ.get("QT_QPA_PLATFORM", "").split(":", 1)[0].lower()
    if (sys.platform.startswith("linux") and not os.environ.get("DISPLAY")
            and not os.environ.get("WAYLAND_DISPLAY") and platform not in {"offscreen", "minimal"}):
        raise GuiUnavailable(
            "No graphical display: set DISPLAY/WAYLAND_DISPLAY, use --no-gui, "
            "or explicitly set QT_QPA_PLATFORM=offscreen for headless testing.")


def _splash_enabled(args):
    if getattr(args, "no_splash", False):
        return False
    value = os.environ.get("MYBOT_GUI_SPLASH", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def _startup_status(window):
    if window is None:
        return "等待进入游戏", "按 Enter 进入游戏；进入后才会启动模拟器与界面"
    state = window.serve_state
    if window.agent_available:
        state += " · 智能体就绪"
    if window.mcp_available:
        state += " · MCP 就绪"
    deferred = (getattr(window, "_deferred_start", False)
                and not getattr(window, "_game_started", True))
    ready = getattr(window, "_startup_ready", False)
    if deferred and not ready:
        hint = "正在加载资源，加载完成后按 Enter 进入游戏"
    elif deferred and getattr(window, "_robot_loaded", False):
        hint = "加载完成；按 Enter 进入游戏"
    elif deferred:
        hint = "加载未完成；按 Enter 进入后在设置中检查"
    elif window.serve is not None:
        hint = "服务已就绪；按 Enter 进入游戏"
    elif window.starting or window._restart_pending:
        hint = "正在启动服务；先按 Enter 进入后会在后台继续加载"
    else:
        hint = "服务尚未就绪；按 Enter 进入后可在设置中检查解释器"
    return f"初始化：{state}", hint


def _fade_in(window):
    window.setWindowOpacity(0.0)
    window.show()
    window.raise_()
    window.activateWindow()
    animation = QPropertyAnimation(window, b"windowOpacity", window)
    animation.setDuration(280)
    animation.setStartValue(0.0)
    animation.setEndValue(1.0)
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.finished.connect(lambda: window.setWindowOpacity(1.0))
    window._entry_animation = animation
    animation.start()


def run_gui(args):
    _check_display()
    path = Path(getattr(args, "config_path", "") or user_config_path())
    config = merge_args(GuiConfig.load(path), args).sanitized()
    if config.dnfs_config:
        from ..source import resolve_config_path
        configured = _absolute(config.dnfs_config, config.workspace or default_workspace())
        config.dnfs_config = str(resolve_config_path(configured))
    world = getattr(args, "world", None)
    if world and (config.source != "filesystem" or not config.robot):
        raise GuiUnavailable("--world requires a local robot; use --source filesystem --robot FILE")
    application = QApplication.instance()
    owns_application = application is None
    if owns_application:
        application = QApplication([sys.argv[0]])
    splash_enabled = _splash_enabled(args)
    defer_start = splash_enabled

    def make_window():
        kwargs = {"defer_start": defer_start}
        if world:
            kwargs["world"] = world
        return App(config, path, **kwargs)

    window = make_window()
    if getattr(args, "send_task", False) and (config.task or "").strip():
        window.pending_task = config.task.strip()
    loop = application if owns_application else QEventLoop()
    window.closed.connect(loop.quit)
    application.aboutToQuit.connect(window.shutdown)
    splash = None
    if splash_enabled:
        splash = SplashScreen(lambda: _startup_status(window),
                              can_enter=window.ready_to_enter)
        splash.setWindowModality(Qt.WindowModality.ApplicationModal)
        screen = application.primaryScreen()
        if screen is not None:
            splash.move(screen.availableGeometry().center() - splash.rect().center())

        def enter():
            if not window.ready_to_enter():
                return
            window.start_game()
            splash.fade_out(lambda: _fade_in(window))

        splash.entered.connect(enter)
        splash.cancelled.connect(lambda: (window.shutdown(), loop.quit()))
        splash.show()
    else:
        window.show()
    try:
        loop.exec()
    finally:
        if splash is not None:
            splash.close()
        window.shutdown()
        window.close()
        window.wait_for_shutdown()
        try:
            application.aboutToQuit.disconnect(window.shutdown)
        except (RuntimeError, TypeError):
            pass
        window.deleteLater()
    return {"closed": True}
