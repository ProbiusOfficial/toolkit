#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PyRevKit GUI
- 支持文件/文件夹选择与拖放
- PyInstaller exe 处理后可预览入口点 + 自动解析的依赖模块
- 源码 / 反汇编 / 字符串 / 摘要 多标签预览
"""

from __future__ import annotations

import os
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# 可选依赖：ttkbootstrap / tkinterdnd2
# ---------------------------------------------------------------------------

USE_BOOTSTRAP = False
USE_DND = False
DND_FILES = None
TkinterDnD = None

try:
    import ttkbootstrap as ttk
    from ttkbootstrap.constants import *

    try:
        from ttkbootstrap.scrolled import ScrolledText
    except ImportError:
        try:
            from ttkbootstrap.widgets.scrolled import ScrolledText
        except ImportError:
            from tkinter.scrolledtext import ScrolledText
    USE_BOOTSTRAP = True
except ImportError:
    import tkinter.ttk as ttk
    from tkinter.constants import *
    from tkinter.scrolledtext import ScrolledText

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    USE_DND = True
except ImportError:
    pass

from pyrevkit_core import check_environment, detect_file, format_environment, process_file


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _bootstyle(name: str = "") -> dict:
    """仅在 ttkbootstrap 下传递 bootstyle 参数。"""
    return {"bootstyle": name} if USE_BOOTSTRAP and name else {}


def parse_drop_paths(data) -> List[str]:
    """
    解析 tkinterdnd2 / Windows 拖放路径列表。
    支持：
      - Tcl 列表：{C:/path with space/a.exe} C:\\no_space.pyc
      - 纯路径字符串
      - 已是 list/tuple 的情况
    """
    if data is None:
        return []
    if isinstance(data, (list, tuple)):
        return [str(x).strip().strip('"') for x in data if str(x).strip()]

    text = str(data).strip()
    if not text:
        return []

    # 优先用 Tcl 列表解析（tkinterdnd2 在 Windows 上常用此格式）
    try:
        import tkinter as _tk

        root = _tk._default_root
        if root is not None:
            parts = root.tk.splitlist(text)
            if parts:
                return [p.strip().strip('"') for p in parts if p.strip()]
    except Exception:
        pass

    # 手写花括号解析兜底
    results: List[str] = []
    current = ""
    in_brace = False
    for ch in text:
        if ch == "{":
            in_brace = True
            continue
        if ch == "}":
            in_brace = False
            if current:
                results.append(current)
                current = ""
            continue
        if ch.isspace() and not in_brace:
            if current:
                results.append(current)
                current = ""
            continue
        current += ch
    if current:
        results.append(current)
    return [p.strip().strip('"') for p in results if p.strip()]


def read_text_file(path: str, limit: int = 2_000_000) -> str:
    p = Path(path)
    if not p.exists():
        return f"（文件不存在）\n{path}"
    try:
        data = p.read_bytes()
        if len(data) > limit:
            text = data[:limit].decode("utf-8", errors="replace")
            return text + f"\n\n... 已截断（文件约 {len(data)} 字节）"
        return data.decode("utf-8", errors="replace")
    except Exception as e:
        return f"读取失败: {e}"


# ---------------------------------------------------------------------------
# 主界面
# ---------------------------------------------------------------------------


def _enable_windows_dpi_awareness() -> None:
    """
    在创建 Tk 窗口前启用 DPI 感知，避免 125%/150% 缩放下
    窗口偏大/偏小、字体发糊、控件挤在一起。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        # Win10 1703+：Per-Monitor v2
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            return
        except Exception:
            pass
        # Win8.1+
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE
            return
        except Exception:
            pass
        # 旧系统
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    except Exception:
        pass


class PyRevKitGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("PyRevKit - Python 逆向综合工具")

        self.dark_mode = tk.BooleanVar(value=True)
        if USE_BOOTSTRAP:
            self.style = ttk.Style(theme="darkly")
        else:
            self.style = ttk.Style()

        # 状态
        self.files: List[Dict[str, Any]] = []
        self.output_dir = tk.StringVar(value=str(Path.cwd() / "pyrevkit_out"))
        self.all_modules = tk.BooleanVar(value=False)
        self.use_pylingual = tk.BooleanVar(value=True)
        self.pylingual_fast = tk.BooleanVar(value=True)
        self.auto_process = tk.BooleanVar(value=False)
        self.processing = False
        self.cancel_event = threading.Event()
        self.queue: List[int] = []
        # module_tree iid -> module meta
        self.module_map: Dict[str, Dict[str, Any]] = {}
        self.current_file_idx: Optional[int] = None

        # 先适配 DPI / 窗口尺寸，再搭 UI，避免首帧布局跳动
        self._configure_dpi_and_geometry()

        self._build_ui()
        self._setup_dnd()
        self._bind_shortcuts()

        # 布局完成后设置分栏初始比例（weight  alone 在 ttk 上不可靠）
        self.root.after_idle(self._init_pane_sashes)
        self.root.after(120, self._init_pane_sashes)

        self.log("PyRevKit GUI 已启动", level="info")
        self.log(f"输出目录: {self.output_dir.get()}", level="info")
        try:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            ww = self.root.winfo_width()
            wh = self.root.winfo_height()
            scale = self.root.tk.call("tk", "scaling")
            self.log(f"窗口 {ww}x{wh} · 屏幕 {sw}x{sh} · tk scaling={scale}", level="info")
        except Exception:
            pass
        if USE_DND:
            self.log("拖放已启用：可将 .pyc / .exe / 文件夹拖入窗口", level="info")
        else:
            self.log("未安装 tkinterdnd2，拖放不可用（可用「添加文件」）", level="warning")

    # ------------------------------------------------------------------
    # 分辨率 / DPI
    # ------------------------------------------------------------------
    def _configure_dpi_and_geometry(self) -> None:
        """按屏幕分辨率自适应窗口大小，并校正 Tk 缩放。"""
        # 强制刷新一次，拿到真实屏幕参数
        try:
            self.root.update_idletasks()
        except Exception:
            pass

        # 部分环境默认 scaling 异常（过大/过小），限制在合理区间
        try:
            scale = float(self.root.tk.call("tk", "scaling"))
            # 96 DPI → 1.0；常见 125%≈1.25，150%≈1.5
            if scale < 0.85 or scale > 2.5:
                self.root.tk.call("tk", "scaling", 1.25 if scale > 2.5 else 1.0)
        except Exception:
            pass

        sw = int(self.root.winfo_screenwidth())
        sh = int(self.root.winfo_screenheight())

        # 目标：约占可用区域 82%×78%，并夹在合理范围
        # 小屏（笔记本 1366）不会溢出；大屏也不会开到夸张全屏
        target_w = int(sw * 0.82)
        target_h = int(sh * 0.78)
        win_w = max(900, min(target_w, 1600, sw - 40))
        win_h = max(600, min(target_h, 1000, sh - 80))

        # 最小尺寸也随屏走，避免 minsize 比屏幕还大
        min_w = min(960, max(800, sw - 80))
        min_h = min(640, max(520, sh - 120))
        if min_w >= win_w:
            min_w = max(720, win_w - 80)
        if min_h >= win_h:
            min_h = max(480, win_h - 60)

        self.root.minsize(min_w, min_h)

        # 居中（考虑任务栏：略偏上）
        x = max(0, (sw - win_w) // 2)
        y = max(0, (sh - win_h) // 3)
        self.root.geometry(f"{win_w}x{win_h}+{x}+{y}")

        # 记录，供分栏初始化使用
        self._init_win_w = win_w
        self._init_win_h = win_h

    def _init_pane_sashes(self) -> None:
        """设置 Panedwindow 初始分割位置，避免 weight 导致「一边塌一边撑」。"""
        try:
            self.root.update_idletasks()
            # 主横向：侧栏约 220px
            if hasattr(self, "body_paned"):
                total = max(self.body_paned.winfo_width(), 1)
                side = min(240, max(180, int(total * 0.16)))
                try:
                    self.body_paned.sashpos(0, side)
                except Exception:
                    pass

            # 上排：文件列表 | 模块树 ≈ 1:1
            if hasattr(self, "upper_paned"):
                total = max(self.upper_paned.winfo_width(), 1)
                try:
                    self.upper_paned.sashpos(0, total // 2)
                except Exception:
                    pass

            # 纵向：文件区 32% · 预览 48% · 日志 20%
            if hasattr(self, "v_paned"):
                total = max(self.v_paned.winfo_height(), 1)
                try:
                    self.v_paned.sashpos(0, int(total * 0.32))
                    self.v_paned.sashpos(1, int(total * 0.80))
                except Exception:
                    pass
        except Exception:
            pass

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self):
        self._build_header()

        self.body_paned = ttk.Panedwindow(self.root, orient=tk.HORIZONTAL)
        self.body_paned.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        sidebar = self._build_sidebar(self.body_paned)
        self.body_paned.add(sidebar, weight=1)

        center = ttk.Frame(self.body_paned)
        self.body_paned.add(center, weight=5)

        # 纵向：上（文件+模块） / 预览 / 日志，均可拖拽调整
        self.v_paned = ttk.Panedwindow(center, orient=tk.VERTICAL)
        self.v_paned.pack(fill=tk.BOTH, expand=True)

        self.upper_paned = ttk.Panedwindow(self.v_paned, orient=tk.HORIZONTAL)
        self.v_paned.add(self.upper_paned, weight=2)

        file_frame = self._build_file_frame(self.upper_paned)
        self.upper_paned.add(file_frame, weight=2)

        module_frame = self._build_module_frame(self.upper_paned)
        self.upper_paned.add(module_frame, weight=2)

        preview = self._build_preview_frame(self.v_paned)
        self.v_paned.add(preview, weight=3)

        log_frame = self._build_log_frame(self.v_paned)
        self.v_paned.add(log_frame, weight=1)

        self._build_statusbar()

    def _build_header(self):
        header = ttk.Frame(self.root, padding=(10, 8))
        header.pack(fill=tk.X)

        ttk.Label(header, text="PyRevKit", font=("Microsoft YaHei", 18, "bold")).pack(side=tk.LEFT)
        ttk.Label(
            header,
            text="拖入 .pyc / PyInstaller .exe → 自动解包 · 反编译入口与依赖",
            font=("Microsoft YaHei", 10),
            **_bootstyle("secondary"),
        ).pack(side=tk.LEFT, padx=12)

        if USE_BOOTSTRAP:
            self.theme_btn = ttk.Button(
                header,
                text="☀ 亮色",
                command=self._toggle_theme,
                **_bootstyle("outline-toolbutton"),
            )
            self.theme_btn.pack(side=tk.RIGHT, padx=4)

        ttk.Button(
            header,
            text="🔍 检测环境",
            command=self._check_env,
            **_bootstyle("info"),
        ).pack(side=tk.RIGHT, padx=4)

    def _build_sidebar(self, parent):
        sidebar = ttk.Frame(parent, padding=8)

        op = ttk.Labelframe(sidebar, text="文件", padding=8)
        op.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(op, text="➕ 添加文件", command=self._add_files, **_bootstyle("primary")).pack(
            fill=tk.X, pady=2
        )
        ttk.Button(op, text="📁 添加文件夹", command=self._add_folder, **_bootstyle("primary")).pack(
            fill=tk.X, pady=2
        )
        ttk.Button(op, text="🗑 清空列表", command=self._clear_files, **_bootstyle("danger")).pack(
            fill=tk.X, pady=2
        )
        ttk.Button(op, text="➖ 移除选中", command=self._remove_selected, **_bootstyle("secondary")).pack(
            fill=tk.X, pady=2
        )

        opt = ttk.Labelframe(sidebar, text="选项", padding=8)
        opt.pack(fill=tk.X, pady=6)
        ttk.Checkbutton(
            opt,
            text="全量反编译所有模块 (--all)",
            variable=self.all_modules,
        ).pack(anchor=tk.W, pady=2)
        ttk.Checkbutton(
            opt,
            text="PyLingual 兜底 (pycdc 不完整时调用)",
            variable=self.use_pylingual,
        ).pack(anchor=tk.W, pady=2)
        ttk.Checkbutton(
            opt,
            text="  ↳ 快速模式 (--trust-lnotab)",
            variable=self.pylingual_fast,
        ).pack(anchor=tk.W, pady=1)
        ttk.Checkbutton(
            opt,
            text="添加后自动处理",
            variable=self.auto_process,
        ).pack(anchor=tk.W, pady=2)

        out = ttk.Labelframe(sidebar, text="输出目录", padding=8)
        out.pack(fill=tk.X, pady=6)
        ttk.Entry(out, textvariable=self.output_dir).pack(fill=tk.X, pady=2)
        row = ttk.Frame(out)
        row.pack(fill=tk.X, pady=2)
        ttk.Button(row, text="浏览…", command=self._choose_out_dir).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="打开", command=self._open_out_dir).pack(side=tk.LEFT)

        act = ttk.Frame(sidebar)
        act.pack(fill=tk.X, pady=10)
        self.start_btn = ttk.Button(
            act, text="▶ 开始处理", command=self._start_process, **_bootstyle("success")
        )
        self.start_btn.pack(fill=tk.X, pady=2)
        self.cancel_btn = ttk.Button(
            act,
            text="⏹ 取消",
            command=self._cancel_process,
            state=tk.DISABLED,
            **_bootstyle("warning"),
        )
        self.cancel_btn.pack(fill=tk.X, pady=2)

        tip = ttk.Label(
            sidebar,
            text=(
                "使用提示\n"
                "• 拖文件到窗口任意区域\n"
                "• 处理完成后点左侧文件\n"
                "• 在「模块」中切换 main / 依赖\n"
                "• 双击模块可打开输出目录"
            ),
            justify=tk.LEFT,
            font=("Microsoft YaHei", 9),
            wraplength=180,
            foreground="gray",
        )
        tip.pack(side=tk.BOTTOM, fill=tk.X, pady=8)

        return sidebar

    def _build_file_frame(self, parent):
        frame = ttk.Labelframe(parent, text="待处理文件（可拖入）", padding=4)

        cols = ("name", "type", "status", "detail")
        # height 只影响初始行数；用较小值避免小屏上列表把预览区挤没
        self.tree = ttk.Treeview(
            frame,
            columns=cols,
            show="headings",
            selectmode="extended",
            height=8,
        )
        self.tree.heading("name", text="文件名")
        self.tree.heading("type", text="类型")
        self.tree.heading("status", text="状态")
        self.tree.heading("detail", text="摘要")
        self.tree.column("name", width=180, stretch=True)
        self.tree.column("type", width=90, anchor=tk.CENTER)
        self.tree.column("status", width=70, anchor=tk.CENTER)
        self.tree.column("detail", width=160, stretch=True)

        vsb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<<TreeviewSelect>>", self._on_select_file)
        self.tree.bind("<Double-1>", self._on_double_file)
        self.tree.bind("<Delete>", lambda e: self._remove_selected())

        # 空列表提示层（用 Label 叠在 frame 上不方便，用状态栏提示即可）
        return frame

    def _build_module_frame(self, parent):
        frame = ttk.Labelframe(parent, text="模块 / 结果（入口 + 依赖）", padding=4)

        cols = ("role", "engine", "status")
        self.module_tree = ttk.Treeview(
            frame,
            columns=cols,
            show="tree headings",
            selectmode="browse",
            height=8,
        )
        self.module_tree.heading("#0", text="模块")
        self.module_tree.heading("role", text="角色")
        self.module_tree.heading("engine", text="引擎")
        self.module_tree.heading("status", text="状态")
        self.module_tree.column("#0", width=200, stretch=True)
        self.module_tree.column("role", width=70, anchor=tk.CENTER)
        self.module_tree.column("engine", width=90, anchor=tk.CENTER)
        self.module_tree.column("status", width=70, anchor=tk.CENTER)

        vsb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.module_tree.yview)
        self.module_tree.configure(yscrollcommand=vsb.set)
        self.module_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.module_tree.bind("<<TreeviewSelect>>", self._on_select_module)
        self.module_tree.bind("<Double-1>", self._on_double_module)
        return frame

    def _build_preview_frame(self, parent):
        frame = ttk.Labelframe(parent, text="预览", padding=4)

        # 工具条
        bar = ttk.Frame(frame)
        bar.pack(fill=tk.X, pady=(0, 4))
        self.preview_title = tk.StringVar(value="（未选择模块）")
        ttk.Label(bar, textvariable=self.preview_title, font=("Microsoft YaHei", 9)).pack(
            side=tk.LEFT
        )
        ttk.Button(bar, text="复制源码", command=self._copy_preview, width=10).pack(side=tk.RIGHT, padx=2)
        ttk.Button(bar, text="打开文件", command=self._open_preview_file, width=10).pack(
            side=tk.RIGHT, padx=2
        )

        self.notebook = ttk.Notebook(frame)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        self.preview_source = self._make_scrolled(self.notebook)
        self.preview_disasm = self._make_scrolled(self.notebook)
        self.preview_strings = self._make_scrolled(self.notebook)
        self.preview_summary = self._make_scrolled(self.notebook)

        self.notebook.add(self.preview_source, text="源码")
        self.notebook.add(self.preview_disasm, text="反汇编")
        self.notebook.add(self.preview_strings, text="字符串")
        self.notebook.add(self.preview_summary, text="摘要")

        # 兼容：旧代码里用 self.preview_text
        self.preview_text = self.preview_source
        return frame

    def _make_scrolled(self, parent):
        # height 仅作初始参考；实际高度由外层 Panedwindow 分配
        w = ScrolledText(parent, wrap=tk.NONE, font=("Consolas", 10), height=10)
        self._set_text_state(w, tk.DISABLED)
        return w

    def _build_log_frame(self, parent):
        frame = ttk.Labelframe(parent, text="运行日志", padding=4)
        self.log_text = ScrolledText(frame, wrap=tk.WORD, font=("Consolas", 9), height=6)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._set_text_state(self.log_text, tk.DISABLED)

        btns = ttk.Frame(frame)
        btns.pack(side=tk.RIGHT, fill=tk.Y, padx=(6, 0))
        ttk.Button(btns, text="清空", command=self._clear_log, width=8).pack(pady=2)
        ttk.Button(btns, text="复制", command=self._copy_log, width=8).pack(pady=2)
        return frame

    def _build_statusbar(self):
        self.status_var = tk.StringVar(value="就绪 · 拖入文件或点击「添加文件」")
        self.progress_var = tk.DoubleVar(value=0.0)
        bar = ttk.Frame(self.root, padding=(10, 4))
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        ttk.Label(bar, textvariable=self.status_var).pack(side=tk.LEFT)
        self.progress = ttk.Progressbar(
            bar,
            variable=self.progress_var,
            maximum=100,
            length=220,
            mode="determinate",
            **_bootstyle("success-striped"),
        )
        self.progress.pack(side=tk.RIGHT)

    def _bind_shortcuts(self):
        self.root.bind("<Control-o>", lambda e: self._add_files())
        self.root.bind("<Control-O>", lambda e: self._add_files())
        self.root.bind("<Control-Return>", lambda e: self._start_process())
        self.root.bind("<F5>", lambda e: self._start_process())

    # ------------------------------------------------------------------
    # 主题
    # ------------------------------------------------------------------
    def _toggle_theme(self):
        if not USE_BOOTSTRAP:
            return
        self.dark_mode.set(not self.dark_mode.get())
        theme = "darkly" if self.dark_mode.get() else "cosmo"
        self.style.theme_use(theme)
        self.theme_btn.config(text="☀ 亮色" if self.dark_mode.get() else "🌙 暗色")

    # ------------------------------------------------------------------
    # 拖放（tkinterdnd2 正确用法）
    # ------------------------------------------------------------------
    def _setup_dnd(self):
        if not USE_DND:
            return
        try:
            # 整窗 + 关键列表控件都注册为 drop target
            targets = [self.root, self.tree, self.module_tree]
            for w in targets:
                try:
                    w.drop_target_register(DND_FILES)
                    w.dnd_bind("<<Drop>>", self._on_drop)
                    w.dnd_bind("<<DragEnter>>", self._on_drag_enter)
                    w.dnd_bind("<<DragLeave>>", self._on_drag_leave)
                except Exception:
                    # 某些 widget 可能不支持，忽略
                    pass
            # 预览文本区（ScrolledText 可能是复合控件）
            for w in (self.preview_source, self.preview_disasm, self.preview_strings, self.preview_summary, self.log_text):
                try:
                    target = getattr(w, "text", w)
                    target.drop_target_register(DND_FILES)
                    target.dnd_bind("<<Drop>>", self._on_drop)
                except Exception:
                    pass
            self.log("拖放功能已启用 (tkinterdnd2)", level="info")
        except Exception as e:
            self.log(f"拖放初始化失败: {e}", level="warning")

    def _on_drag_enter(self, event):
        self.status_var.set("松开鼠标以添加文件…")
        return event.action if hasattr(event, "action") else None

    def _on_drag_leave(self, event):
        if not self.processing:
            self.status_var.set("就绪")
        return event.action if hasattr(event, "action") else None

    def _on_drop(self, event):
        if not self.processing:
            self.status_var.set("就绪")
        data = getattr(event, "data", None)
        paths = parse_drop_paths(data)
        if not paths:
            self.log(f"拖放数据无法解析: {data!r}", level="warning")
            return event.action if hasattr(event, "action") else None

        before = len(self.files)
        for p in paths:
            path = Path(p)
            # Windows 下偶尔带 file:/// 前缀
            s = str(path)
            if s.lower().startswith("file:"):
                s = s[5:].lstrip("/\\")
                if len(s) >= 2 and s[1] != ":":
                    # file:///C:/...
                    s = s.lstrip("/")
                path = Path(s)
            if path.exists():
                self._add_file_path(str(path))
            else:
                self.log(f"拖入路径不存在: {p}", level="warning")

        added = len(self.files) - before
        self.log(f"拖入 {added} 项（原始 {len(paths)} 个路径）", level="info")
        if added and self.auto_process.get() and not self.processing:
            self._start_process()
        return event.action if hasattr(event, "action") else None

    # ------------------------------------------------------------------
    # ScrolledText 兼容
    # ------------------------------------------------------------------
    def _inner_text(self, widget):
        return getattr(widget, "text", widget)

    def _set_text_state(self, widget, state: str):
        try:
            self._inner_text(widget).config(state=state)
        except Exception:
            try:
                widget.config(state=state)
            except Exception:
                pass

    def _text_insert(self, widget, index: str, text: str):
        self._inner_text(widget).insert(index, text)

    def _text_delete(self, widget, start: str, end: str):
        self._inner_text(widget).delete(start, end)

    def _text_get(self, widget, start: str = "1.0", end: str = tk.END) -> str:
        return self._inner_text(widget).get(start, end)

    def _text_see_end(self, widget):
        self._inner_text(widget).see(tk.END)

    def _set_preview_widget(self, widget, text: str):
        self._set_text_state(widget, tk.NORMAL)
        self._text_delete(widget, "1.0", tk.END)
        self._text_insert(widget, "1.0", text or "")
        self._set_text_state(widget, tk.DISABLED)

    # ------------------------------------------------------------------
    # 文件列表
    # ------------------------------------------------------------------
    def _add_files(self):
        paths = filedialog.askopenfilenames(
            title="选择 .pyc / .exe 文件",
            filetypes=[
                ("Python 逆向文件", "*.pyc *.exe"),
                ("pyc", "*.pyc"),
                ("exe", "*.exe"),
                ("所有文件", "*.*"),
            ],
        )
        for p in paths:
            self._add_file_path(p)
        if paths:
            self.log(f"添加 {len(paths)} 个文件", level="info")
            if self.auto_process.get() and not self.processing:
                self._start_process()

    def _add_folder(self):
        path = filedialog.askdirectory(title="选择文件夹")
        if path:
            self._add_file_path(path)
            self.log(f"添加文件夹: {path}", level="info")
            if self.auto_process.get() and not self.processing:
                self._start_process()

    def _add_file_path(self, path: str):
        path = str(Path(path).resolve())
        for f in self.files:
            if f["path"] == path:
                return

        p = Path(path)
        if p.is_dir():
            # 文件夹：展开其中的 pyc/exe
            count = 0
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix.lower() in (".pyc", ".exe"):
                    self._add_file_path(str(child))
                    count += 1
            if count == 0:
                self.log(f"文件夹内未找到 .pyc/.exe: {path}", level="warning")
            return

        info = self._detect_type(path)
        item = {
            "path": path,
            "name": p.name,
            "type": info["label"],
            "type_raw": info["type"],
            "status": "待处理",
            "detail": info.get("detail", ""),
            "result": None,
        }
        self.files.append(item)
        iid = str(len(self.files) - 1)
        self.tree.insert(
            "",
            tk.END,
            iid=iid,
            values=(item["name"], item["type"], item["status"], item["detail"]),
        )
        # 自动选中新加项
        self.tree.selection_set(iid)
        self.tree.focus(iid)

    def _detect_type(self, path: str) -> Dict[str, str]:
        try:
            info = detect_file(path)
            ftype = info.get("type", "unknown")
            if ftype == "pyinstaller":
                ver = info.get("pyinstaller", {}).get("python_version")
                detail = f"Py{ver[0]}.{ver[1]}" if ver else "PyInstaller"
                return {"type": "pyinstaller", "label": "PyInstaller", "detail": detail}
            if ftype == "pyc":
                ver = info.get("version")
                label = f"pyc {ver[0]}.{ver[1]}" if ver else "pyc"
                return {"type": "pyc", "label": label, "detail": f"{info.get('size', 0)} B"}
            if ftype == "headless_pyc":
                return {"type": "headless_pyc", "label": "headless", "detail": "无头 pyc"}
            if ftype == "pe":
                return {"type": "pe", "label": "PE", "detail": "非 PyInstaller"}
            return {"type": ftype, "label": ftype, "detail": ""}
        except Exception as e:
            return {"type": "unknown", "label": "unknown", "detail": str(e)[:40]}

    def _clear_files(self):
        if self.processing:
            messagebox.showinfo("提示", "处理进行中，无法清空")
            return
        self.files.clear()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._clear_module_tree()
        self._clear_all_previews()
        self.current_file_idx = None
        self.log("已清空文件列表", level="info")

    def _remove_selected(self):
        if self.processing:
            messagebox.showinfo("提示", "处理进行中，无法移除")
            return
        sel = list(self.tree.selection())
        if not sel:
            return
        # 从大到小删，避免索引错位
        indices = sorted((int(i) for i in sel), reverse=True)
        for idx in indices:
            if 0 <= idx < len(self.files):
                self.files.pop(idx)
        # 重建 tree（iid 与 index 对齐）
        for item in self.tree.get_children():
            self.tree.delete(item)
        for i, item in enumerate(self.files):
            self.tree.insert(
                "",
                tk.END,
                iid=str(i),
                values=(item["name"], item["type"], item["status"], item.get("detail", "")),
            )
        self._clear_module_tree()
        self._clear_all_previews()
        self.current_file_idx = None
        self.log(f"已移除 {len(indices)} 项", level="info")

    def _choose_out_dir(self):
        path = filedialog.askdirectory(title="选择输出目录", initialdir=self.output_dir.get())
        if path:
            self.output_dir.set(path)
            self.log(f"输出目录: {path}", level="info")

    def _open_out_dir(self):
        path = self.output_dir.get()
        Path(path).mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(path)
        except Exception as e:
            self.log(f"无法打开目录: {e}", level="error")

    def _on_double_file(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        item = self.files[idx]
        res = item.get("result") or {}
        target = res.get("extracted_dir") or self.output_dir.get()
        if target and Path(target).exists():
            try:
                os.startfile(target)
            except Exception as e:
                self.log(f"打开失败: {e}", level="error")

    # ------------------------------------------------------------------
    # 日志
    # ------------------------------------------------------------------
    def log(self, msg: str, level: str = "info"):
        timestamp = datetime.now().strftime("%H:%M:%S")
        tags = {"info": "", "warning": "[WARN] ", "error": "[ERR] ", "success": "[OK] "}
        line = f"[{timestamp}] {tags.get(level, '')}{msg}\n"
        self._set_text_state(self.log_text, tk.NORMAL)
        self._text_insert(self.log_text, tk.END, line)
        self._text_see_end(self.log_text)
        self._set_text_state(self.log_text, tk.DISABLED)

    def _clear_log(self):
        self._set_text_state(self.log_text, tk.NORMAL)
        self._text_delete(self.log_text, "1.0", tk.END)
        self._set_text_state(self.log_text, tk.DISABLED)

    def _copy_log(self):
        text = self._text_get(self.log_text)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("日志已复制")

    # ------------------------------------------------------------------
    # 选择文件 → 填充模块树
    # ------------------------------------------------------------------
    def _on_select_file(self, event=None):
        sel = self.tree.selection()
        if not sel:
            return
        try:
            idx = int(sel[0])
        except ValueError:
            return
        if idx < 0 or idx >= len(self.files):
            return
        self.current_file_idx = idx
        item = self.files[idx]
        self._populate_modules(item)

    def _clear_module_tree(self):
        for iid in self.module_tree.get_children():
            self.module_tree.delete(iid)
        self.module_map.clear()

    def _clear_all_previews(self):
        self.preview_title.set("（未选择模块）")
        for w in (
            self.preview_source,
            self.preview_disasm,
            self.preview_strings,
            self.preview_summary,
        ):
            self._set_preview_widget(w, "")

    def _populate_modules(self, item: Dict[str, Any]):
        self._clear_module_tree()
        res = item.get("result")

        if not res:
            # 未处理：显示检测信息
            summary = (
                f"文件: {item['path']}\n"
                f"类型: {item['type']}\n"
                f"状态: {item['status']}\n\n"
                "尚未处理。点击「开始处理」后，此处将列出：\n"
                "  • 入口点（main）\n"
                "  • 自动解析的依赖模块\n"
                "并可在右侧预览反编译源码。"
            )
            self._set_preview_widget(self.preview_summary, summary)
            self._set_preview_widget(self.preview_source, "（等待处理）")
            self._set_preview_widget(self.preview_disasm, "")
            self._set_preview_widget(self.preview_strings, "")
            self.preview_title.set(item["name"])
            self.notebook.select(self.preview_summary)
            return

        modules = self._extract_module_entries(item, res)
        if not modules:
            self._set_preview_widget(
                self.preview_summary,
                self._format_file_summary(item, res),
            )
            self.preview_title.set(item["name"])
            self.notebook.select(self.preview_summary)
            return

        # 分组节点
        groups = {
            "entry": self.module_tree.insert("", tk.END, text="入口点", open=True, values=("", "", "")),
            "dep": self.module_tree.insert("", tk.END, text="依赖模块", open=True, values=("", "", "")),
            "other": self.module_tree.insert("", tk.END, text="其他", open=True, values=("", "", "")),
        }

        first_iid = None
        for i, mod in enumerate(modules):
            role = mod.get("role", "other")
            parent = groups.get(role, groups["other"])
            # 空组仍保留，有内容才插入
            iid = f"m{i}"
            status = mod.get("status", "")
            engine = mod.get("engine", "")
            self.module_tree.insert(
                parent,
                tk.END,
                iid=iid,
                text=mod.get("name", "?"),
                values=(self._role_label(role), engine, status),
            )
            self.module_map[iid] = mod
            if first_iid is None and role == "entry":
                first_iid = iid
            elif first_iid is None:
                first_iid = iid

        # 删除空分组
        for key, gid in list(groups.items()):
            if not self.module_tree.get_children(gid):
                self.module_tree.delete(gid)

        # 默认选中入口
        if first_iid:
            self.module_tree.selection_set(first_iid)
            self.module_tree.focus(first_iid)
            self.module_tree.see(first_iid)
            self._show_module(self.module_map[first_iid])
        else:
            self._set_preview_widget(self.preview_summary, self._format_file_summary(item, res))

    def _role_label(self, role: str) -> str:
        return {"entry": "入口", "dep": "依赖", "other": "模块"}.get(role, role)

    def _extract_module_entries(
        self, item: Dict[str, Any], res: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """把 process_file 结果整理成可预览的模块列表。"""
        modules: List[Dict[str, Any]] = []
        rtype = res.get("type")

        if rtype == "exe":
            entry_names = set(res.get("entry_points") or [])
            # entry_points 可能是 'main.pyc' 或 'main'
            entry_stems = set()
            for ep in entry_names:
                entry_stems.add(Path(ep).name)
                entry_stems.add(Path(ep).stem)

            resolved = set(res.get("resolved_modules") or [])
            resolved_names = {Path(r).name for r in resolved} | {Path(r).stem for r in resolved}

            for r in res.get("results") or []:
                mod = self._module_from_pyc_result(r)
                name = mod["name"]
                stem = Path(name).stem
                if name in entry_stems or stem in entry_stems or Path(r.get("path", "")).name in entry_stems:
                    mod["role"] = "entry"
                elif (
                    name in resolved_names
                    or stem in resolved_names
                    or any(Path(x).stem == stem for x in resolved)
                ):
                    mod["role"] = "dep"
                else:
                    mod["role"] = "other"
                modules.append(mod)

            # 入口优先排序
            order = {"entry": 0, "dep": 1, "other": 2}
            modules.sort(key=lambda m: (order.get(m["role"], 9), m["name"]))

        elif rtype in ("pyc", "headless_pyc"):
            mod = self._module_from_pyc_result(res)
            mod["role"] = "entry"
            modules.append(mod)

        return modules

    def _module_from_pyc_result(self, r: Dict[str, Any]) -> Dict[str, Any]:
        path = r.get("path", "")
        name = Path(path).name if path else "?"
        bp = r.get("best_py") or {}
        engine = bp.get("engine", "") if bp else ""
        if bp and bp.get("success") and not bp.get("hard_broken"):
            status = "OK"
        elif bp and bp.get("success"):
            status = "部分"
        elif bp:
            status = "失败"
        else:
            status = "无输出"

        source = bp.get("output") if bp else None
        disasm = None
        strings = None
        for o in r.get("outputs") or []:
            if o.get("engine") == "xdis" and o.get("success"):
                disasm = o.get("output")
            if o.get("engine") == "strings" and o.get("success"):
                strings = o.get("output")

        return {
            "name": name,
            "path": path,
            "role": "other",
            "engine": engine or "-",
            "status": status,
            "source": source,
            "disasm": disasm,
            "strings": strings,
            "best_py": bp,
            "raw": r,
        }

    def _format_file_summary(self, item: Dict[str, Any], res: Dict[str, Any]) -> str:
        lines = [
            f"文件: {item['path']}",
            f"类型: {item['type']}",
            f"状态: {item['status']}",
            "",
        ]
        if res.get("type") == "exe":
            lines.append(f"解包目录: {res.get('extracted_dir', '')}")
            lines.append(f"入口点: {', '.join(res.get('entry_points') or []) or '（无）'}")
            resolved = res.get("resolved_modules") or []
            lines.append(f"自动解析依赖 ({len(resolved)}):")
            for m in resolved:
                lines.append(f"  - {m}")
            lines.append(f"处理模块数: {len(res.get('results') or [])}")
            if res.get("error"):
                lines.append(f"错误: {res.get('error')}")
        elif res.get("type") in ("pyc", "headless_pyc"):
            info = res.get("info") or {}
            if info.get("version"):
                lines.append(f"Python: {info['version'][0]}.{info['version'][1]}")
            bp = res.get("best_py")
            if bp:
                lines.append(f"引擎: {bp.get('engine')}")
                lines.append(f"输出: {bp.get('output')}")
                if bp.get("warning"):
                    lines.append(f"警告: {bp.get('warning')[:200]}")
            else:
                lines.append("无可用反编译结果")
        else:
            lines.append(f"错误: {res.get('error', '未知')}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # 选择模块 → 预览
    # ------------------------------------------------------------------
    def _on_select_module(self, event=None):
        sel = self.module_tree.selection()
        if not sel:
            return
        iid = sel[0]
        mod = self.module_map.get(iid)
        if not mod:
            return
        self._show_module(mod)

    def _show_module(self, mod: Dict[str, Any]):
        role = self._role_label(mod.get("role", ""))
        self.preview_title.set(f"{mod.get('name')}  [{role}]  引擎={mod.get('engine')}  {mod.get('status')}")

        source_path = mod.get("source")
        if source_path and Path(source_path).exists():
            self._set_preview_widget(self.preview_source, read_text_file(source_path))
        else:
            self._set_preview_widget(
                self.preview_source,
                "（无反编译源码）\n可查看「反汇编」或「字符串」标签。",
            )

        disasm_path = mod.get("disasm")
        if disasm_path and Path(disasm_path).exists():
            self._set_preview_widget(self.preview_disasm, read_text_file(disasm_path))
        else:
            self._set_preview_widget(self.preview_disasm, "（无反汇编输出）")

        strings_path = mod.get("strings")
        if strings_path and Path(strings_path).exists():
            self._set_preview_widget(self.preview_strings, read_text_file(strings_path))
        else:
            self._set_preview_widget(self.preview_strings, "（无字符串报告）")

        # 摘要
        bp = mod.get("best_py") or {}
        summary = [
            f"模块: {mod.get('name')}",
            f"角色: {role}",
            f"原始 pyc: {mod.get('path')}",
            f"状态: {mod.get('status')}",
            f"引擎: {mod.get('engine')}",
            f"源码: {source_path or '—'}",
            f"反汇编: {disasm_path or '—'}",
            f"字符串: {strings_path or '—'}",
        ]
        if bp.get("warning"):
            summary.append(f"警告: {bp.get('warning')}")
        if bp.get("error"):
            summary.append(f"错误: {bp.get('error')}")
        self._set_preview_widget(self.preview_summary, "\n".join(summary))

        # 有源码优先看源码，否则反汇编
        if source_path and Path(source_path).exists():
            self.notebook.select(self.preview_source)
        elif disasm_path and Path(disasm_path).exists():
            self.notebook.select(self.preview_disasm)
        else:
            self.notebook.select(self.preview_summary)

    def _on_double_module(self, event=None):
        sel = self.module_tree.selection()
        if not sel:
            return
        mod = self.module_map.get(sel[0])
        if not mod:
            return
        # 打开源码所在目录，否则 pyc 所在目录
        for key in ("source", "disasm", "path"):
            p = mod.get(key)
            if p and Path(p).exists():
                folder = str(Path(p).parent)
                try:
                    os.startfile(folder)
                except Exception as e:
                    self.log(f"打开失败: {e}", level="error")
                return

    def _copy_preview(self):
        # 复制当前 tab
        tab_id = self.notebook.select()
        widget = self.root.nametowidget(tab_id)
        # notebook child 就是 scrolledtext
        text = self._text_get(widget) if hasattr(widget, "get") or hasattr(widget, "text") else ""
        # 更稳妥：按 index 取
        try:
            idx = self.notebook.index(self.notebook.select())
            widgets = [
                self.preview_source,
                self.preview_disasm,
                self.preview_strings,
                self.preview_summary,
            ]
            text = self._text_get(widgets[idx])
        except Exception:
            text = self._text_get(self.preview_source)
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.status_var.set("预览内容已复制")

    def _open_preview_file(self):
        sel = self.module_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一个模块")
            return
        mod = self.module_map.get(sel[0])
        if not mod:
            return
        idx = 0
        try:
            idx = self.notebook.index(self.notebook.select())
        except Exception:
            pass
        path = None
        if idx == 0:
            path = mod.get("source")
        elif idx == 1:
            path = mod.get("disasm")
        elif idx == 2:
            path = mod.get("strings")
        else:
            path = mod.get("source") or mod.get("path")
        if path and Path(path).exists():
            try:
                os.startfile(path)
            except Exception as e:
                self.log(f"打开失败: {e}", level="error")
        else:
            messagebox.showinfo("提示", "当前标签没有对应文件")

    # ------------------------------------------------------------------
    # 处理
    # ------------------------------------------------------------------
    def _check_env(self):
        self.log("-" * 40)
        for line in format_environment(check_environment()).splitlines():
            self.log(line)
        self.log(f"ttkbootstrap: {'可用' if USE_BOOTSTRAP else '不可用'}")
        self.log(f"tkinterdnd2:  {'可用' if USE_DND else '不可用'}")
        self.log("-" * 40)

    def _start_process(self):
        if self.processing:
            return
        if not self.files:
            messagebox.showwarning("提示", "请先添加待处理文件（可直接拖入）")
            return
        out_dir = self.output_dir.get()
        Path(out_dir).mkdir(parents=True, exist_ok=True)

        self.processing = True
        self.cancel_event.clear()
        self.start_btn.config(state=tk.DISABLED)
        self.cancel_btn.config(state=tk.NORMAL)
        self.progress_var.set(0)

        for i, item in enumerate(self.files):
            item["status"] = "待处理"
            item["result"] = None
            item["detail"] = item.get("detail", "")
            self.tree.item(
                str(i),
                values=(item["name"], item["type"], item["status"], item["detail"]),
            )

        self.queue = list(range(len(self.files)))
        self.log(f"开始处理 {len(self.files)} 个文件 → {out_dir}", level="info")
        threading.Thread(target=self._worker, daemon=True).start()

    def _cancel_process(self):
        self.cancel_event.set()
        self.log("正在取消…", level="warning")
        self.cancel_btn.config(state=tk.DISABLED)

    def _worker(self):
        total = len(self.queue)
        for n, idx in enumerate(self.queue):
            if self.cancel_event.is_set():
                self._safe_log("处理已取消", level="warning")
                break

            item = self.files[idx]
            self._safe_update_row(idx, "处理中…", item.get("detail", ""))
            self._safe_status(f"正在处理 ({n + 1}/{total}): {item['name']}")
            try:
                res = process_file(
                    item["path"],
                    self.output_dir.get(),
                    all_modules=self.all_modules.get(),
                    use_pylingual=self.use_pylingual.get(),
                    pylingual_fast=self.pylingual_fast.get(),
                )
                item["result"] = res
                self._summarize_result(idx, res)
            except Exception as e:
                item["status"] = "失败"
                item["result"] = {"error": str(e), "type": "error"}
                item["detail"] = str(e)[:60]
                self._safe_update_row(idx, "失败", item["detail"])
                self._safe_log(f"[错误] {item['name']}: {e}", level="error")

            self._safe_progress((n + 1) / total * 100)
            # 若当前选中就是这个文件，刷新模块树
            self._safe_refresh_if_selected(idx)

        self._safe_after_finish()

    def _summarize_result(self, idx: int, res: Dict[str, Any]):
        item = self.files[idx]
        if res.get("type") == "exe":
            if res.get("success"):
                item["status"] = "完成"
                entries = res.get("entry_points") or []
                deps = res.get("resolved_modules") or []
                item["detail"] = f"入口{len(entries)} + 依赖{len(deps)}"
                self._safe_update_row(idx, "完成", item["detail"])
                self._safe_log(
                    f"[完成] {item['name']} → {res.get('extracted_dir')}",
                    level="success",
                )
                if entries:
                    self._safe_log(f"  入口点: {', '.join(entries)}", level="info")
                if deps:
                    self._safe_log(f"  自动解析依赖: {', '.join(deps)}", level="info")
                else:
                    self._safe_log("  （未解析到额外依赖模块）", level="info")
                for r in res.get("results") or []:
                    bp = r.get("best_py")
                    name = Path(r.get("path", "")).name
                    if bp and bp.get("success"):
                        flag = "部分" if bp.get("hard_broken") or bp.get("warning") else "OK"
                        self._safe_log(
                            f"    [{flag}] {name} → {bp.get('engine')}: {bp.get('output')}",
                            level="info",
                        )
                    else:
                        self._safe_log(f"    [FAIL] {name}", level="warning")
            else:
                item["status"] = "失败"
                item["detail"] = (res.get("error") or "解包失败")[:60]
                self._safe_update_row(idx, "失败", item["detail"])
                self._safe_log(f"[失败] {item['name']}: {res.get('error')}", level="error")

        elif res.get("type") in ("pyc", "headless_pyc"):
            bp = res.get("best_py")
            if bp and bp.get("success") and not bp.get("hard_broken"):
                item["status"] = "完成"
                item["detail"] = bp.get("engine", "")
                self._safe_update_row(idx, "完成", item["detail"])
                self._safe_log(
                    f"[完成] {item['name']} → {bp.get('engine')}: {bp.get('output')}",
                    level="success",
                )
            elif bp and bp.get("success"):
                item["status"] = "部分"
                item["detail"] = bp.get("engine", "pseudo")
                self._safe_update_row(idx, "部分", item["detail"])
                self._safe_log(
                    f"[部分] {item['name']} → {bp.get('engine')} 伪代码/警告",
                    level="warning",
                )
            else:
                item["status"] = "失败"
                item["detail"] = "无反编译结果"
                self._safe_update_row(idx, "失败", item["detail"])
                self._safe_log(f"[失败] {item['name']}: 无可用反编译结果", level="error")
        else:
            item["status"] = "跳过"
            item["detail"] = (res.get("error") or "未知类型")[:60]
            self._safe_update_row(idx, "跳过", item["detail"])
            self._safe_log(f"[跳过] {item['name']}: {res.get('error', '未知类型')}", level="warning")

    # ------------------------------------------------------------------
    # 线程安全 UI
    # ------------------------------------------------------------------
    def _safe_log(self, msg: str, level: str = "info"):
        self.root.after(0, lambda m=msg, lv=level: self.log(m, lv))

    def _safe_update_row(self, idx: int, status: str, detail: str):
        def upd():
            if 0 <= idx < len(self.files):
                item = self.files[idx]
                item["status"] = status
                item["detail"] = detail
                self.tree.item(
                    str(idx),
                    values=(item["name"], item["type"], status, detail),
                )

        self.root.after(0, upd)

    def _safe_status(self, msg: str):
        self.root.after(0, lambda: self.status_var.set(msg))

    def _safe_progress(self, value: float):
        self.root.after(0, lambda: self.progress_var.set(value))

    def _safe_refresh_if_selected(self, idx: int):
        def refresh():
            sel = self.tree.selection()
            if sel and sel[0] == str(idx):
                self._populate_modules(self.files[idx])
            elif self.current_file_idx == idx:
                self._populate_modules(self.files[idx])
            # 若无选中，处理完自动选中并展示
            elif not sel and idx == len(self.files) - 1:
                self.tree.selection_set(str(idx))
                self.tree.focus(str(idx))
                self._populate_modules(self.files[idx])

        self.root.after(0, refresh)

    def _safe_after_finish(self):
        def finish():
            self.processing = False
            self.start_btn.config(state=tk.NORMAL)
            self.cancel_btn.config(state=tk.DISABLED)
            cancelled = self.cancel_event.is_set()
            self.status_var.set("已取消" if cancelled else "处理完成 · 点击文件查看入口与依赖")
            self.log("全部处理结束", level="warning" if cancelled else "success")
            # 自动展示第一个完成的文件
            if not cancelled:
                for i, item in enumerate(self.files):
                    if item.get("result") and item.get("status") in ("完成", "部分"):
                        self.tree.selection_set(str(i))
                        self.tree.focus(str(i))
                        self.tree.see(str(i))
                        self._populate_modules(item)
                        break

        self.root.after(0, finish)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def main():
    # 必须在创建任何 Tk 窗口之前声明 DPI 感知
    _enable_windows_dpi_awareness()

    root = None

    # 1) 优先 TkinterDnD.Tk，保证拖放底层可用
    if USE_DND:
        try:
            root = TkinterDnD.Tk()
            if USE_BOOTSTRAP:
                # 在已有 root 上套主题
                ttk.Style(theme="darkly")
        except Exception as e:
            print(f"[PyRevKit] TkinterDnD 初始化失败，回退: {e}", file=sys.stderr)
            root = None

    # 2) ttkbootstrap Window
    if root is None:
        if USE_BOOTSTRAP:
            try:
                root = ttk.Window(themename="darkly")
            except Exception:
                root = tk.Tk()
        else:
            root = tk.Tk()

    app = PyRevKitGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
