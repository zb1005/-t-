"""Windows 10/11 Always-on-Top Desktop Floating Monitor for A-share ETF Intraday T Trading.

Features:
- Coexists seamlessly with the full Web dashboard (`http://127.0.0.1:8050`); auto-launches Web backend in
  a background daemon thread if not already running so ONE click starts both Web & Desktop HUD.
- Vertically displays ALL held & watched ETFs (1 crisp compact row per ETF):
    * ETF code & short name + position tag (全仓 / 持仓 / 自选)
    * Live price & A-share Red=Up / Green=Down pct change
    * Live dynamic T Sell reference (反T高抛 / 高抛位; hidden for empty/T+1 locked) & T Buy reference (反T接回 / 低吸位)
    * Live actionable MACD / Dual-Engine Flow / IOPV signal badge
- Offline musical audio chimes (ascending triad for buy, descending bell for sell, double pulse for warn)
  with anti-spam deduplication and automatic sync to `POST /api/alerts/log` for daily review archives.
- Double-click ANYWHERE on the floating window to instantly hide into an unobtrusive draggable corner
  stealth dot (which still pulses subtly on active T alerts); double-click the dot to restore immediately!
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import json
import os
import platform
import queue
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import requests

from etf_t.config import CACHE_DIR
from etf_t.desktop.sound import play_chime

STATE_FILE = CACHE_DIR / "float_ui_state.json"

# Dark translucent trading-desk HUD palette (A-share Red=Up, Green=Down)
COLORS = {
    "bg": "#15181e",
    "bg_header": "#1e232c",
    "bg_row": "#181c23",
    "bg_row_alt": "#1c2029",
    "bg_flash_buy": "#381c21",
    "bg_flash_sell": "#163228",
    "bg_flash_warn": "#362a16",
    "border": "#2e3543",
    "fg": "#eef1f6",
    "muted": "#8e98ab",
    "up": "#ff5c5c",
    "down": "#28c784",
    "warn": "#f5b942",
    "accent": "#64a8ff",
    "dot_idle": "#4d5668",
    "dot_ring": "#8892a6",
}

DEFAULT_UI_STATE: Dict[str, Any] = {
    "x": None,
    "y": None,
    "dot_x": None,
    "dot_y": None,
    "alpha": 0.93,
    "audio_enabled": True,
    "refresh_sec": 5,
}


def load_ui_state() -> Dict[str, Any]:
    data = dict(DEFAULT_UI_STATE)
    if STATE_FILE.exists():
        try:
            saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                data.update(saved)
        except Exception:
            pass
    return data


def save_ui_state(state: Dict[str, Any]) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _enable_windows_dpi_awareness() -> None:
    if platform.system().lower() != "windows":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
        except Exception:
            pass


def _guard_pythonw_streams() -> None:
    """When launched via Windows pythonw.exe, sys.stdout/sys.stderr are None; bind to devnull so uvicorn never crashes."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _make_local_session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # Never route 127.0.0.1 through system proxy!
    return s


def ensure_web_backend(host: str, port: int, auto_start: bool = True) -> bool:
    """Check if local FastAPI Web server is up; if not and `auto_start`, boot uvicorn in background daemon thread."""
    base_url = f"http://{host}:{port}"
    sess = _make_local_session()
    try:
        r = sess.get(f"{base_url}/api/health", timeout=0.6)
        if r.status_code == 200:
            return True
    except Exception:
        pass

    if not auto_start:
        return False

    def _run_uvicorn() -> None:
        import uvicorn

        _guard_pythonw_streams()
        uvicorn.run("etf_t.web.app:app", host=host, port=port, log_config=None, access_log=False)

    t = threading.Thread(target=_run_uvicorn, name="etf-web-backend", daemon=True)
    t.start()

    for _ in range(40):
        time.sleep(0.2)
        try:
            r = sess.get(f"{base_url}/api/health", timeout=0.5)
            if r.status_code == 200:
                return True
        except Exception:
            continue
    return False


class FloatingEtfMonitor:
    """Frameless always-on-top multi-ETF desktop monitor with stealth corner-dot double-click hide."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8050, auto_web: bool = True) -> None:
        import tkinter as tk

        _enable_windows_dpi_awareness()

        self.tk = tk
        self.host = host
        self.port = port
        self.base_url = f"http://{host}:{port}"
        self.auto_web = auto_web

        self.ui_state = load_ui_state()
        self.audio_enabled = bool(self.ui_state.get("audio_enabled", True))
        self.alpha = float(self.ui_state.get("alpha", 0.93))
        self.refresh_sec = int(self.ui_state.get("refresh_sec", 5))
        self.is_hidden = False
        self.running = True

        self.seen_alert_keys: Set[str] = set()
        self.alert_flash_until: Dict[str, tuple[float, str]] = {}
        self.dot_flash_until: float = 0.0
        self.dot_flash_color: str = COLORS["dot_idle"]

        self._data_queue: queue.Queue[Dict[str, Any]] = queue.Queue(maxsize=4)
        self._poll_wake = threading.Event()
        self._local_sess = _make_local_session()
        self._initial_seed_done = False

        # Drag tracking
        self._drag_origin = (0, 0)
        self._drag_moved = False
        self._dot_drag_origin = (0, 0)
        self._dot_drag_moved = False

        # Fonts tailored for crisp Windows 10/11 readability
        sys_name = platform.system().lower()
        ui_family = "Microsoft YaHei UI" if sys_name == "windows" else ("PingFang SC" if sys_name == "darwin" else "Sans")
        mono_family = "Consolas" if sys_name == "windows" else ("Menlo" if sys_name == "darwin" else "Monospace")
        self.font_title = (ui_family, 9, "bold")
        self.font_sm = (ui_family, 8)
        self.font_row = (ui_family, 9)
        self.font_row_bold = (ui_family, 9, "bold")
        self.font_num = (mono_family, 9, "bold")
        self.font_num_sm = (mono_family, 8)

        # Build main floating window
        self.root = tk.Tk()
        self.root.title("ETF做T桌面悬浮监控")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", self.alpha)
        self.root.configure(bg=COLORS["border"])

        self.outer = tk.Frame(self.root, bg=COLORS["bg"], bd=0, highlightthickness=0)
        self.outer.pack(fill="both", expand=True, padx=1, pady=1)

        self._build_header()
        self._build_table_area()
        self._build_footer()
        self._build_context_menu()
        self._build_stealth_dot()
        self._restore_initial_position()

        # Bind drag & double-click hide on container frames
        self._bind_drag_and_hide(self.outer)
        self._bind_drag_and_hide(self.header_frame)
        self._bind_drag_and_hide(self.title_lbl)
        self._bind_drag_and_hide(self.huijin_lbl)
        self._bind_drag_and_hide(self.vol_lbl)
        self._bind_drag_and_hide(self.status_lbl)
        self._bind_drag_and_hide(self.table_frame)
        self._bind_drag_and_hide(self.footer_lbl)

        # Seed existing alerts for today and start background worker thread
        self._worker = threading.Thread(target=self._poll_loop, name="etf-float-poller", daemon=True)
        self._worker.start()

        self.root.after(150, self._drain_queue)
        self.root.after(500, self._tick_flash_animations)

    def _build_header(self) -> None:
        tk = self.tk
        self.header_frame = tk.Frame(self.outer, bg=COLORS["bg_header"], padx=8, pady=5)
        self.header_frame.pack(fill="x")

        self.live_dot_lbl = tk.Label(self.header_frame, text="●", fg=COLORS["warn"], bg=COLORS["bg_header"], font=self.font_sm)
        self.live_dot_lbl.pack(side="left")

        self.title_lbl = tk.Label(
            self.header_frame,
            text=" ETF做T悬浮监控",
            fg=COLORS["fg"],
            bg=COLORS["bg_header"],
            font=self.font_title,
        )
        self.title_lbl.pack(side="left")

        self.huijin_lbl = tk.Label(
            self.header_frame,
            text="  连接后台中…",
            fg=COLORS["muted"],
            bg=COLORS["bg_header"],
            font=self.font_sm,
        )
        self.huijin_lbl.pack(side="left", padx=(6, 4))

        self.vol_lbl = tk.Label(
            self.header_frame,
            text="",
            fg=COLORS["muted"],
            bg=COLORS["bg_header"],
            font=self.font_sm,
            padx=4,
        )
        self.vol_lbl.pack(side="left", padx=(2, 6))

        # Right-aligned compact action buttons (do NOT trigger double-click hide)
        btn_cfg = {
            "bg": "#272d39",
            "fg": COLORS["fg"],
            "activebackground": "#353e4f",
            "activeforeground": "#ffffff",
            "bd": 0,
            "padx": 5,
            "pady": 1,
            "font": self.font_sm,
            "cursor": "hand2",
            "takefocus": 0,
        }

        self.close_btn = tk.Button(self.header_frame, text="×", command=self.quit_app, **{**btn_cfg, "fg": "#ff7b7b"})
        self.close_btn.pack(side="right", padx=(3, 0))

        self.hide_btn = tk.Button(self.header_frame, text="—", command=self.hide_to_dot, **btn_cfg)
        self.hide_btn.pack(side="right", padx=(3, 0))

        self.web_btn = tk.Button(self.header_frame, text="Web", command=self.open_web, **{**btn_cfg, "fg": COLORS["accent"]})
        self.web_btn.pack(side="right", padx=(3, 0))

        self.sync_btn = tk.Button(self.header_frame, text="同步AI", command=self.sync_plan_now, **{**btn_cfg, "fg": COLORS["warn"]})
        self.sync_btn.pack(side="right", padx=(3, 0))

        self.alpha_btn = tk.Button(self.header_frame, text="透", command=self.cycle_alpha, **btn_cfg)
        self.alpha_btn.pack(side="right", padx=(3, 0))

        self.freq_btn = tk.Button(self.header_frame, text=self._freq_label(), command=self.cycle_refresh, **btn_cfg)
        self.freq_btn.pack(side="right", padx=(3, 0))

        self.test_snd_btn = tk.Button(self.header_frame, text="试听", command=self.test_sound, **btn_cfg)
        self.test_snd_btn.pack(side="right", padx=(3, 0))

        self.audio_btn = tk.Button(self.header_frame, text="🔔" if self.audio_enabled else "🔕", command=self.toggle_audio, **btn_cfg)
        self.audio_btn.pack(side="right", padx=(3, 0))

        self.status_lbl = tk.Label(self.header_frame, text="", fg=COLORS["muted"], bg=COLORS["bg_header"], font=self.font_num_sm)
        self.status_lbl.pack(side="right", padx=(4, 6))

    def _build_table_area(self) -> None:
        tk = self.tk
        # Column header strip
        self.col_head = tk.Frame(self.outer, bg="#191d25", padx=8, pady=3)
        self.col_head.pack(fill="x")
        cols = [
            ("标的 (持仓/自选)", 18, "w"),
            ("现价 / 涨跌%", 15, "e"),
            ("做T卖出(高抛)", 17, "e"),
            ("做T买入(低吸/接回)", 17, "e"),
            ("AI指引 / 实时信号", 20, "w"),
        ]
        for txt, width, anchor in cols:
            lbl = tk.Label(
                self.col_head,
                text=txt,
                width=width,
                anchor=anchor,
                fg=COLORS["muted"],
                bg="#191d25",
                font=self.font_sm,
            )
            lbl.pack(side="left", padx=2)
            self._bind_drag_and_hide(lbl)
        self._bind_drag_and_hide(self.col_head)

        self.table_frame = tk.Frame(self.outer, bg=COLORS["bg"], padx=6, pady=2)
        self.table_frame.pack(fill="both", expand=True)
        self._row_widgets: List[Dict[str, Any]] = []

        self.empty_lbl = tk.Label(
            self.table_frame,
            text="正在拉取实时行情与做T点位…",
            fg=COLORS["muted"],
            bg=COLORS["bg"],
            font=self.font_row,
            pady=10,
        )
        self.empty_lbl.pack(fill="x")
        self._bind_drag_and_hide(self.empty_lbl)

    def _build_footer(self) -> None:
        tk = self.tk
        self.footer_lbl = tk.Label(
            self.outer,
            text="双击任意行或标题隐藏至角落小圆点 · 拖动移位 · 右键菜单",
            fg="#677185",
            bg=COLORS["bg"],
            font=self.font_sm,
            anchor="w",
            padx=8,
            pady=3,
        )
        self.footer_lbl.pack(fill="x")

    def _build_context_menu(self) -> None:
        tk = self.tk
        self.menu = tk.Menu(self.root, tearoff=0, bg="#222732", fg=COLORS["fg"], activebackground="#343d4e", activeforeground="#ffffff")
        self.menu.add_command(label="隐藏为角落小圆点（双击）", command=self.hide_to_dot)
        self.menu.add_command(label="同步最新 AI 交易指引", command=self.sync_plan_now)
        self.menu.add_command(label="打开完整 Web 看板", command=self.open_web)
        self.menu.add_separator()
        self.menu.add_command(label="刷新频率：2秒", command=lambda: self.set_refresh(2))
        self.menu.add_command(label="刷新频率：5秒", command=lambda: self.set_refresh(5))
        self.menu.add_command(label="刷新频率：15秒", command=lambda: self.set_refresh(15))
        self.menu.add_command(label="暂停自动刷新", command=lambda: self.set_refresh(0))
        self.menu.add_separator()
        self.menu.add_command(label="透明度：93%（清晰）", command=lambda: self.set_alpha(0.93))
        self.menu.add_command(label="透明度：80%（半透）", command=lambda: self.set_alpha(0.80))
        self.menu.add_command(label="透明度：65%（低调）", command=lambda: self.set_alpha(0.65))
        self.menu.add_separator()
        self.menu.add_command(label="试听提示音", command=self.test_sound)
        self.menu.add_command(label="开关声音提醒", command=self.toggle_audio)
        self.menu.add_separator()
        self.menu.add_command(label="退出悬浮窗", command=self.quit_app)

        self.dot_menu = tk.Menu(self.root, tearoff=0, bg="#222732", fg=COLORS["fg"], activebackground="#343d4e", activeforeground="#ffffff")
        self.dot_menu.add_command(label="展开 ETF 悬浮窗（双击小圆点）", command=self.show_from_dot)
        self.dot_menu.add_command(label="同步最新 AI 交易指引", command=self.sync_plan_now)
        self.dot_menu.add_command(label="打开完整 Web 看板", command=self.open_web)
        self.dot_menu.add_command(label="开关声音提醒", command=self.toggle_audio)
        self.dot_menu.add_separator()
        self.dot_menu.add_command(label="退出悬浮窗", command=self.quit_app)

    def _build_stealth_dot(self) -> None:
        """Create the tiny unobtrusive draggable corner dot shown while hidden."""
        tk = self.tk
        key_bg = "#010203"
        self.dot_win = tk.Toplevel(self.root)
        self.dot_win.overrideredirect(True)
        self.dot_win.attributes("-topmost", True)
        self.dot_win.attributes("-alpha", 0.72)
        self.dot_win.configure(bg=key_bg)
        if platform.system().lower() == "windows":
            try:
                self.dot_win.attributes("-transparentcolor", key_bg)
            except Exception:
                pass
        self.dot_win.geometry("18x18")
        self.dot_win.withdraw()

        self.dot_canvas = tk.Canvas(self.dot_win, width=18, height=18, bg=key_bg, highlightthickness=0, cursor="hand2")
        self.dot_canvas.pack(fill="both", expand=True)
        self.dot_oval = self.dot_canvas.create_oval(2, 2, 16, 16, fill=COLORS["dot_idle"], outline=COLORS["dot_ring"], width=1.2)

        self.dot_canvas.bind("<ButtonPress-1>", self._on_dot_press)
        self.dot_canvas.bind("<B1-Motion>", self._on_dot_motion)
        self.dot_canvas.bind("<ButtonRelease-1>", self._on_dot_release)
        self.dot_canvas.bind("<Double-Button-1>", lambda _e: self.show_from_dot())
        self.dot_canvas.bind("<Button-3>", self._show_dot_menu)

    def _restore_initial_position(self) -> None:
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w = max(690, self.root.winfo_reqwidth())
        h = max(110, self.root.winfo_reqheight())

        x = self.ui_state.get("x")
        y = self.ui_state.get("y")
        if x is None or y is None or x < -50 or x > sw - 60 or y < 0 or y > sh - 60:
            x = max(16, sw - w - 24)
            y = 48
        self.root.geometry(f"+{int(x)}+{int(y)}")

        dx = self.ui_state.get("dot_x")
        dy = self.ui_state.get("dot_y")
        if dx is None or dy is None or dx < 0 or dx > sw - 18 or dy < 0 or dy > sh - 18:
            dx = sw - 34
            dy = sh - 86
        self.dot_win.geometry(f"18x18+{int(dx)}+{int(dy)}")

    def _bind_drag_and_hide(self, widget: Any) -> None:
        widget.bind("<ButtonPress-1>", self._on_main_press)
        widget.bind("<B1-Motion>", self._on_main_motion)
        widget.bind("<ButtonRelease-1>", self._on_main_release)
        widget.bind("<Double-Button-1>", self._on_main_double_click)
        widget.bind("<Button-3>", self._show_main_menu)

    def _on_main_press(self, event: Any) -> None:
        self._drag_origin = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())
        self._drag_moved = False

    def _on_main_motion(self, event: Any) -> None:
        nx = event.x_root - self._drag_origin[0]
        ny = event.y_root - self._drag_origin[1]
        if not self._drag_moved and abs(nx - self.root.winfo_x()) <= 4 and abs(ny - self.root.winfo_y()) <= 4:
            return
        self._drag_moved = True
        self.root.geometry(f"+{nx}+{ny}")

    def _on_main_release(self, _event: Any) -> None:
        if self._drag_moved:
            self.ui_state["x"] = self.root.winfo_x()
            self.ui_state["y"] = self.root.winfo_y()
            save_ui_state(self.ui_state)

    def _on_main_double_click(self, _event: Any) -> None:
        if not self._drag_moved:
            self.hide_to_dot()

    def _on_dot_press(self, event: Any) -> None:
        self._dot_drag_origin = (event.x_root - self.dot_win.winfo_x(), event.y_root - self.dot_win.winfo_y())
        self._dot_drag_moved = False

    def _on_dot_motion(self, event: Any) -> None:
        nx = event.x_root - self._dot_drag_origin[0]
        ny = event.y_root - self._dot_drag_origin[1]
        if not self._dot_drag_moved and abs(nx - self.dot_win.winfo_x()) <= 4 and abs(ny - self.dot_win.winfo_y()) <= 4:
            return
        self._dot_drag_moved = True
        self.dot_win.geometry(f"18x18+{nx}+{ny}")

    def _on_dot_release(self, _event: Any) -> None:
        if self._dot_drag_moved:
            self.ui_state["dot_x"] = self.dot_win.winfo_x()
            self.ui_state["dot_y"] = self.dot_win.winfo_y()
            save_ui_state(self.ui_state)

    def _show_main_menu(self, event: Any) -> None:
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def _show_dot_menu(self, event: Any) -> None:
        try:
            self.dot_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.dot_menu.grab_release()

    def hide_to_dot(self) -> None:
        if self.is_hidden:
            return
        self.ui_state["x"] = self.root.winfo_x()
        self.ui_state["y"] = self.root.winfo_y()
        save_ui_state(self.ui_state)
        self.is_hidden = True
        self.root.withdraw()
        self.dot_win.deiconify()
        self.dot_win.attributes("-topmost", True)

    def show_from_dot(self) -> None:
        if not self.is_hidden:
            return
        self.is_hidden = False
        self.dot_win.withdraw()
        self.root.deiconify()
        self.root.attributes("-topmost", True)

    def _freq_label(self) -> str:
        return "暂停" if self.refresh_sec <= 0 else f"{self.refresh_sec}s"

    def set_refresh(self, sec: int) -> None:
        self.refresh_sec = int(sec)
        self.ui_state["refresh_sec"] = self.refresh_sec
        save_ui_state(self.ui_state)
        self.freq_btn.configure(text=self._freq_label())
        self._poll_wake.set()

    def cycle_refresh(self) -> None:
        order = [2, 5, 15, 0]
        idx = order.index(self.refresh_sec) if self.refresh_sec in order else 1
        self.set_refresh(order[(idx + 1) % len(order)])

    def set_alpha(self, val: float) -> None:
        self.alpha = max(0.55, min(1.0, float(val)))
        self.ui_state["alpha"] = self.alpha
        save_ui_state(self.ui_state)
        self.root.attributes("-alpha", self.alpha)

    def cycle_alpha(self) -> None:
        steps = [0.93, 0.80, 0.65]
        cur_idx = min(range(len(steps)), key=lambda i: abs(steps[i] - self.alpha))
        self.set_alpha(steps[(cur_idx + 1) % len(steps)])

    def toggle_audio(self) -> None:
        self.audio_enabled = not self.audio_enabled
        self.ui_state["audio_enabled"] = self.audio_enabled
        save_ui_state(self.ui_state)
        self.audio_btn.configure(text="🔔" if self.audio_enabled else "🔕")
        if self.audio_enabled:
            play_chime("test")

    def test_sound(self) -> None:
        play_chime("test")

    def open_web(self) -> None:
        webbrowser.open(self.base_url)

    def sync_plan_now(self) -> None:
        """Trigger immediate conflict-free sync of AI daily plan from GitHub without blocking UI."""
        self.footer_lbl.configure(text="正在同步远端最新 AI 交易指引…", fg=COLORS["warn"])

        def _do() -> None:
            try:
                r = self._local_sess.post(f"{self.base_url}/api/daily-plan/sync", timeout=14.0)
                if r.status_code == 200:
                    msg = (r.json().get("sync") or {}).get("last_message") or "同步完成"
                    self.root.after(0, lambda m=msg: self.footer_lbl.configure(text=f"AI指引同步: {m} · 双击隐藏", fg=COLORS["down"]))
                    self._poll_wake.set()
                else:
                    self.root.after(0, lambda: self.footer_lbl.configure(text=f"同步失败 HTTP {r.status_code}", fg=COLORS["up"]))
            except Exception as exc:
                self.root.after(0, lambda e=type(exc).__name__: self.footer_lbl.configure(text=f"同步异常: {e}", fg=COLORS["up"]))

        threading.Thread(target=_do, daemon=True, name="float-plan-sync").start()

    def quit_app(self) -> None:
        self.running = False
        self._poll_wake.set()
        try:
            if not self.is_hidden:
                self.ui_state["x"] = self.root.winfo_x()
                self.ui_state["y"] = self.root.winfo_y()
            save_ui_state(self.ui_state)
        except Exception:
            pass
        self.root.destroy()

    def _seed_today_alerts(self) -> None:
        today = dt.date.today().isoformat()
        try:
            r = self._local_sess.get(f"{self.base_url}/api/alerts/{today}", timeout=3.0)
            if r.status_code == 200:
                for a in r.json().get("alerts") or []:
                    k = a.get("signal_key")
                    if k:
                        self.seen_alert_keys.add(str(k))
        except Exception:
            pass

    def _persist_alert_async(self, row: Dict[str, Any], sig: Dict[str, Any]) -> None:
        def _send() -> None:
            try:
                self._local_sess.post(
                    f"{self.base_url}/api/alerts/log",
                    json={
                        "date": str(row.get("update_time") or "")[:10] or dt.date.today().isoformat(),
                        "time": dt.datetime.now().strftime("%H:%M:%S"),
                        "code": row["code"],
                        "name": row.get("name", ""),
                        "signal_key": sig["signal_key"],
                        "side": sig["side"],
                        "title": sig.get("title") or sig.get("badge", ""),
                        "price": sig.get("price") or row.get("price"),
                        "reason": sig.get("reason", ""),
                        "flow_tag": row.get("flow_tag", ""),
                    },
                    timeout=3.0,
                )
            except Exception:
                pass

        threading.Thread(target=_send, daemon=True).start()

    def _poll_loop(self) -> None:
        ok = ensure_web_backend(self.host, self.port, auto_start=self.auto_web)
        if ok:
            self._seed_today_alerts()

        while self.running:
            if self.refresh_sec <= 0:
                self._poll_wake.wait(timeout=1.0)
                self._poll_wake.clear()
                continue

            t0 = time.time()
            try:
                resp = self._local_sess.get(f"{self.base_url}/api/float-feed", timeout=9.0)
                if resp.status_code == 200:
                    payload = resp.json()
                    payload["_elapsed_ms"] = round((time.time() - t0) * 1000)
                    payload["_error"] = None
                else:
                    payload = {"_error": f"HTTP {resp.status_code}"}
            except Exception as exc:
                payload = {"_error": f"{type(exc).__name__}"}

            # Keep latest payload in queue
            while not self._data_queue.empty():
                try:
                    self._data_queue.get_nowait()
                except queue.Empty:
                    break
            try:
                self._data_queue.put_nowait(payload)
            except queue.Full:
                pass

            self._poll_wake.wait(timeout=max(1.5, float(self.refresh_sec)))
            self._poll_wake.clear()

    def _ensure_row_count(self, n: int) -> None:
        tk = self.tk
        if n > 0 and self.empty_lbl.winfo_ismapped():
            self.empty_lbl.pack_forget()
        elif n == 0 and not self.empty_lbl.winfo_ismapped():
            self.empty_lbl.configure(text="暂无持仓/自选，点击右上角「Web」添加ETF")
            self.empty_lbl.pack(fill="x")

        while len(self._row_widgets) > n:
            rw = self._row_widgets.pop()
            rw["frame"].destroy()

        while len(self._row_widgets) < n:
            idx = len(self._row_widgets)
            bg = COLORS["bg_row"] if idx % 2 == 0 else COLORS["bg_row_alt"]
            fr = tk.Frame(self.table_frame, bg=bg, padx=4, pady=4)
            fr.pack(fill="x", pady=1)

            c_name = tk.Label(fr, width=18, anchor="w", bg=bg, fg=COLORS["fg"], font=self.font_row_bold)
            c_price = tk.Label(fr, width=15, anchor="e", bg=bg, fg=COLORS["fg"], font=self.font_num)
            c_sell = tk.Label(fr, width=17, anchor="e", bg=bg, fg=COLORS["down"], font=self.font_num)
            c_buy = tk.Label(fr, width=17, anchor="e", bg=bg, fg=COLORS["up"], font=self.font_num)
            c_sig = tk.Label(fr, width=20, anchor="w", bg=bg, fg=COLORS["muted"], font=self.font_sm)

            for w in (c_name, c_price, c_sell, c_buy, c_sig):
                w.pack(side="left", padx=2)
                self._bind_drag_and_hide(w)
            self._bind_drag_and_hide(fr)

            self._row_widgets.append(
                {
                    "frame": fr,
                    "base_bg": bg,
                    "name": c_name,
                    "price": c_price,
                    "sell": c_sell,
                    "buy": c_buy,
                    "sig": c_sig,
                }
            )

    def _render_feed(self, data: Dict[str, Any]) -> None:
        if data.get("_error"):
            self.live_dot_lbl.configure(fg=COLORS["up"])
            self.status_lbl.configure(text=f"重连({data['_error']})")
            return

        ms = data.get("_elapsed_ms", 0)
        self.live_dot_lbl.configure(fg=COLORS["down"])
        self.status_lbl.configure(text=f"{data.get('updated_at', '')} · {ms}ms")

        h_short = data.get("huijin_short") or ""
        h_tone = data.get("huijin_tone", "neutral")
        h_color = COLORS["up"] if h_tone == "bull" else (COLORS["warn"] if h_tone in ("warm", "warn") else COLORS["muted"])
        if h_short:
            self.huijin_lbl.configure(text=f"  {h_short}", fg=h_color)

        vp = data.get("market_volume_pacing") or {}
        v_badge = str(vp.get("hud_badge") or "")
        v_tone = str(vp.get("tone") or "neutral")
        if v_badge:
            if v_tone == "warn_shrink":
                self.vol_lbl.configure(text=v_badge, fg="#ffcf6b", bg="#3d2b12")
            elif v_tone == "caution_shrink":
                self.vol_lbl.configure(text=v_badge, fg=COLORS["warn"], bg="#2b2416")
            elif v_tone == "bull_expand":
                self.vol_lbl.configure(text=v_badge, fg="#ff8585", bg="#381d22")
            else:
                self.vol_lbl.configure(text=v_badge, fg=COLORS["muted"], bg=COLORS["bg_header"])
        else:
            self.vol_lbl.configure(text="", bg=COLORS["bg_header"])

        ps = data.get("plan_summary") or {}
        if ps.get("total_rules"):
            tr_n = int(ps.get("triggered") or 0)
            ap_n = int(ps.get("approaching") or 0)
            cap_p = ps.get("position_cap_pct")
            cap_s = f"仓位上限{cap_p}% · " if cap_p is not None else ""
            stat_s = f"⚡已触发{tr_n}条!" if tr_n else (f"接近{ap_n}条" if ap_n else f"{ps['total_rules']}条监控中")
            f_col = COLORS["up"] if tr_n else (COLORS["warn"] if ap_n else "#7d889c")
            self.footer_lbl.configure(
                text=f"AI指引 {ps.get('trade_date', '')} {ps.get('session_tag', '')} · {cap_s}{stat_s} · 双击隐藏",
                fg=f_col,
            )

        items = data.get("items") or []
        self._ensure_row_count(len(items))

        now = time.time()
        for idx, row in enumerate(items):
            rw = self._row_widgets[idx]
            code = row["code"]
            short_name = str(row.get("name") or "")[:6]
            pos_tag = row.get("pos_tag", "")
            price = float(row.get("price") or 0.0)
            pct = float(row.get("pct_chg") or 0.0)
            tl = row.get("t_levels") or {}
            sig = row.get("signal")

            # Trigger sound + flash + persistent log on new valid T / AI Plan signals (strictly T+1 filtered)
            if sig and sig.get("signal_key"):
                skey = str(sig["signal_key"])
                if skey not in self.seen_alert_keys:
                    self.seen_alert_keys.add(skey)
                    side = str(sig.get("side") or "warn")
                    if self._initial_seed_done:
                        if self.audio_enabled:
                            if sig.get("sound_kind"):
                                play_chime(str(sig["sound_kind"]))
                            elif sig.get("is_plan"):
                                aside = str(sig.get("action_side") or side)
                                chime_k = "plan_stop" if aside == "stop" else ("plan_sell" if aside == "sell" else "plan_buy")
                                play_chime(chime_k)
                            else:
                                play_chime(side)
                        self.alert_flash_until[code] = (now + 10.0 if sig.get("is_plan") else now + 8.0, side)
                        self.dot_flash_until = now + (14.0 if sig.get("is_plan") else 10.0)
                        self.dot_flash_color = COLORS["up"] if side == "buy" else (COLORS["down"] if side == "sell" else COLORS["warn"])
                        self._persist_alert_async(row, sig)

            chg_color = COLORS["up"] if pct > 0 else (COLORS["down"] if pct < 0 else COLORS["fg"])
            rw["name"].configure(text=f"{code} {short_name} [{pos_tag}]")
            rw["price"].configure(text=f"{price:.3f} {pct:+.2f}%" if price > 0 else "--", fg=chg_color)

            sp = tl.get("sell_price")
            s_dist = tl.get("sell_dist_pct")
            if sp is not None:
                sd_txt = f"({s_dist:+.1f}%)" if s_dist is not None else ""
                rw["sell"].configure(text=f"卖{sp:.3f}{sd_txt}", fg=COLORS["down"])
            else:
                rw["sell"].configure(text=tl.get("sell_label", "空仓不卖"), fg="#5d6678")

            bp = tl.get("buy_price")
            b_dist = tl.get("buy_dist_pct")
            if bp is not None:
                bd_txt = f"({b_dist:+.1f}%)" if b_dist is not None else ""
                rw["buy"].configure(text=f"买{bp:.3f}{bd_txt}", fg=COLORS["up"])
            else:
                rw["buy"].configure(text="--", fg="#5d6678")

            if sig:
                side = sig.get("side")
                s_col = COLORS["down"] if side == "sell" else (COLORS["up"] if side == "buy" else COLORS["warn"])
                rw["sig"].configure(text=str(sig.get("badge", ""))[:18], fg=s_col)
            else:
                p_hint = str(row.get("plan_hint") or "")
                if p_hint:
                    p_col = COLORS["warn"] if p_hint.startswith("接近") else "#9ca8bc"
                    rw["sig"].configure(text=p_hint[:18], fg=p_col)
                else:
                    main_w = float(row.get("leaders_main_net_wan") or 0.0)
                    f_txt = f"主力{main_w:+.0f}万" if abs(main_w) >= 1.0 else (row.get("m5_status") or "待机")
                    rw["sig"].configure(text=f_txt[:16], fg=COLORS["muted"])

            # Row background flash if recently triggered
            flash = self.alert_flash_until.get(code)
            row_bg = rw["base_bg"]
            if flash and now < flash[0]:
                side = flash[1]
                row_bg = COLORS["bg_flash_buy"] if side == "buy" else (COLORS["bg_flash_sell"] if side == "sell" else COLORS["bg_flash_warn"])
            rw["frame"].configure(bg=row_bg)
            for k in ("name", "price", "sell", "buy", "sig"):
                rw[k].configure(bg=row_bg)

        self._initial_seed_done = True

    def _drain_queue(self) -> None:
        if not self.running:
            return
        try:
            while True:
                payload = self._data_queue.get_nowait()
                self._render_feed(payload)
        except queue.Empty:
            pass
        self.root.after(150, self._drain_queue)

    def _tick_flash_animations(self) -> None:
        if not self.running:
            return
        now = time.time()
        if self.is_hidden:
            if now < self.dot_flash_until:
                blink = int(now * 2) % 2 == 0
                fill = self.dot_flash_color if blink else COLORS["dot_idle"]
                self.dot_canvas.itemconfig(self.dot_oval, fill=fill)
                self.dot_win.attributes("-alpha", 0.95)
            else:
                self.dot_canvas.itemconfig(self.dot_oval, fill=COLORS["dot_idle"])
                self.dot_win.attributes("-alpha", 0.72)
        self.root.after(450, self._tick_flash_animations)

    def run(self) -> None:
        self.root.mainloop()


def launch_float_monitor(host: str = "127.0.0.1", port: int = 8050, auto_web: bool = True) -> None:
    app = FloatingEtfMonitor(host=host, port=port, auto_web=auto_web)
    app.run()


def main() -> None:
    parser = argparse.ArgumentParser(description="A股ETF Windows 置顶桌面悬浮监控窗（保留Web端，双击隐藏为小圆点）")
    parser.add_argument("--host", default="127.0.0.1", help="本地 Web 后台地址 (默认 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8050, help="本地 Web 后台端口 (默认 8050)")
    parser.add_argument("--no-web", action="store_true", help="不自动拉起内置 Web 后台（仅连接已运行的 Web 服务）")
    args = parser.parse_args()
    launch_float_monitor(host=args.host, port=args.port, auto_web=not args.no_web)


if __name__ == "__main__":
    main()
