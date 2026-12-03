"""
ui.py — Modern Dark Studio GUI for AirSpeaker Desktop.

Theme: Dark Studio (#0F131A / #171C26 / #5B9CF6 / #3DD68C).
Tabs: Play | Serve | Party | Settings.
"""

import collections
import logging
import math
import queue
import random
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Dict, List, Optional, Set, Tuple
import urllib.error
import urllib.parse
import webbrowser

_IS_WIN = sys.platform.startswith("win")
_IS_MAC = (sys.platform == "darwin")
_IS_LINUX = sys.platform.startswith("linux")
_HOST_LABEL = "Mac" if _IS_MAC else ("Linux" if _IS_LINUX else "PC")

from version import APP_VERSION, BUILD_SHA
import updater

from win_volume import get_system_volume_and_mute, set_system_volume_and_mute

from network import (
    ControlListener,
    UDPSender,
    AudioQueue,
    list_real_adapters,
    send_control_message,
)
from protocol import (
    AUDIO_PORT,
    CONTROL_PORT,
    CODEC_PCM16,
    CODEC_OPUS,
)
from opus_codec import OpusEncoder
from audio_capture import AudioCapture, list_loopback_devices
from audio_output import (
    AudioReceiver,
    list_output_devices,
)
from equalizer import EqualizerManager, open_equalizer_dialog
from virtual_device import (
    AIRSPEAKER_VIRTUAL_SPEAKER_NAME,
    VirtualOutputRouter,
    create_airspeaker_virtual_device,
    detect_virtual_devices,
    has_airspeaker_virtual_speaker,
    open_windows_sound_settings,
    open_app_volume_settings,
    open_classic_sound_control_panel,
    remove_airspeaker_virtual_device,
)
from config import save

logger = logging.getLogger(__name__)

OPUS_BITRATES = ["10", "24", "32", "64", "96", "128", "160", "192", "256", "320"]
FRAME_SIZES_MS = ["5", "10", "20"]

# ---------------------------------------------------------------------------
# Optional tray support
# ---------------------------------------------------------------------------
try:
    import pystray
    from PIL import Image, ImageDraw, ImageTk
    _TRAY_AVAILABLE = True
except Exception as exc:
    pystray = None
    try:
        from PIL import Image, ImageDraw, ImageTk
    except Exception:
        Image = None
        ImageDraw = None
        ImageTk = None
    _TRAY_AVAILABLE = False
    logger.warning("System tray icon unavailable (%s) — running without tray", exc)

try:
    import qrcode
    _QR_AVAILABLE = True
except Exception:
    qrcode = None
    _QR_AVAILABLE = False


# ---------------------------------------------------------------------------
# Color / font constants (Unified Dark Studio)
# ---------------------------------------------------------------------------
BG = "#0F131A"              # Deep Studio Canvas
PANEL_BG = "#141922"        # Subtle Inner Surface
CARD_BG = "#171C26"         # Elevated Card Surface
INPUT_BG = "#1E2533"        # Interactive Surface / Input
BORDER_COL = "#262F3F"      # Crisp 1px Card Border
FG = "#EEF2F8"              # Primary Text
FG_MUTED = "#8E9BB0"        # Secondary / Muted Text
PRIMARY = "#5B9CF6"         # Primary Brand Accent Blue
PRIMARY_BG = "#1B3358"      # Primary Tinted Container
PRIMARY_FG = "#DCEAFF"      # Text on Primary Container
ACCENT = "#3DD68C"          # Live / Active Studio Green
ACCENT_BG = "#123828"       # Active Green Container
ACCENT_FG = "#9CF0C4"       # Text on Active Green Container
WARN = "#F5B849"            # Warning Amber
ERROR = "#F26D6D"           # Stop / Error Coral Red
ERROR_COLOR = "#F26D6D"     # Text on Error State
ERROR_BG = "#3E1B20"        # Stop / Error Container
SUCCESS = "#3DD68C"         # Live / Success Green
SUCCESS_BG = "#123828"      # Success Container
BTN_BG = "#1E2533"          # Secondary Action Button

_UI_FAMILY = "SF Pro Text" if sys.platform == "darwin" else ("Ubuntu" if sys.platform.startswith("linux") else "Segoe UI")
_MONO_FAMILY = "Menlo" if sys.platform == "darwin" else ("DejaVu Sans Mono" if sys.platform.startswith("linux") else "Consolas")
FONT_MONO = (_UI_FAMILY, 10)
FONT_MONO_BOLD = (_UI_FAMILY, 10, "bold")
FONT_MONO_LG = (_UI_FAMILY, 12, "bold")
FONT_MONO_SM = (_UI_FAMILY, 9)
FONT_UI_TITLE = (_UI_FAMILY, 13, "bold")
FONT_UI_XS = (_UI_FAMILY, 8, "bold")
FONT_METRIC = (_MONO_FAMILY, 10)
FONT_METRIC_BOLD = (_MONO_FAMILY, 10, "bold")
FONT_METRIC_SM = (_MONO_FAMILY, 9)


def _make_tray_image(size: int = 64) -> Optional["Image.Image"]:
    if Image is None or ImageDraw is None:
        return None
    try:
        from pathlib import Path
        candidates = []
        base_meipass = getattr(sys, "_MEIPASS", None)
        if base_meipass:
            candidates.append(Path(base_meipass) / "vendor" / "app_icon.png")
            candidates.append(Path(base_meipass) / "app_icon.png")
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "vendor" / "app_icon.png")
        candidates.append(exe_dir / "app_icon.png")
        src_parent = Path(__file__).resolve().parent.parent / "vendor" / "app_icon.png"
        candidates.append(src_parent)

        for cand in candidates:
            if cand.exists():
                try:
                    img = Image.open(cand).convert("RGBA")
                    return img.resize((size, size), Image.Resampling.LANCZOS)
                except Exception:
                    pass

        # Programmatic fallback: shaped transparent cyan-blue badge with bold play triangle + waves
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        s = size / 64.0
        d.ellipse([int(4 * s), int(6 * s), int(58 * s), int(60 * s)], fill=(0, 180, 235, 255))
        d.ellipse([int(14 * s), int(12 * s), int(58 * s), int(54 * s)], fill=(18, 92, 200, 255))
        d.polygon(
            [(int(21 * s), int(23 * s)), (int(21 * s), int(43 * s)), (int(37 * s), int(33 * s))],
            fill=(220, 252, 255, 255),
        )
        lw = max(2, int(round(3.0 * s)))
        d.arc([int(24 * s), int(19 * s), int(48 * s), int(45 * s)], -60, 35, fill=(205, 250, 255, 255), width=lw)
        d.arc([int(19 * s), int(13 * s), int(55 * s), int(51 * s)], -65, 35, fill=(205, 250, 255, 255), width=lw)
        return img
    except Exception:
        return None


class _QueueAdapter:
    def __init__(self, audio_queue: AudioQueue, mirror_callback: Optional[Any] = None):
        self._q = audio_queue
        self._mirror = mirror_callback

    def put_nowait(self, frame: bytes) -> None:
        self._q.put(frame)
        if self._mirror:
            try:
                self._mirror(frame)
            except Exception:
                pass

    def put(self, frame: bytes) -> None:
        self.put_nowait(frame)

    def put_latest(self, frame: bytes) -> None:
        self.put_nowait(frame)

    def qsize(self) -> int:
        return self._q.qsize()

    @property
    def capture_overflow_drops(self) -> int:
        return self._q.capture_overflow_drops


# ---------------------------------------------------------------------------
# Cross-Platform Dark Studio Button
# ---------------------------------------------------------------------------

class StudioButton(ttk.Button):
    """Cross-platform dark studio button that honors bg/fg/font on Windows, Linux, and macOS."""

    def __init__(self, master=None, **kwargs):
        self._style_name = f"StudioBtn_{id(self)}.TButton"
        self._style = ttk.Style()
        self._bg = kwargs.pop("bg", kwargs.pop("background", "#262D39"))
        self._fg = kwargs.pop("fg", kwargs.pop("foreground", FG))
        self._abg = kwargs.pop("activebackground", "#323B4B")
        self._afg = kwargs.pop("activeforeground", "#FFFFFF")
        self._font = kwargs.pop("font", FONT_MONO_BOLD)
        padx = kwargs.pop("padx", 12)
        pady = kwargs.pop("pady", 6)
        kwargs.pop("relief", None)
        kwargs.pop("bd", None)
        kwargs.pop("borderwidth", None)
        kwargs.pop("highlightthickness", None)
        self._padding = (padx, pady)
        self._sync_style()
        super().__init__(master, style=self._style_name, **kwargs)

    def _sync_style(self) -> None:
        self._style.configure(
            self._style_name,
            background=self._bg,
            foreground=self._fg,
            font=self._font,
            padding=self._padding,
            borderwidth=0,
            relief="flat",
            focusthickness=0,
        )
        self._style.map(
            self._style_name,
            background=[("active", self._abg), ("pressed", self._abg)],
            foreground=[("active", self._afg), ("pressed", self._afg)],
        )

    def configure(self, cnf=None, **kwargs):
        if cnf:
            kwargs.update(cnf)
        style_dirty = False
        if "bg" in kwargs or "background" in kwargs:
            self._bg = kwargs.pop("bg", kwargs.pop("background", self._bg))
            style_dirty = True
        if "fg" in kwargs or "foreground" in kwargs:
            self._fg = kwargs.pop("fg", kwargs.pop("foreground", self._fg))
            style_dirty = True
        if "activebackground" in kwargs:
            self._abg = kwargs.pop("activebackground")
            style_dirty = True
        if "activeforeground" in kwargs:
            self._afg = kwargs.pop("activeforeground")
            style_dirty = True
        if "font" in kwargs:
            self._font = kwargs.pop("font")
            style_dirty = True
        kwargs.pop("relief", None)
        kwargs.pop("bd", None)
        if style_dirty:
            self._sync_style()
        if kwargs:
            return super().configure(**kwargs)
        return None

    config = configure


# ---------------------------------------------------------------------------
# Main Application Window
# ---------------------------------------------------------------------------

class AirSpeakerApp:
    def __init__(self, root: tk.Tk, cfg: Dict[str, Any]):
        self.root = root
        self.cfg = cfg

        # Equalizer & Buffer syncing
        self._eq_manager = EqualizerManager(self.cfg.get("eq_settings", {}), on_change=self._on_eq_changed)
        self._buffer_val_labels: List[tk.Label] = []

        # Streaming & Engine state
        self._streaming = False
        self._normal_streaming = False
        self._party_streaming = False
        self._party_qr_photo = None
        self._pps = 0
        self._rx_pps = 0
        self._peak_level = 0.0
        self._phone_stats: dict = {}
        self._session_id = random.randint(1, 0x7FFFFFFE)
        self._config_rev = 1
        self._last_applied_rev_by_session: Dict[int, int] = {}
        self._seen_sync_ids = collections.deque(maxlen=32)
        self._suppress_sync = False
        self._is_dragging_slider = False
        self._last_local_slider_time = 0.0
        self._peer_last_seen: Dict[str, float] = {}
        self.party_join_host_cfg_var = tk.StringVar(
            value="🔒 Host Controls: PCM16 • Buffer: AUTO (30.0 ms) — Only the Party Host can change bitrate, buffer & delay"
        )
        self._delay_history = collections.deque([0.0] * 60, maxlen=60)
        self._last_graph_tick = 0.0
        self._connected_phone_name = "Waiting for phone..."
        self._last_phone_rx_pps_time: float = 0.0
        self._peer_device_playing: Dict[str, bool] = {}
        self._last_adapter_poll_time: float = 0.0
        self._last_adapter_sig: str = ""
        self.pc_self_ip_var = tk.StringVar(value="Waiting for network...")
        self.pc_listen_port_var = tk.StringVar(value=str(self.cfg.get("listen_port", AUDIO_PORT)))
        self._discovered_servers: Dict[str, Dict[str, Any]] = {}
        self._play_selected_server_ip: str = ""
        self.play_server_status_var = tk.StringVar(value="Scanning Wi-Fi for available servers...")
        self._last_play_servers_sig: str = ""
        self._last_os_vol: Optional[float] = None
        self._last_os_mute: Optional[bool] = None
        self.sync_os_vol_var = tk.BooleanVar(value=bool(self.cfg.get("sync_os_vol", True)))
        self._gain_sync_after_id: Optional[str] = None
        self._buffer_sync_after_id: Optional[str] = None
        self._save_config_after_id: Optional[str] = None
        self._sync_badge_labels: List[tk.Label] = []
        self._sync_badge_after_id: Optional[str] = None
        self._phone_audio_engine = self.cfg.get("audio_output_engine", "OBOE_LOW_LATENCY")
        self._phone_audio_fx = bool(self.cfg.get("enable_audio_effects", False))
        self._phone_exclusive_mode = self.cfg.get("exclusive_audio_mode", "MIX_WITH_OTHERS")
        self._phone_headset_disc = bool(self.cfg.get("stop_on_headset_disconnect", False))

        # Core StringVars & IntVars initialized early so all tabs can share them
        self.codec_var = tk.IntVar(value=int(self.cfg.get("codec", CODEC_PCM16)))
        self.bitrate_var = tk.StringVar(value=str(self.cfg.get("opus_bitrate_kbps", 192)))
        self.frame_ms_var = tk.StringVar(value=str(self.cfg.get("frame_ms", 5)))
        self.buffer_mode_var = tk.StringVar(value=self.cfg.get("buffer_mode", "AUTO"))
        self.custom_buffer_var = tk.DoubleVar(value=float(self.cfg.get("custom_buffer_ms", 30.0)))
        self.volume_gain_var = tk.DoubleVar(value=float(self.cfg.get("volume_gain", 1.0)))
        self.muted_var = tk.BooleanVar(value=bool(self.cfg.get("muted", False)))
        self.direction_var = tk.StringVar(value=self.cfg.get("direction", "PC_TO_PHONE"))
        self.audio_profile_var = tk.StringVar(value=self.cfg.get("audio_profile", "BALANCED"))
        self.expected_delay_var = tk.StringVar(value="")
        self.delay_header_var = tk.StringVar(value="Delay: -- ms (Est. Total: -- ms) | Target: 30.0 ms | Loss: 0")
        self._manual_ip_override: Optional[str] = None
        self._last_phone_seen_time: float = 0.0
        self.party_mode_var = tk.BooleanVar(value=False)
        self._party_view_state = "CHOOSER"
        self._party_joined_active = False
        self._party_devices: Dict[str, Dict[str, Any]] = {}  # ip -> {"name": str, "last_seen": float, "port": int}
        self._party_lock = threading.Lock()
        self.party_status_var = tk.StringVar(value="🎉 Party Mode: Waiting for devices to join...")
        self.party_join_host_ip_var = tk.StringVar(value="")
        self.party_join_port_var = tk.StringVar(value=str(AUDIO_PORT))
        self.party_join_status_var = tk.StringVar(value="🎧 Joiner Standby: Enter Party Host IP or select a discovered host")
        self.party_extend_var = tk.BooleanVar(value=False)
        self._party_extend_qr_photo = None
        self._party_relay_sock: Optional[socket.socket] = None
        self._discovered_party_hosts: Dict[str, Dict[str, Any]] = {}
        self._party_join_receiver: Optional[AudioReceiver] = None
        self._party_join_rx_pps = 0
        self._play_active: bool = False
        self._virt_provisioning_inflight: bool = False
        self._pending_serve_start_as_party: Optional[bool] = None
        self._tab_pill_buttons: Dict[str, StudioButton] = {}
        self._settings_advanced_open: bool = False
        self._party_kick_buttons: Dict[str, StudioButton] = {}
        self._party_joiners_container: Optional[tk.Frame] = None
        self._party_hosts_container: Optional[tk.Frame] = None
        self._party_empty_hosts_lbl: Optional[tk.Label] = None
        self._party_empty_joiners_lbl: Optional[tk.Label] = None

        # Audio threads & engines
        self._audio_capture: Optional[AudioCapture] = None
        self._udp_sender: Optional[UDPSender] = None
        self._phone_receiver: Optional[AudioReceiver] = None
        self._control_listener: Optional[ControlListener] = None
        self._opus_encoder: Optional[OpusEncoder] = None
        self._audio_queue: Optional[AudioQueue] = None
        self._queue_adapter: Optional[_QueueAdapter] = None

        self._tray_icon = None
        self._ui_queue: queue.Queue = queue.Queue()
        self._adapter_data: List[Dict] = []
        self._audio_devices: List[Dict] = []
        self._pc_output_devices: List[Dict] = []

        # Setup UI shell first so the window paints immediately
        self._setup_window()
        self._build_tabs()
        self._load_config_into_ui()

        # Start control listener immediately
        self._control_listener = ControlListener(
            on_beacon=self._on_beacon,
            on_stats=self._on_phone_stats,
            on_config_sync=self._on_config_sync_received,
            on_pc_announce=self._on_pc_announce,
            on_party_kick=self._on_party_kicked,
            on_config_request=self._on_config_request,
        )
        self._control_listener.start()
        self._control_listener.set_target_ip(self.ip_var.get().strip())

        # Populate network adapters, audio endpoints, and virtual devices right after first paint
        self.root.after(15, self._deferred_startup_init)

        self._schedule_ui_update()

        self._latest_update_info: Optional[Dict[str, Any]] = None
        self._downloaded_update_path: Optional[str] = None
        self._update_downloading: bool = False
        self._update_cancel_event = threading.Event()
        self.root.after(2500, self._check_updates_background)

    def _deferred_startup_init(self) -> None:
        self._refresh_adapters()
        self._refresh_audio_devices()
        self._refresh_pc_outputs()
        self._check_virtual_device_status()

    def _make_card(
        self,
        parent: tk.Misc,
        title: Optional[str] = None,
        accent: str = FG_MUTED,
        padx: int = 12,
        pady: int = 8,
        bg: str = CARD_BG,
    ) -> tk.Frame:
        card = tk.Frame(
            parent, bg=bg, highlightbackground=BORDER_COL,
            highlightthickness=1, bd=0, padx=padx, pady=pady,
        )
        if title:
            tk.Label(
                card, text=title.upper(), bg=bg, fg=accent,
                font=FONT_UI_XS, anchor="w",
            ).pack(fill="x", pady=(0, 6))
        return card

    def _build_target_buffer_card(self, parent: tk.Misc, title: str = "Buffer & Stability") -> tk.Frame:
        bf = self._make_card(parent, title=None, accent=PRIMARY, padx=12, pady=8)
        hdr_row = tk.Frame(bf, bg=CARD_BG)
        hdr_row.pack(fill="x", pady=(0, 6))
        tk.Label(
            hdr_row, text=title.upper(), bg=CARD_BG, fg=PRIMARY,
            font=FONT_UI_XS, anchor="w",
        ).pack(side="left")
        badge_lbl = tk.Label(
            hdr_row, text="○ Local only (not connected)", bg=CARD_BG, fg="#8E9BB0",
            font=FONT_UI_XS, anchor="e",
        )
        badge_lbl.pack(side="right")
        self._sync_badge_labels.append(badge_lbl)
        buf_box = tk.Frame(bf, bg=CARD_BG)
        buf_box.pack(fill="x", pady=(0, 4))
        for text, val in [("20 ms", "LOW"), ("40 ms", "MEDIUM"), ("80 ms", "HIGH"), ("Auto", "AUTO"), ("Custom", "CUSTOM")]:
            tk.Radiobutton(
                buf_box, text=text, variable=self.buffer_mode_var, value=val,
                bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, font=FONT_MONO_SM,
                activebackground=CARD_BG, activeforeground=PRIMARY,
                command=self._on_buffer_mode_changed
            ).pack(side="left", padx=(0, 10))

        custom_row = tk.Frame(bf, bg=CARD_BG)
        custom_row.pack(fill="x", pady=(2, 0))
        tk.Label(custom_row, text="Target Delay", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left")
        sc = tk.Scale(
            custom_row, from_=10.0, to=200.0, resolution=2.5, orient="horizontal",
            variable=self.custom_buffer_var, showvalue=False,
            bg=CARD_BG, fg=PRIMARY, troughcolor=INPUT_BG, highlightthickness=0, bd=0, length=210,
            command=self._on_buffer_slider_changed
        )
        sc.bind("<ButtonPress-1>", self._on_slider_press)
        sc.bind("<ButtonRelease-1>", self._on_buffer_slider_release)
        sc.pack(side="left", fill="x", expand=True, padx=(10, 8))
        lbl = tk.Label(custom_row, text=f"{self.custom_buffer_var.get():.1f} ms", bg=CARD_BG, fg=ACCENT, font=FONT_METRIC_BOLD, width=8, anchor="e")
        lbl.pack(side="right")
        self._buffer_val_labels.append(lbl)
        self.buffer_val_label = lbl
        return bf

    def _update_sync_badge(self, state: str = "idle", peer_name: str = "") -> None:
        rev = getattr(self, "_config_rev", 0)
        if peer_name:
            self._last_sync_peer_name = peer_name
        conn_name = getattr(self, "_connected_phone_name", "")
        if conn_name == "Waiting for phone...":
            conn_name = ""
        clean_peer = (
            peer_name
            or getattr(self, "_last_sync_peer_name", "")
            or conn_name
            or getattr(self, "_play_selected_server_ip", "")
            or "Peer"
        )
        prev_id = getattr(self, "_sync_badge_after_id", None)
        if prev_id is not None and hasattr(self, "root"):
            try:
                self.root.after_cancel(prev_id)
            except Exception:
                pass
            self._sync_badge_after_id = None

        if state == "synced":
            text = f"✓ Synced with {clean_peer} (Rev {rev})"
            color = "#3DD68C"
        elif state == "sending":
            text = f"↑ Syncing (Rev {rev})..."
            color = "#5B9CF6"
        else:
            text = "○ Local only (not connected)"
            color = "#8E9BB0"

        for lbl in getattr(self, "_sync_badge_labels", []):
            try:
                lbl.config(text=text, fg=color)
            except Exception:
                pass

        if state == "sending" and hasattr(self, "root") and hasattr(self.root, "after"):
            def _restore_synced() -> None:
                self._sync_badge_after_id = None
                has_peer = bool(
                    getattr(self, "_play_selected_server_ip", "")
                    or (hasattr(self, "ip_var") and self.ip_var.get().strip())
                    or getattr(self, "_party_devices", None)
                )
                self._update_sync_badge("synced" if has_peer else "disconnected", clean_peer)
            try:
                self._sync_badge_after_id = self.root.after(900, _restore_synced)
            except Exception:
                pass

    def _flash_sync_badge(self, source_name: str = "") -> None:
        AirSpeakerApp._update_sync_badge(self, "synced", source_name)

    def _build_eq_corner_button(self, parent: tk.Misc, ctx_key: str, title_label: str) -> StudioButton:
        if not hasattr(self, "_eq_corner_buttons"):
            self._eq_corner_buttons: Dict[str, StudioButton] = {}

        btn = StudioButton(
            parent,
            text="EQ",
            bg=INPUT_BG,
            fg=PRIMARY,
            activebackground=PRIMARY_BG,
            activeforeground=PRIMARY_FG,
            font=FONT_MONO_SM,
            padx=10,
            pady=4,
            cursor="hand2",
            command=lambda: open_equalizer_dialog(
                self.root, self._eq_manager, ctx_key, title_label,
                FONT_MONO_SM, FONT_MONO_BOLD, on_updated=self._on_eq_changed
            ),
        )
        self._eq_corner_buttons[ctx_key] = btn
        self._refresh_eq_button_style(ctx_key)
        return btn

    def _refresh_eq_button_style(self, ctx_key: str) -> None:
        btns = getattr(self, "_eq_corner_buttons", {})
        btn = btns.get(ctx_key)
        if btn is None:
            return
        c = self._eq_manager.get_context(ctx_key)
        on = bool(c.get("enabled", False))
        if on:
            btn.config(text="EQ ON", bg=ACCENT_BG, fg=ACCENT, activebackground="#194E38", activeforeground=ACCENT_FG)
        else:
            btn.config(text="EQ", bg=INPUT_BG, fg=PRIMARY, activebackground=PRIMARY_BG, activeforeground=PRIMARY_FG)

    def _on_eq_changed(self) -> None:
        u_ctx = self._eq_manager.get_context("universal")
        if hasattr(self, "univ_eq_tx_var"):
            self.univ_eq_tx_var.set(bool(u_ctx.get("apply_tx", False)))
        if hasattr(self, "univ_eq_rx_var"):
            self.univ_eq_rx_var.set(bool(u_ctx.get("apply_rx", False)))
        if hasattr(self, "_eq_corner_buttons"):
            for k in list(self._eq_corner_buttons.keys()):
                self._refresh_eq_button_style(k)
        if self._udp_sender:
            tx_on, tx_gains = self._eq_manager.get_effective_tx_gains(is_party_host=self._party_streaming)
            self._udp_sender.set_eq_gains(tx_on, tx_gains)
        if self._phone_receiver:
            rx_on, rx_gains = self._eq_manager.get_effective_rx_gains(is_party_join=False)
            self._phone_receiver.set_eq_gains(rx_on, rx_gains)
        if self._party_join_receiver:
            pj_on, pj_gains = self._eq_manager.get_effective_rx_gains(is_party_join=True)
            self._party_join_receiver.set_eq_gains(pj_on, pj_gains)
        self.cfg["eq_settings"] = self._eq_manager.to_dict()
        self._schedule_save_config(250)

    def _schedule_save_config(self, delay_ms: int = 250) -> None:
        if self._save_config_after_id is not None:
            try:
                self.root.after_cancel(self._save_config_after_id)
            except Exception:
                pass
        self._save_config_after_id = self.root.after(delay_ms, self._flush_scheduled_save_config)

    def _flush_scheduled_save_config(self) -> None:
        self._save_config_after_id = None
        self._save_config()

    def _on_sync_os_vol_toggled(self) -> None:
        self._last_os_vol = None
        self._last_os_mute = None
        self._schedule_save_config(150)

    def _is_active_tx_target(self, sender_ip: Optional[str]) -> bool:
        if not sender_ip:
            return False
        cur_ip = self.ip_var.get().strip()
        if sender_ip == cur_ip:
            return True
        if self._party_streaming or self.party_mode_var.get():
            with self._party_lock:
                if sender_ip in self._party_devices:
                    return True
        return False

    def _setup_window(self) -> None:
        self.root.title("AirSpeaker")
        self.root.configure(bg=BG)
        self.root.resizable(True, True)
        self.root.minsize(560, 650)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # Set window / dock icon
        try:
            if ImageTk is not None and Image is not None:
                tray_img = _make_tray_image(256)
                if tray_img is not None:
                    self._app_icon_photo = ImageTk.PhotoImage(tray_img)
                    self.root.iconphoto(True, self._app_icon_photo)
        except Exception as exc:
            logger.debug("Window icon unavailable: %s", exc)

        # Ensure Combobox dropdown listboxes use dark theme
        self.root.option_add("*TCombobox*Listbox*Background", PANEL_BG)
        self.root.option_add("*TCombobox*Listbox*Foreground", FG)
        self.root.option_add("*TCombobox*Listbox*selectBackground", PRIMARY_BG)
        self.root.option_add("*TCombobox*Listbox*selectForeground", PRIMARY_FG)

        style = ttk.Style()
        style.theme_use("default")
        style.layout("HiddenTabs.TNotebook.Tab", [])
        style.configure("HiddenTabs.TNotebook", background=BG, borderwidth=0, tabmargins=0)
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG, font=FONT_MONO)
        style.configure("TButton", background=INPUT_BG, foreground=FG,
                        font=FONT_MONO_SM, borderwidth=0, relief="flat", focusthickness=0, padding=[10, 5])
        style.map("TButton",
                  background=[("active", BORDER_COL), ("pressed", "#323D52")],
                  foreground=[("active", PRIMARY)])
        style.configure("TCombobox", fieldbackground=INPUT_BG, background=INPUT_BG,
                        foreground=FG, arrowcolor=PRIMARY, font=FONT_MONO_SM)
        style.map("TCombobox",
                  fieldbackground=[("readonly", INPUT_BG)],
                  selectbackground=[("readonly", INPUT_BG)],
                  selectforeground=[("readonly", FG)])
        style.configure("TEntry", fieldbackground=INPUT_BG, foreground=FG, font=FONT_MONO)
        style.configure("TScale", background=CARD_BG, troughcolor=INPUT_BG)
        style.configure("Vertical.TScrollbar", background=INPUT_BG, troughcolor=PANEL_BG, arrowcolor=FG_MUTED, borderwidth=0)

    def _select_tab_key(self, key: str) -> None:
        tab_map = {
            "play": self.tab_play,
            "serve": self.tab_serve,
            "party": self.tab_party,
            "settings": self.tab_settings,
        }
        target = tab_map.get(key)
        if target is not None and hasattr(self, "notebook"):
            self.notebook.select(target)
        self._sync_pill_tab_styles()

    def _sync_pill_tab_styles(self) -> None:
        if not hasattr(self, "notebook") or not hasattr(self, "_tab_pill_buttons"):
            return
        try:
            cur = str(self.notebook.select())
        except Exception:
            cur = ""
        tab_map = {
            "play": str(getattr(self, "tab_play", "")),
            "serve": str(getattr(self, "tab_serve", "")),
            "party": str(getattr(self, "tab_party", "")),
            "settings": str(getattr(self, "tab_settings", "")),
        }
        for key, btn in self._tab_pill_buttons.items():
            is_sel = (cur == tab_map.get(key))
            if is_sel:
                btn.config(
                    bg=PRIMARY, fg="#0B111A",
                    activebackground=PRIMARY, activeforeground="#0B111A",
                    font=FONT_MONO_BOLD,
                )
            else:
                btn.config(
                    bg=CARD_BG, fg=FG_MUTED,
                    activebackground=INPUT_BG, activeforeground=FG,
                    font=FONT_MONO_BOLD,
                )

    def _build_tabs(self) -> None:
        # Modern Studio Top Header + Single-Line Connection Status Pill
        title_frame = tk.Frame(self.root, bg=BG)
        title_frame.pack(fill="x", padx=14, pady=(12, 6))

        brand_row = tk.Frame(title_frame, bg=BG)
        brand_row.pack(side="left")
        tk.Label(
            brand_row, text="AirSpeaker",
            bg=BG, fg=FG, font=FONT_UI_TITLE
        ).pack(side="left")
        tk.Label(
            brand_row, text=f" v{APP_VERSION}",
            bg=BG, fg=FG_MUTED, font=FONT_MONO_SM
        ).pack(side="left", padx=(4, 0), pady=(2, 0))

        StudioButton(
            title_frame, text="?", bg=CARD_BG, fg=FG_MUTED,
            activebackground=INPUT_BG, activeforeground=FG,
            font=FONT_MONO_BOLD, padx=9, pady=3, cursor="hand2",
            command=self._show_help_dialog
        ).pack(side="right")

        # Single-line Connection Status Pill at top
        self.status_pill_frame = tk.Frame(
            title_frame, bg=CARD_BG, highlightbackground=BORDER_COL,
            highlightthickness=1, padx=10, pady=3
        )
        self.status_pill_frame.pack(side="right", padx=(8, 8))
        self.status_dot_label = tk.Label(
            self.status_pill_frame, text="●", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM
        )
        self.status_dot_label.pack(side="left", padx=(0, 6))
        self.status_var = tk.StringVar(value="Serve Idle • Play Stopped")
        self.status_label = tk.Label(
            self.status_pill_frame, textvariable=self.status_var,
            bg=CARD_BG, fg=FG, font=FONT_MONO_SM, anchor="e"
        )
        self.status_label.pack(side="left")

        # Segmented Pill Tab Bar (Play | Serve | Party | Settings)
        self.tab_bar_frame = tk.Frame(
            self.root, bg=CARD_BG, highlightbackground=BORDER_COL,
            highlightthickness=1, padx=4, pady=4
        )
        self.tab_bar_frame.pack(fill="x", padx=14, pady=(0, 8))

        for col_idx, (t_key, t_label) in enumerate([
            ("play", "Play"),
            ("serve", "Serve"),
            ("party", "Party"),
            ("settings", "Settings"),
        ]):
            self.tab_bar_frame.columnconfigure(col_idx, weight=1, uniform="pilltabs")
            pbtn = StudioButton(
                self.tab_bar_frame, text=t_label,
                bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_BOLD,
                padx=8, pady=6, cursor="hand2",
                command=lambda k=t_key: self._select_tab_key(k),
            )
            pbtn.grid(row=0, column=col_idx, sticky="ew", padx=2)
            self._tab_pill_buttons[t_key] = pbtn

        # Update notification banner (packed dynamically above tab bar when update detected)
        self.update_bar_frame = tk.Frame(
            self.root, bg=CARD_BG, highlightbackground=PRIMARY, highlightthickness=1
        )
        self.update_bar_label = tk.Label(
            self.update_bar_frame, text="", bg=CARD_BG, fg=PRIMARY, font=FONT_MONO_BOLD
        )
        self.update_bar_label.pack(side="left", padx=10, pady=4)
        self.update_bar_progress = ttk.Progressbar(self.update_bar_frame, length=120, mode="determinate")
        self.update_now_btn = StudioButton(
            self.update_bar_frame, text="Update Now", bg=ACCENT_BG, fg=ACCENT,
            font=FONT_MONO_BOLD, padx=8, pady=3, command=self._on_click_update_now
        )
        self.update_now_btn.pack(side="left", padx=4, pady=3)
        self.skip_update_btn = StudioButton(
            self.update_bar_frame, text="Skip", bg=INPUT_BG, fg=FG_MUTED,
            font=FONT_MONO_SM, padx=8, pady=3, command=self._on_click_skip_update
        )
        self.skip_update_btn.pack(side="left", padx=4, pady=3)
        self.banner_install_btn = StudioButton(
            self.update_bar_frame, text="Install Now", bg=ACCENT_BG, fg=ACCENT,
            font=FONT_MONO_BOLD, padx=8, pady=3, command=self._on_click_install_downloaded_update
        )
        self.banner_files_btn = StudioButton(
            self.update_bar_frame, text="Show File", bg=PRIMARY_BG, fg=PRIMARY_FG,
            font=FONT_MONO_BOLD, padx=8, pady=3, command=self._on_click_see_in_files
        )

        # Notebook container with hidden native tab strip (preserves tab state & events)
        self.notebook = ttk.Notebook(self.root, style="HiddenTabs.TNotebook")
        self.notebook.pack(fill="both", expand=True, padx=14, pady=(0, 12))

        self.tab_play = tk.Frame(self.notebook, bg=BG)
        self.tab_serve = tk.Frame(self.notebook, bg=BG)
        self.tab_party = tk.Frame(self.notebook, bg=BG)
        self.tab_settings = tk.Frame(self.notebook, bg=BG)

        self.notebook.add(self.tab_play, text="Play")
        self.notebook.add(self.tab_serve, text="Serve")
        self.notebook.add(self.tab_party, text="Party")
        self.notebook.add(self.tab_settings, text="Settings")

        self._build_tab_play()
        self._build_tab_serve()
        self._build_tab_party()
        self._build_tab_settings()

        # Serve is selected by default on PC startup
        self.notebook.select(self.tab_serve)
        self._sync_pill_tab_styles()
        self.root.after(400, self._auto_provision_virtual_speaker_if_needed)
        self.notebook.bind("<<NotebookTabChanged>>", self._on_notebook_tab_changed)

    # ------------------------------------------------------------------
    # TAB 1: PLAY (1-to-1 Audio Receiver on Port 5004)
    # ------------------------------------------------------------------

    def _build_tab_play(self) -> None:
        f = self.tab_play
        pad = {"padx": 0, "pady": (0, 8)}

        # 1. Primary Receiver Action Button
        self.play_rx_btn = StudioButton(
            f, text=f"Start Audio Receiver (Port {self._get_pc_listen_port()})",
            bg=ACCENT_BG, fg=ACCENT, font=FONT_MONO_BOLD,
            activebackground="#194E38", activeforeground=ACCENT_FG,
            padx=12, pady=9, cursor="hand2",
            command=self._toggle_audio_receiver,
        )
        self.play_rx_btn.pack(fill="x", pady=(0, 8))

        # 2. Output Device + Quick IP Copy + EQ Card
        rx_card = self._make_card(f, title="Audio Playback", accent=PRIMARY)
        rx_card.pack(fill="x", **pad)

        dev_row = tk.Frame(rx_card, bg=CARD_BG)
        dev_row.pack(fill="x", pady=(0, 6))
        tk.Label(dev_row, text="Output", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=8, anchor="w").pack(side="left")
        self.pc_output_combo = ttk.Combobox(dev_row, state="readonly", font=FONT_MONO_SM)
        self.pc_output_combo.pack(side="left", fill="x", expand=True, padx=(4, 6))
        self.pc_output_combo.bind("<<ComboboxSelected>>", self._on_pc_output_selected)
        StudioButton(dev_row, text="↻", bg=INPUT_BG, fg=FG_MUTED, font=FONT_MONO_SM, padx=8, pady=3, command=self._refresh_all_devices).pack(side="left", padx=(0, 6))
        self._build_eq_corner_button(dev_row, "play", "Play Equalizer").pack(side="right")

        ip_row = tk.Frame(rx_card, bg=CARD_BG)
        ip_row.pack(fill="x", pady=(0, 6))
        tk.Label(ip_row, text="Receiver", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=8, anchor="w").pack(side="left")
        tk.Label(ip_row, textvariable=self.pc_self_ip_var, bg=CARD_BG, fg=ACCENT, font=FONT_METRIC_BOLD).pack(side="left", padx=(4, 0))
        tk.Label(ip_row, text=":", bg=CARD_BG, fg=FG_MUTED, font=FONT_METRIC_BOLD).pack(side="left")
        tk.Label(ip_row, textvariable=self.pc_listen_port_var, bg=CARD_BG, fg=ACCENT, font=FONT_METRIC_BOLD).pack(side="left", padx=(0, 8))
        StudioButton(ip_row, text="Copy IP", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=8, pady=2, command=self._copy_pc_ip_port).pack(side="left")

        v_row = tk.Frame(rx_card, bg=CARD_BG)
        v_row.pack(fill="x")
        tk.Label(v_row, text="Volume", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=8, anchor="w").pack(side="left")
        self.gain_slider = tk.Scale(
            v_row, from_=0.0, to=2.0, resolution=0.02, orient="horizontal",
            variable=self.volume_gain_var, showvalue=False,
            bg=CARD_BG, fg=PRIMARY, troughcolor=INPUT_BG, highlightthickness=0, bd=0, length=200,
            command=self._on_gain_slider_changed
        )
        self.gain_slider.pack(side="left", fill="x", expand=True, padx=(4, 8))
        self.gain_slider.bind("<ButtonPress-1>", self._on_slider_press)
        self.gain_slider.bind("<ButtonRelease-1>", self._on_gain_slider_release)
        self.gain_val_label = tk.Label(v_row, text=f"{int(self.volume_gain_var.get() * 100)}%", bg=CARD_BG, fg=ACCENT, font=FONT_METRIC_BOLD, width=5, anchor="e")
        self.gain_val_label.pack(side="left", padx=(0, 6))
        self.mute_btn = StudioButton(
            v_row, text="MUTE", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=9, pady=3,
            command=self._toggle_mute
        )
        self.mute_btn.pack(side="right")

        # 3. Available Senders Card
        srv_card = self._make_card(f, title="Active Senders on Network", accent=PRIMARY)
        srv_card.pack(fill="x", **pad)

        srv_top = tk.Frame(srv_card, bg=CARD_BG)
        srv_top.pack(fill="x", pady=(0, 6))
        tk.Label(
            srv_top, textvariable=self.play_server_status_var,
            bg=CARD_BG, fg=ACCENT, font=FONT_MONO_SM, anchor="w"
        ).pack(side="left", fill="x", expand=True)
        StudioButton(srv_top, text="Connect", bg=PRIMARY_BG, fg=PRIMARY_FG, font=FONT_MONO_SM, padx=9, pady=3, command=self._on_connect_selected_play_server).pack(side="left", padx=(4, 4))
        StudioButton(srv_top, text="Disconnect", bg=INPUT_BG, fg=FG_MUTED, font=FONT_MONO_SM, padx=9, pady=3, command=self._clear_play_server_selection).pack(side="left", padx=(0, 4))
        StudioButton(
            srv_top, text="↻", bg=INPUT_BG, fg=FG_MUTED, font=FONT_MONO_SM, padx=8, pady=3,
            command=lambda: (
                self._control_listener.broadcast_announce() if self._control_listener else None,
                self._refresh_play_servers_ui(force_redraw=True),
            )
        ).pack(side="left")

        self.play_servers_listbox = tk.Listbox(
            srv_card, bg=PANEL_BG, fg=FG, selectbackground=PRIMARY_BG,
            selectforeground=PRIMARY_FG, font=FONT_MONO_SM, height=3,
            bd=0, highlightthickness=1, highlightbackground=BORDER_COL, activestyle="none"
        )
        self.play_servers_listbox.pack(fill="x", pady=(0, 6))
        self.play_servers_listbox.bind("<Double-Button-1>", lambda e: self._on_connect_selected_play_server())

        srv_manual_row = tk.Frame(srv_card, bg=CARD_BG)
        srv_manual_row.pack(fill="x")
        tk.Label(srv_manual_row, text="Direct IP", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left")
        self.play_manual_server_ip_var = tk.StringVar(value="")
        self.play_manual_server_entry = tk.Entry(
            srv_manual_row, textvariable=self.play_manual_server_ip_var, width=18,
            bg=INPUT_BG, fg=FG, insertbackground=FG, relief="flat", bd=4,
            highlightthickness=1, highlightbackground=BORDER_COL, font=FONT_METRIC_SM
        )
        self.play_manual_server_entry.pack(side="left", padx=(8, 6))
        self.play_manual_server_entry.bind("<Return>", lambda e: self._on_connect_manual_play_server())
        StudioButton(srv_manual_row, text="Connect IP", bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_SM, padx=9, pady=3, command=self._on_connect_manual_play_server).pack(side="left")

        # 4. Buffer Presets
        self._build_target_buffer_card(f, "Playout Buffer").pack(fill="x", **pad)

        # 5. Live Telemetry & Delay Graph
        tf = self._make_card(f, title="Live Telemetry", accent=FG_MUTED)
        tf.pack(fill="both", expand=True)

        tk.Label(tf, textvariable=self.delay_header_var, bg=CARD_BG, fg=PRIMARY, font=FONT_METRIC_SM, anchor="w").pack(fill="x", pady=(0, 4))
        self._delay_canvas = tk.Canvas(tf, width=480, height=64, bg=PANEL_BG, highlightthickness=1, highlightbackground=BORDER_COL)
        self._delay_canvas.pack(fill="x", pady=(0, 8))

        self.play_buf_level_var = tk.StringVar(value="-- ms")
        self.play_target_var = tk.StringVar(value=f"{self.custom_buffer_var.get():.1f} ms")
        self.play_codec_var = tk.StringVar(value="PCM16 (48kHz Stereo)")
        self.play_rx_pps_var = tk.StringVar(value="0 pps")
        self.play_underruns_var = tk.StringVar(value="0")
        self.play_lost_var = tk.StringVar(value="0 (0.0%)")
        self.play_late_var = tk.StringVar(value="0")

        grid_tf = tk.Frame(tf, bg=CARD_BG)
        grid_tf.pack(fill="both", expand=True)
        grid_tf.columnconfigure(0, weight=1, uniform="playm")
        grid_tf.columnconfigure(1, weight=1, uniform="playm")

        rows = [
            ("Buffer Level", self.play_buf_level_var),
            ("Active Target", self.play_target_var),
            ("Codec", self.play_codec_var),
            ("RX Packets", self.play_rx_pps_var),
            ("Underruns", self.play_underruns_var),
            ("Lost Packets", self.play_lost_var),
            ("Late Packets", self.play_late_var),
        ]
        for idx, (lbl, var) in enumerate(rows):
            tile = tk.Frame(grid_tf, bg=PANEL_BG, highlightbackground=BORDER_COL, highlightthickness=1, padx=8, pady=4)
            tile.grid(row=idx // 2, column=idx % 2, sticky="ew", padx=3, pady=3)
            tk.Label(tile, text=lbl, bg=PANEL_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="w").pack(side="left")
            tk.Label(tile, textvariable=var, bg=PANEL_BG, fg=ACCENT if idx < 4 else FG, font=FONT_METRIC_SM, anchor="e").pack(side="right")

    # ------------------------------------------------------------------
    # TAB 2: SERVE (1-to-1 Audio Sender on Port 5004 - Default Startup)
    # ------------------------------------------------------------------

    def _build_tab_serve(self) -> None:
        f = self.tab_serve
        pad = {"padx": 0, "pady": (0, 8)}

        # 1. Connected Receiver + Volume + Smart Target Card
        conn_card = self._make_card(f, title="Connected Receiver", accent=PRIMARY)
        conn_card.pack(fill="x", **pad)

        conn_top = tk.Frame(conn_card, bg=CARD_BG)
        conn_top.pack(fill="x", pady=(0, 8))

        conn_info = tk.Frame(conn_top, bg=CARD_BG)
        conn_info.pack(side="left", fill="x", expand=True)
        self.conn_device_name_var = tk.StringVar(value="Waiting for phone connection...")
        tk.Label(conn_info, textvariable=self.conn_device_name_var, bg=CARD_BG, fg=FG, font=FONT_MONO_LG, anchor="w").pack(fill="x")
        self.conn_device_ip_var = tk.StringVar(value="Auto-discovery active on local Wi-Fi / Hotspot")
        tk.Label(conn_info, textvariable=self.conn_device_ip_var, bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="w").pack(fill="x", pady=(2, 0))

        self._build_eq_corner_button(conn_top, "serve", "Serve Outbound Equalizer").pack(side="right", anchor="ne", padx=(8, 0))

        vol_bar_row = tk.Frame(conn_card, bg=CARD_BG)
        vol_bar_row.pack(fill="x", pady=(0, 6))
        self.conn_vol_slider = tk.Scale(
            vol_bar_row, from_=0.0, to=2.0, resolution=0.02, orient="horizontal",
            variable=self.volume_gain_var, showvalue=False,
            bg=CARD_BG, fg=PRIMARY, troughcolor=INPUT_BG,
            activebackground=PRIMARY, highlightthickness=0, bd=0,
            command=self._on_gain_slider_changed
        )
        self.conn_vol_slider.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.conn_vol_slider.bind("<ButtonPress-1>", self._on_slider_press)
        self.conn_vol_slider.bind("<ButtonRelease-1>", self._on_gain_slider_release)

        self.conn_vol_pct_label = tk.Label(
            vol_bar_row, text=f"{int(self.volume_gain_var.get() * 100)}%",
            bg=CARD_BG, fg=PRIMARY, font=FONT_METRIC_BOLD, width=5, anchor="e"
        )
        self.conn_vol_pct_label.pack(side="left", padx=(0, 6))
        self.conn_mute_icon_btn = StudioButton(
            vol_bar_row, text="🔊", bg=INPUT_BG, fg=FG,
            font=FONT_MONO, padx=8, pady=2,
            command=self._toggle_mute
        )
        self.conn_mute_icon_btn.pack(side="right")

        os_sync_row = tk.Frame(conn_card, bg=CARD_BG)
        os_sync_row.pack(fill="x", pady=(0, 6))
        os_sync_lbl = "Sync with Mac system volume" if _IS_MAC else (
            "Sync with system audio mixer" if _IS_LINUX else
            "Sync with Windows Volume Slider"
        )
        tk.Checkbutton(
            os_sync_row, text=os_sync_lbl,
            variable=self.sync_os_vol_var, bg=CARD_BG, fg=FG_MUTED,
            selectcolor=INPUT_BG, activebackground=CARD_BG, activeforeground=FG, font=FONT_MONO_SM,
            command=self._on_sync_os_vol_toggled,
        ).pack(side="left")

        target_row = tk.Frame(conn_card, bg=PANEL_BG, highlightbackground=BORDER_COL, highlightthickness=1, padx=8, pady=6)
        target_row.pack(fill="x")
        tk.Label(target_row, text="Target IP", bg=PANEL_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left")
        self.ip_var = tk.StringVar(value=self.cfg.get("phone_ip", ""))
        self.ip_entry = tk.Entry(
            target_row, textvariable=self.ip_var, width=16, bg=INPUT_BG, fg=FG,
            insertbackground=FG, relief="flat", bd=3, font=FONT_METRIC_SM
        )
        self.ip_entry.pack(side="left", padx=(8, 2))
        self.ip_entry.bind("<Return>", self._on_manual_ip_applied)
        tk.Label(target_row, text=":", bg=PANEL_BG, fg=FG_MUTED, font=FONT_METRIC_SM).pack(side="left")
        self.ip_port_var = tk.StringVar(value=str(self.cfg.get("phone_port", AUDIO_PORT)))
        self.port_entry = tk.Entry(
            target_row, textvariable=self.ip_port_var, width=6, bg=INPUT_BG, fg=FG,
            insertbackground=FG, relief="flat", bd=3, font=FONT_METRIC_SM
        )
        self.port_entry.pack(side="left", padx=(2, 6))
        self.port_entry.bind("<Return>", self._on_manual_ip_applied)
        StudioButton(target_row, text="Set Target", bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_SM, padx=8, pady=2, command=self._on_manual_ip_applied).pack(side="left")

        # Virtual Output Status & Zero-Friction Toggle Strip
        vs_strip = tk.Frame(f, bg=CARD_BG, highlightbackground=BORDER_COL, highlightthickness=1, padx=10, pady=6)
        vs_strip.pack(fill="x", **pad)
        self.use_virtual_speaker_var = tk.BooleanVar(value=bool(self.cfg.get("use_virtual_speaker", True)))
        self.serve_vs_chk = tk.Checkbutton(
            vs_strip,
            text=f"Route {_HOST_LABEL} output to Virtual Speaker (mute physical speakers)",
            variable=self.use_virtual_speaker_var,
            command=self._on_use_virtual_speaker_toggled,
            bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, activebackground=CARD_BG,
            activeforeground=FG, font=FONT_MONO_SM, bd=0, highlightthickness=0,
        )
        self.serve_vs_chk.pack(side="left")
        self.serve_vs_status_lbl = tk.Label(
            vs_strip, text="Checking virtual audio...",
            bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="e"
        )
        self.serve_vs_status_lbl.pack(side="right")
        # Kept hidden on main Serve view (auto-provisioned when Serve starts); referenced in _check_virtual_device_status
        self.serve_vs_create_btn = StudioButton(vs_strip, text="Setup Virtual Speaker", bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_SM, command=self._install_driver)

        # 2. Prominent Serve Primary Action Button
        self.start_btn = StudioButton(
            f, text=f"Start Serving Audio ({_HOST_LABEL} → Receiver)",
            bg=ACCENT_BG, fg=ACCENT, font=FONT_MONO_BOLD,
            activebackground="#194E38", activeforeground=ACCENT_FG,
            padx=12, pady=10, cursor="hand2",
            command=self._toggle_streaming,
        )
        self.start_btn.pack(fill="x", pady=(0, 8))

        # 3. Stream Profile & Codec
        qf_tab1 = self._make_card(f, title="Stream Quality & Codec", accent=PRIMARY)
        qf_tab1.pack(fill="x", **pad)

        prof_row = tk.Frame(qf_tab1, bg=CARD_BG)
        prof_row.pack(fill="x", pady=(0, 6))
        tk.Label(prof_row, text="Mode", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=7, anchor="w").pack(side="left")
        for text, val in [
            ("Quality", "QUALITY"),
            ("Gaming", "GAMING"),
            ("Balanced", "BALANCED"),
            ("Custom", "CUSTOM"),
        ]:
            tk.Radiobutton(
                prof_row, text=text, variable=self.audio_profile_var, value=val,
                bg=CARD_BG, fg=FG, selectcolor=INPUT_BG,
                font=FONT_MONO_SM, activebackground=CARD_BG, activeforeground=PRIMARY,
                command=self._on_audio_profile_selected
            ).pack(side="left", padx=(0, 10))

        cb_row = tk.Frame(qf_tab1, bg=CARD_BG)
        cb_row.pack(fill="x", pady=(0, 4))
        tk.Label(cb_row, text="Codec", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=7, anchor="w").pack(side="left")
        tk.Radiobutton(cb_row, text="Lossless PCM16", variable=self.codec_var, value=CODEC_PCM16,
                       bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, font=FONT_MONO_SM,
                       activebackground=CARD_BG, command=self._on_codec_changed).pack(side="left", padx=(0, 10))
        tk.Radiobutton(cb_row, text="Opus", variable=self.codec_var, value=CODEC_OPUS,
                       bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, font=FONT_MONO_SM,
                       activebackground=CARD_BG, command=self._on_codec_changed).pack(side="left", padx=(0, 12))

        tk.Label(cb_row, text="Bitrate", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left")
        self.bitrate_combo_tab1 = ttk.Combobox(cb_row, textvariable=self.bitrate_var, values=OPUS_BITRATES, width=5, state="readonly", font=FONT_METRIC_SM)
        self.bitrate_combo_tab1.pack(side="left", padx=(6, 4))
        self.bitrate_combo_tab1.bind("<<ComboboxSelected>>", lambda e: self._on_bitrate_changed())
        tk.Label(cb_row, text="kbps", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left")

        tk.Label(qf_tab1, textvariable=self.expected_delay_var, bg=CARD_BG, fg=PRIMARY, font=FONT_MONO_SM, anchor="w").pack(fill="x")

        # 4. Target Buffer Presets
        self._build_target_buffer_card(f, "Target Buffer").pack(fill="x", **pad)

        # 5. Live Meters & Telemetry
        status_frame = self._make_card(f, title="Live Audio & Telemetry", accent=FG_MUTED)
        status_frame.pack(fill="both", expand=True)

        level_frame = tk.Frame(status_frame, bg=CARD_BG)
        level_frame.pack(fill="x", pady=(0, 6))
        tk.Label(level_frame, text="Level", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=7, anchor="w").pack(side="left")
        self._level_canvas = tk.Canvas(level_frame, height=10, bg=PANEL_BG, highlightthickness=1, highlightbackground=BORDER_COL)
        self._level_canvas.pack(side="left", fill="x", expand=True)
        self._level_bar = self._level_canvas.create_rectangle(0, 0, 0, 10, fill=ACCENT, outline="")

        sg = tk.Frame(status_frame, bg=CARD_BG)
        sg.pack(fill="x", pady=(0, 6))
        sg.columnconfigure(0, weight=1, uniform="stat")
        sg.columnconfigure(1, weight=1, uniform="stat")

        self.pps_var = tk.StringVar(value="TX Packets: 0/s")
        self.latency_var = tk.StringVar(value="Phone Buffer: --")
        self.loss_var = tk.StringVar(value="Dropped: 0")
        self.phone_ip_var = tk.StringVar(value="Destination: --")

        for i, var in enumerate([self.pps_var, self.phone_ip_var, self.latency_var, self.loss_var]):
            tile = tk.Frame(sg, bg=PANEL_BG, highlightbackground=BORDER_COL, highlightthickness=1, padx=8, pady=4)
            tile.grid(row=i // 2, column=i % 2, sticky="ew", padx=3, pady=3)
            tk.Label(tile, textvariable=var, bg=PANEL_BG, fg=FG, font=FONT_METRIC_SM, anchor="w").pack(fill="x")

        tk.Label(status_frame, textvariable=self.delay_header_var, bg=CARD_BG, fg=PRIMARY, font=FONT_METRIC_SM, anchor="w").pack(fill="x", pady=(2, 2))
        self._serve_delay_canvas = tk.Canvas(status_frame, width=480, height=58, bg=PANEL_BG, highlightthickness=1, highlightbackground=BORDER_COL)
        self._serve_delay_canvas.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # TAB 2: Dedicated Party Mode
    # ------------------------------------------------------------------

    def _build_tab_party(self) -> None:
        f = self.tab_party
        pad = {"padx": 0, "pady": (0, 8)}

        # -------------------------------------------------------------
        # 1. STEP 1: PARTY CHOOSER (2 Clean Elevated Cards)
        # -------------------------------------------------------------
        self.party_chooser_frame = tk.Frame(f, bg=BG)
        self.party_chooser_frame.pack(fill="both", expand=True)

        chooser_wrap = tk.Frame(self.party_chooser_frame, bg=BG)
        chooser_wrap.pack(fill="both", expand=True, padx=16, pady=24)

        tk.Label(
            chooser_wrap, text="Party Mode",
            bg=BG, fg=FG, font=FONT_UI_TITLE
        ).pack(anchor="center", pady=(8, 4))
        tk.Label(
            chooser_wrap,
            text="Stream synced multi-device audio across Wi-Fi or Hotspot",
            bg=BG, fg=FG_MUTED, font=FONT_MONO_SM
        ).pack(anchor="center", pady=(0, 20))

        # Card A: Host a Party
        host_card = self._make_card(chooser_wrap, accent=ACCENT, padx=18, pady=16)
        host_card.pack(fill="x", pady=(0, 12))
        tk.Label(host_card, text="Host a Party", bg=CARD_BG, fg=FG, font=FONT_MONO_LG, anchor="w").pack(fill="x")
        tk.Label(
            host_card,
            text=f"Broadcast {_HOST_LABEL} audio to multiple phones with a scannable QR code and live peer control.",
            bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="w", justify="left", wraplength=440
        ).pack(fill="x", pady=(4, 12))
        StudioButton(
            host_card, text="Host a Party", bg=ACCENT_BG, fg=ACCENT,
            activebackground="#194E38", activeforeground=ACCENT_FG,
            font=FONT_MONO_BOLD, padx=14, pady=8, cursor="hand2",
            command=self._enter_party_host_mode
        ).pack(anchor="w")

        # Card B: Join a Party
        join_card = self._make_card(chooser_wrap, accent=PRIMARY, padx=18, pady=16)
        join_card.pack(fill="x")
        tk.Label(join_card, text="Join a Party", bg=CARD_BG, fg=FG, font=FONT_MONO_LG, anchor="w").pack(fill="x")
        tk.Label(
            join_card,
            text="Listen to a nearby host on Wi-Fi or paste a QR join link, with optional hotspot repeater.",
            bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="w", justify="left", wraplength=440
        ).pack(fill="x", pady=(4, 12))
        StudioButton(
            join_card, text="Join a Party", bg=PRIMARY_BG, fg=PRIMARY_FG,
            activebackground="#234374", activeforeground="#FFFFFF",
            font=FONT_MONO_BOLD, padx=14, pady=8, cursor="hand2",
            command=self._enter_party_join_mode
        ).pack(anchor="w")

        # -------------------------------------------------------------
        # 2. STEP 2A: HOST VIEW
        # -------------------------------------------------------------
        self.party_host_frame = tk.Frame(f, bg=BG)

        host_top_bar = tk.Frame(self.party_host_frame, bg=BG)
        host_top_bar.pack(fill="x", pady=(0, 8))
        StudioButton(
            host_top_bar, text="← Back", bg=CARD_BG, fg=FG_MUTED,
            font=FONT_MONO_SM, padx=10, pady=4, command=self._back_to_party_chooser
        ).pack(side="left")
        tk.Label(host_top_bar, text="Host Party", bg=BG, fg=FG, font=FONT_MONO_LG).pack(side="left", padx=10)
        self._build_eq_corner_button(host_top_bar, "party_host", "Party Host Equalizer").pack(side="right")

        # Prominent Start / Stop Party Broadcast CTA
        self.party_start_btn = StudioButton(
            self.party_host_frame, text="Start Party Broadcast",
            bg=ACCENT_BG, fg=ACCENT, font=FONT_MONO_BOLD,
            activebackground="#194E38", activeforeground=ACCENT_FG,
            padx=12, pady=9, cursor="hand2",
            command=self._toggle_party_broadcast,
        )
        self.party_start_btn.pack(fill="x", pady=(0, 8))

        # Side-by-Side Host IP + Scannable QR Card
        banner = self._make_card(self.party_host_frame, title="Host Address & QR Code", accent=PRIMARY, padx=12, pady=10)
        banner.pack(fill="x", **pad)

        top_host_frame = tk.Frame(banner, bg=CARD_BG)
        top_host_frame.pack(fill="x")

        host_info_left = tk.Frame(top_host_frame, bg=CARD_BG)
        host_info_left.pack(side="left", fill="both", expand=True, padx=(0, 12))

        self.party_host_ip_label = tk.Label(
            host_info_left, text="Host IP: Detecting...",
            bg=PANEL_BG, fg=ACCENT, font=FONT_METRIC_BOLD, anchor="w",
            padx=8, pady=6, highlightbackground=BORDER_COL, highlightthickness=1
        )
        self.party_host_ip_label.pack(fill="x", pady=(0, 6))

        tk.Label(
            host_info_left,
            text=f"Devices on your Wi-Fi or {_HOST_LABEL} Hotspot can auto-discover or scan the QR code.",
            bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, justify="left", anchor="w", wraplength=320
        ).pack(fill="x", pady=(0, 8))

        add_row = tk.Frame(host_info_left, bg=CARD_BG)
        add_row.pack(fill="x")
        self.party_add_ip_var = tk.StringVar(value="")
        self.party_add_ip_entry = tk.Entry(
            add_row, textvariable=self.party_add_ip_var, width=15,
            bg=INPUT_BG, fg=FG, insertbackground=FG, relief="flat", bd=3, font=FONT_METRIC_SM
        )
        self.party_add_ip_entry.pack(side="left", padx=(0, 4))
        self.party_add_ip_entry.bind("<Return>", self._on_add_party_device_manual)
        self.party_add_name_var = tk.StringVar(value="")
        tk.Entry(
            add_row, textvariable=self.party_add_name_var, width=11,
            bg=INPUT_BG, fg=FG, insertbackground=FG, relief="flat", bd=3, font=FONT_MONO_SM
        ).pack(side="left", padx=(0, 6))
        StudioButton(
            add_row, text="+ Add IP", bg=INPUT_BG, fg=PRIMARY,
            font=FONT_MONO_SM, padx=8, pady=3, command=self._on_add_party_device_manual
        ).pack(side="left")

        qr_frame = tk.Frame(top_host_frame, bg=CARD_BG)
        qr_frame.pack(side="right")
        self.party_qr_label = tk.Label(qr_frame, bg="#FFFFFF", width=112, height=112)
        self.party_qr_label.pack()
        tk.Label(qr_frame, text="Click QR to copy link", bg=CARD_BG, fg=FG_MUTED, font=FONT_UI_XS).pack(pady=(4, 0))

        # Audio Quality Card
        hqf = self._make_card(self.party_host_frame, title="Audio Quality", accent=PRIMARY)
        hqf.pack(fill="x", **pad)
        hcb_row = tk.Frame(hqf, bg=CARD_BG)
        hcb_row.pack(fill="x", pady=(0, 4))
        tk.Label(hcb_row, text="Codec", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=7, anchor="w").pack(side="left")
        tk.Radiobutton(
            hcb_row, text="Lossless PCM16", variable=self.codec_var, value=CODEC_PCM16,
            bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, font=FONT_MONO_SM,
            activebackground=CARD_BG, command=self._on_codec_changed
        ).pack(side="left", padx=(0, 10))
        tk.Radiobutton(
            hcb_row, text="Opus", variable=self.codec_var, value=CODEC_OPUS,
            bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, font=FONT_MONO_SM,
            activebackground=CARD_BG, command=self._on_codec_changed
        ).pack(side="left", padx=(0, 12))
        tk.Label(hcb_row, text="Bitrate", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left")
        self.bitrate_combo_party_host = ttk.Combobox(
            hcb_row, textvariable=self.bitrate_var, values=OPUS_BITRATES, width=5, state="readonly", font=FONT_METRIC_SM
        )
        self.bitrate_combo_party_host.pack(side="left", padx=(6, 4))
        self.bitrate_combo_party_host.bind("<<ComboboxSelected>>", lambda e: self._on_bitrate_changed())
        tk.Label(hcb_row, text="kbps", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left")

        self._build_target_buffer_card(self.party_host_frame, "Host Buffer").pack(fill="x", **pad)

        # Connected Joiners List with 1-Click Kick
        lf = self._make_card(self.party_host_frame, title="Connected Joiners", accent=ACCENT)
        lf.pack(fill="both", expand=True, **pad)

        j_hdr = tk.Frame(lf, bg=CARD_BG)
        j_hdr.pack(fill="x", pady=(0, 6))
        tk.Label(
            j_hdr, textvariable=self.party_status_var,
            bg=CARD_BG, fg=PRIMARY, font=FONT_MONO_SM, anchor="w"
        ).pack(side="left", fill="x", expand=True)
        StudioButton(j_hdr, text="Sync", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=8, pady=2, command=self._on_local_setting_changed).pack(side="right", padx=(4, 0))
        StudioButton(j_hdr, text="Clear All", bg=ERROR_BG, fg=ERROR_COLOR, font=FONT_MONO_SM, padx=8, pady=2, command=self._clear_party_devices).pack(side="right")

        self.party_joiners_container = tk.Frame(lf, bg=PANEL_BG, highlightbackground=BORDER_COL, highlightthickness=1, padx=6, pady=6)
        self.party_joiners_container.pack(fill="both", expand=True)
        self._party_empty_joiners_lbl = tk.Label(
            self.party_joiners_container, text="No connected joiners yet",
            bg=PANEL_BG, fg=FG_MUTED, font=FONT_MONO_SM, pady=10
        )
        self._party_empty_joiners_lbl.pack(fill="x")

        # Compact Host Delay Graph
        dg_phost = self._make_card(self.party_host_frame, title="Party Delay Graph", accent=FG_MUTED)
        dg_phost.pack(fill="x")
        tk.Label(dg_phost, textvariable=self.delay_header_var, bg=CARD_BG, fg=PRIMARY, font=FONT_METRIC_SM, anchor="w").pack(fill="x", pady=(0, 2))
        self._party_host_delay_canvas = tk.Canvas(dg_phost, width=480, height=50, bg=PANEL_BG, highlightthickness=1, highlightbackground=BORDER_COL)
        self._party_host_delay_canvas.pack(fill="x")

        # -------------------------------------------------------------
        # 3. STEP 2B: JOIN VIEW
        # -------------------------------------------------------------
        self.party_join_frame = tk.Frame(f, bg=BG)

        join_top_bar = tk.Frame(self.party_join_frame, bg=BG)
        join_top_bar.pack(fill="x", pady=(0, 8))
        StudioButton(
            join_top_bar, text="← Back", bg=CARD_BG, fg=FG_MUTED,
            font=FONT_MONO_SM, padx=10, pady=4, command=self._back_to_party_chooser
        ).pack(side="left")
        tk.Label(join_top_bar, text="Join Party", bg=BG, fg=FG, font=FONT_MONO_LG).pack(side="left", padx=10)
        self._build_eq_corner_button(join_top_bar, "party_join", "Party Join Equalizer").pack(side="right")

        # Paste Link / Manual Host Card + Join/Leave CTA
        jf_addr = self._make_card(self.party_join_frame, title="Join by Link or Host IP", accent=PRIMARY)
        jf_addr.pack(fill="x", **pad)

        addr_row = tk.Frame(jf_addr, bg=CARD_BG)
        addr_row.pack(fill="x", pady=(0, 8))
        StudioButton(
            addr_row, text="Paste Join Link", bg=PRIMARY_BG, fg=PRIMARY_FG,
            font=FONT_MONO_BOLD, padx=10, pady=4, command=self._on_paste_party_join_link
        ).pack(side="left", padx=(0, 10))
        tk.Label(addr_row, text="Host", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left", padx=(0, 4))
        self.party_join_host_ip_entry = tk.Entry(
            addr_row, textvariable=self.party_join_host_ip_var, width=16,
            bg=INPUT_BG, fg=FG, insertbackground=FG, relief="flat", bd=3, font=FONT_METRIC_SM
        )
        self.party_join_host_ip_entry.pack(side="left", padx=(0, 4))
        tk.Label(addr_row, text=":", bg=CARD_BG, fg=FG_MUTED, font=FONT_METRIC_SM).pack(side="left")
        self.party_join_port_entry = tk.Entry(
            addr_row, textvariable=self.party_join_port_var, width=6,
            bg=INPUT_BG, fg=FG, insertbackground=FG, relief="flat", bd=3, font=FONT_METRIC_SM
        )
        self.party_join_port_entry.pack(side="left", padx=(4, 0))

        self.party_join_btn = StudioButton(
            jf_addr, text="Join Party Stream",
            bg=ACCENT_BG, fg=ACCENT, font=FONT_MONO_BOLD,
            activebackground="#194E38", activeforeground=ACCENT_FG,
            padx=12, pady=8, cursor="hand2",
            command=self._toggle_party_join,
        )
        self.party_join_btn.pack(fill="x", pady=(0, 6))

        self.party_join_status_label = tk.Label(
            jf_addr, textvariable=self.party_join_status_var,
            bg=PANEL_BG, fg=PRIMARY, font=FONT_MONO_SM, anchor="w", padx=8, pady=5,
            highlightbackground=BORDER_COL, highlightthickness=1
        )
        self.party_join_status_label.pack(fill="x")

        # Active Party Hosts Discovery Cards
        jf_disc = self._make_card(self.party_join_frame, title="Active Party Hosts", accent=ACCENT)
        jf_disc.pack(fill="both", expand=True, **pad)

        disc_hdr = tk.Frame(jf_disc, bg=CARD_BG)
        disc_hdr.pack(fill="x", pady=(0, 6))
        tk.Label(
            disc_hdr, text="Tap Join on a nearby host broadcasting audio:",
            bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="w"
        ).pack(side="left")
        StudioButton(disc_hdr, text="↻ Rescan", bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_SM, padx=8, pady=3, command=self._on_rescan_party_hosts).pack(side="right")

        self.party_hosts_container = tk.Frame(jf_disc, bg=PANEL_BG, highlightbackground=BORDER_COL, highlightthickness=1, padx=6, pady=6)
        self.party_hosts_container.pack(fill="both", expand=True)
        self._party_empty_hosts_lbl = tk.Label(
            self.party_hosts_container, text="Scanning for active party hosts on Wi-Fi / Hotspot...",
            bg=PANEL_BG, fg=FG_MUTED, font=FONT_MONO_SM, pady=12
        )
        self._party_empty_hosts_lbl.pack(fill="x")

        # Read-only Host Stream Badge + Delay Graph
        j_lock_card = self._make_card(self.party_join_frame, title="Host Stream Badge", accent=FG_MUTED)
        j_lock_card.pack(fill="x", **pad)
        tk.Label(
            j_lock_card, textvariable=self.party_join_host_cfg_var,
            bg=CARD_BG, fg=PRIMARY, font=FONT_MONO_SM, anchor="w", justify="left", wraplength=480
        ).pack(fill="x", pady=(0, 6))
        tk.Label(j_lock_card, textvariable=self.delay_header_var, bg=CARD_BG, fg=PRIMARY, font=FONT_METRIC_SM, anchor="w").pack(fill="x", pady=(0, 2))
        self._party_join_delay_canvas = tk.Canvas(j_lock_card, width=480, height=50, bg=PANEL_BG, highlightthickness=1, highlightbackground=BORDER_COL)
        self._party_join_delay_canvas.pack(fill="x")

        # Collapsible Extend Party (Hotspot Repeater) Toggle Card
        self.party_extend_card = self._make_card(self.party_join_frame, title="Extend Party (Hotspot Repeater)", accent=PRIMARY)
        # Hidden until user joins a host

        ext_hdr = tk.Frame(self.party_extend_card, bg=CARD_BG)
        ext_hdr.pack(fill="x")
        tk.Label(
            ext_hdr,
            text=f"Share this stream over {_HOST_LABEL} Hotspot",
            bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="w"
        ).pack(side="left", fill="x", expand=True)
        self.btn_party_extend = StudioButton(
            ext_hdr,
            text="Enable Repeater",
            bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_BOLD,
            activebackground=PRIMARY_BG, activeforeground=PRIMARY_FG,
            padx=10, pady=4, cursor="hand2",
            command=self._toggle_party_extend_pc
        )
        self.btn_party_extend.pack(side="right")

        self.party_extend_details_frame = tk.Frame(self.party_extend_card, bg=CARD_BG)
        self.party_extend_ip_label = tk.Label(
            self.party_extend_details_frame, text="Repeater IP: Detecting...",
            bg=ACCENT_BG, fg=ACCENT, font=FONT_METRIC_BOLD, anchor="w", padx=8, pady=5,
            highlightbackground=BORDER_COL, highlightthickness=1
        )
        self.party_extend_ip_label.pack(fill="x", pady=(8, 6))

        ext_qr_row = tk.Frame(self.party_extend_details_frame, bg=CARD_BG)
        ext_qr_row.pack(fill="x")
        self.party_extend_qr_label = tk.Label(ext_qr_row, bg="#FFFFFF")
        self.party_extend_qr_label.pack(side="left", padx=(0, 10))
        ext_meta = tk.Frame(ext_qr_row, bg=CARD_BG)
        ext_meta.pack(side="left", fill="both", expand=True)
        self.party_extend_peers_label = tk.Label(
            ext_meta, text="Repeater Peers: Waiting...",
            bg=PANEL_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="w", padx=8, pady=6
        )
        self.party_extend_peers_label.pack(fill="x", pady=(0, 6))
        StudioButton(ext_meta, text="↻ Refresh Repeater IP & QR", bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_SM, padx=8, pady=3, command=self._refresh_party_extend_qr).pack(anchor="w")

    # ------------------------------------------------------------------
    # TAB 4: SETTINGS (Clean Defaults + Collapsible Advanced Drawer)
    # ------------------------------------------------------------------

    def _build_tab_settings(self) -> None:
        outer = self.tab_settings
        canvas = tk.Canvas(outer, bg=BG, highlightthickness=0, bd=0)
        vsb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        f = tk.Frame(canvas, bg=BG)
        win_id = canvas.create_window((0, 0), window=f, anchor="nw")

        def _sync_scroll(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _sync_width(event):
            canvas.itemconfigure(win_id, width=event.width)

        f.bind("<Configure>", _sync_scroll)
        canvas.bind("<Configure>", _sync_width)

        def _on_wheel(event):
            if str(self.notebook.select()) == str(self.tab_settings):
                canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        canvas.bind_all("<MouseWheel>", _on_wheel, add="+")

        pad = {"padx": 0, "pady": (0, 8)}

        # 1. Updates & Version
        up_f = self._make_card(f, title="Updates & Version", accent=PRIMARY)
        up_f.pack(fill="x", **pad)

        ver_row = tk.Frame(up_f, bg=CARD_BG)
        ver_row.pack(fill="x", pady=(0, 4))
        build_str = f" ({BUILD_SHA})" if BUILD_SHA != "dev" else ""
        tk.Label(
            ver_row, text=f"AirSpeaker v{APP_VERSION}{build_str}",
            bg=CARD_BG, fg=FG, font=FONT_MONO_BOLD
        ).pack(side="left")

        self.btn_check_updates = StudioButton(
            ver_row, text="Check for Updates", bg=PRIMARY_BG, fg=PRIMARY_FG,
            font=FONT_MONO_BOLD, padx=10, pady=4, command=self._on_check_updates_manual
        )
        self.btn_check_updates.pack(side="right")

        self.update_status_label = tk.Label(
            up_f, text="Downloads folder: Downloads/AirSpeaker",
            bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, anchor="w"
        )
        self.update_status_label.pack(fill="x")

        self.btn_download_update_settings = StudioButton(
            up_f, text="Download Update", bg=ACCENT_BG, fg=ACCENT,
            font=FONT_MONO_BOLD, padx=10, pady=5, command=self._on_click_update_now
        )

        self.update_progress_frame = tk.Frame(up_f, bg=CARD_BG)
        self.update_progress_bar = ttk.Progressbar(self.update_progress_frame, mode="determinate")
        self.update_progress_bar.pack(fill="x", pady=(6, 4))

        prog_detail_row = tk.Frame(self.update_progress_frame, bg=CARD_BG)
        prog_detail_row.pack(fill="x")
        self.update_progress_label = tk.Label(prog_detail_row, text="", bg=CARD_BG, fg=PRIMARY, font=FONT_METRIC_SM, anchor="w")
        self.update_progress_label.pack(side="left", fill="x", expand=True)
        self.btn_cancel_update = StudioButton(
            prog_detail_row, text="Cancel", bg=ERROR_BG, fg=ERROR_COLOR,
            font=FONT_MONO_SM, padx=8, pady=2, command=self._on_cancel_update_download, state="disabled"
        )
        self.btn_cancel_update.pack(side="right")

        self.update_done_actions_frame = tk.Frame(up_f, bg=CARD_BG)
        self.btn_install_update_now = StudioButton(
            self.update_done_actions_frame, text="Install Now", bg=ACCENT_BG, fg=ACCENT,
            font=FONT_MONO_BOLD, padx=10, pady=5, command=self._on_click_install_downloaded_update
        )
        self.btn_install_update_now.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.btn_see_in_files = StudioButton(
            self.update_done_actions_frame, text="Show in Folder", bg=PRIMARY_BG, fg=PRIMARY_FG,
            font=FONT_MONO_BOLD, padx=10, pady=5, command=self._on_click_see_in_files
        )
        self.btn_see_in_files.pack(side="left", fill="x", expand=True, padx=(4, 0))

        # 2. Audio & Automatic Virtual Routing
        af = self._make_card(f, title="Audio & Virtual Speaker", accent=PRIMARY)
        af.pack(fill="x", **pad)

        cap_row = tk.Frame(af, bg=CARD_BG)
        cap_row.pack(fill="x", pady=(0, 6))
        tk.Label(cap_row, text="Capture Source", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=13, anchor="w").pack(side="left")
        self.audio_dev_combo = ttk.Combobox(cap_row, state="readonly", font=FONT_MONO_SM)
        self.audio_dev_combo.pack(side="left", fill="x", expand=True, padx=(4, 6))
        self.audio_dev_combo.bind("<<ComboboxSelected>>", self._on_capture_source_selected)
        StudioButton(cap_row, text="↻", bg=INPUT_BG, fg=FG_MUTED, font=FONT_MONO_SM, padx=8, pady=3, command=self._refresh_all_devices).pack(side="right")

        self.virt_status_label = tk.Label(
            af, text="Checking AirSpeaker Virtual Speaker...",
            bg=PANEL_BG, fg=ACCENT, font=FONT_MONO_SM, anchor="w", padx=8, pady=6,
            highlightbackground=BORDER_COL, highlightthickness=1
        )
        self.virt_status_label.pack(fill="x", pady=(0, 6))

        virt_target_name = "BlackHole 2ch" if _IS_MAC else AIRSPEAKER_VIRTUAL_SPEAKER_NAME
        tk.Checkbutton(
            af,
            text=f"Automatically route {_HOST_LABEL} audio to {virt_target_name} while serving",
            variable=self.use_virtual_speaker_var,
            command=self._on_use_virtual_speaker_toggled,
            bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, activebackground=CARD_BG, activeforeground=FG,
            font=FONT_MONO_SM, anchor="w",
        ).pack(anchor="w")

        # 2b. Buffer Size (Live-synced across Play, Serve, Party Host & Remote Devices)
        self._build_target_buffer_card(f, "Buffer Size").pack(fill="x", **pad)

        # 3. Universal Master Equalizer
        uf = self._make_card(f, title="Universal Master Equalizer", accent=PRIMARY)
        uf.pack(fill="x", **pad)
        u_ctx = self._eq_manager.get_context("universal")
        self.univ_eq_tx_var = tk.BooleanVar(value=bool(u_ctx.get("apply_tx", False)))
        self.univ_eq_rx_var = tk.BooleanVar(value=bool(u_ctx.get("apply_rx", False)))

        def _on_univ_scope_toggled() -> None:
            self._eq_manager.update_context(
                "universal",
                enabled=bool(self.univ_eq_tx_var.get() or self.univ_eq_rx_var.get() or self._eq_manager.get_context("universal").get("enabled", False)),
                apply_tx=bool(self.univ_eq_tx_var.get()),
                apply_rx=bool(self.univ_eq_rx_var.get()),
            )
            self._on_eq_changed()

        u_row = tk.Frame(uf, bg=CARD_BG)
        u_row.pack(fill="x")
        u_left = tk.Frame(u_row, bg=CARD_BG)
        u_left.pack(side="left", fill="x", expand=True)
        tk.Checkbutton(
            u_left, text="Apply to Outbound TX (Serve & Party Host)",
            variable=self.univ_eq_tx_var, bg=CARD_BG, fg=FG, selectcolor=INPUT_BG,
            activebackground=CARD_BG, font=FONT_MONO_SM, command=_on_univ_scope_toggled
        ).pack(anchor="w")
        tk.Checkbutton(
            u_left, text="Apply to Inbound RX (Play & Party Join)",
            variable=self.univ_eq_rx_var, bg=CARD_BG, fg=FG, selectcolor=INPUT_BG,
            activebackground=CARD_BG, font=FONT_MONO_SM, command=_on_univ_scope_toggled
        ).pack(anchor="w")
        self._build_eq_corner_button(u_row, "universal", "Universal 5-Band Equalizer").pack(side="right", anchor="ne", padx=(8, 0))

        # 4. General Preferences
        sf = self._make_card(f, title="Behavior", accent=FG_MUTED)
        sf.pack(fill="x", **pad)

        self.tray_var = tk.BooleanVar(value=self.cfg.get("minimize_to_tray", True))
        tray_lbl = "Minimize to Dock on close" if _IS_MAC else "Minimize to system tray on close"
        tk.Checkbutton(
            sf, text=tray_lbl, variable=self.tray_var,
            bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, activebackground=CARD_BG, activeforeground=FG,
            font=FONT_MONO_SM, command=lambda: self._schedule_save_config(150),
        ).pack(anchor="w", pady=(0, 2))

        vol_lbl = "Sync stream volume with macOS system volume" if _IS_MAC else (
            "Sync stream volume with PipeWire / PulseAudio volume" if _IS_LINUX else
            "Sync stream volume with Windows Sound Bar"
        )
        tk.Checkbutton(
            sf, text=vol_lbl, variable=self.sync_os_vol_var,
            bg=CARD_BG, fg=FG, selectcolor=INPUT_BG, activebackground=CARD_BG, activeforeground=FG,
            font=FONT_MONO_SM, command=lambda: self._schedule_save_config(150),
        ).pack(anchor="w")

        # 5. Collapsible Advanced Drawer (Collapsed by default to keep UI clean)
        adv_card = self._make_card(f, accent=FG_MUTED)
        adv_card.pack(fill="x", **pad)

        adv_hdr = tk.Frame(adv_card, bg=CARD_BG)
        adv_hdr.pack(fill="x")
        self.btn_settings_advanced_toggle = StudioButton(
            adv_hdr, text="▸  Advanced (Network Adapters, Ports, Driver Tools)",
            bg=CARD_BG, fg=PRIMARY, activebackground=INPUT_BG, activeforeground=PRIMARY_FG,
            font=FONT_MONO_BOLD, padx=4, pady=4, command=self._toggle_settings_advanced
        )
        self.btn_settings_advanced_toggle.pack(side="left", fill="x", expand=True)

        self.settings_advanced_frame = tk.Frame(adv_card, bg=CARD_BG)
        # Packed dynamically when expanded

        # Active IP & Adapter Selector (Auto-selected smartly; override here if needed)
        adp_row = tk.Frame(self.settings_advanced_frame, bg=CARD_BG)
        adp_row.pack(fill="x", pady=(8, 4))
        tk.Label(adp_row, text="Adapter", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=12, anchor="w").pack(side="left")
        self.adapter_combo = ttk.Combobox(adp_row, state="readonly", font=FONT_MONO_SM)
        self.adapter_combo.pack(side="left", fill="x", expand=True, padx=(4, 6))
        self.adapter_combo.bind("<<ComboboxSelected>>", self._on_adapter_selected)
        StudioButton(adp_row, text="↻ Refresh", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=8, pady=3, command=self._refresh_adapters).pack(side="right")

        ip_self_row = tk.Frame(self.settings_advanced_frame, bg=CARD_BG)
        ip_self_row.pack(fill="x", pady=(0, 6))
        tk.Label(ip_self_row, text="Listen Port", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=12, anchor="w").pack(side="left")
        tk.Label(ip_self_row, textvariable=self.pc_self_ip_var, bg=CARD_BG, fg=PRIMARY, font=FONT_METRIC_BOLD).pack(side="left", padx=(4, 2))
        tk.Label(ip_self_row, text=":", bg=CARD_BG, fg=FG_MUTED, font=FONT_METRIC_BOLD).pack(side="left")
        self.pc_port_entry = tk.Entry(
            ip_self_row, textvariable=self.pc_listen_port_var, width=6,
            bg=INPUT_BG, fg=FG, insertbackground=FG, relief="flat", bd=3, font=FONT_METRIC_SM
        )
        self.pc_port_entry.pack(side="left", padx=(2, 6))
        self.pc_port_entry.bind("<Return>", lambda e: self._on_pc_listen_port_applied())
        StudioButton(ip_self_row, text="Apply Port", bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_SM, padx=8, pady=2, command=self._on_pc_listen_port_applied).pack(side="left", padx=(0, 4))
        StudioButton(ip_self_row, text="Copy IP:Port", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=8, pady=2, command=self._copy_pc_ip_port).pack(side="left")

        self.adapter_listbox = tk.Listbox(
            self.settings_advanced_frame, bg=PANEL_BG, fg=FG_MUTED, selectbackground=PRIMARY_BG,
            font=FONT_METRIC_SM, height=3, bd=0, highlightthickness=1, highlightbackground=BORDER_COL
        )
        self.adapter_listbox.pack(fill="x", pady=(0, 8))

        # Opus Frame Size & Manual Config Sync
        frame_row = tk.Frame(self.settings_advanced_frame, bg=CARD_BG)
        frame_row.pack(fill="x", pady=(0, 8))
        tk.Label(frame_row, text="Opus Frame", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM, width=12, anchor="w").pack(side="left")
        self.frame_combo_tab2 = ttk.Combobox(frame_row, textvariable=self.frame_ms_var, values=FRAME_SIZES_MS, width=6, state="readonly", font=FONT_METRIC_SM)
        self.frame_combo_tab2.pack(side="left", padx=(4, 4))
        self.frame_combo_tab2.bind("<<ComboboxSelected>>", lambda e: self._on_frame_ms_changed())
        tk.Label(frame_row, text="ms", bg=CARD_BG, fg=FG_MUTED, font=FONT_MONO_SM).pack(side="left")
        StudioButton(frame_row, text="Sync Config to Remote", bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_SM, padx=8, pady=3, command=self._on_local_setting_changed).pack(side="right")

        # Virtual Driver Tools & OS Audio Controls
        vs_btns = tk.Frame(self.settings_advanced_frame, bg=CARD_BG)
        vs_btns.pack(fill="x", pady=(0, 8))
        install_lbl = "Install BlackHole" if _IS_MAC else ("Setup Virtual Sink" if _IS_LINUX else "Repair Virtual Driver")
        StudioButton(vs_btns, text=install_lbl, bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=8, pady=3, command=self._install_driver).pack(side="left", padx=(0, 6))
        StudioButton(vs_btns, text="Remove Driver", bg=ERROR_BG, fg=ERROR_COLOR, font=FONT_MONO_SM, padx=8, pady=3, command=self._remove_virtual_device).pack(side="left", padx=(0, 6))
        StudioButton(vs_btns, text="Restore Speakers", bg=INPUT_BG, fg=ACCENT, font=FONT_MONO_SM, padx=8, pady=3, command=self._restore_pc_speakers).pack(side="left", padx=(0, 6))
        StudioButton(vs_btns, text="Sound Settings", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=8, pady=3, command=open_windows_sound_settings).pack(side="right")

        # Firewall + Permissions + Sync Rev
        fw_row = tk.Frame(self.settings_advanced_frame, bg=CARD_BG)
        fw_row.pack(fill="x")
        StudioButton(fw_row, text="Firewall (UDP 5004/5005)", bg=INPUT_BG, fg=PRIMARY, font=FONT_MONO_SM, padx=8, pady=3, command=self._show_firewall_dialog).pack(side="left")
        if _IS_MAC:
            def _open_mac_permissions():
                try:
                    subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"])
                except Exception:
                    subprocess.Popen(["open", "-a", "System Settings"])
            StudioButton(fw_row, text="macOS Audio Permissions", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=8, pady=3, command=_open_mac_permissions).pack(side="left", padx=(6, 0))
        elif _IS_WIN:
            StudioButton(fw_row, text="App Volume Routing", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=8, pady=3, command=open_app_volume_settings).pack(side="left", padx=(6, 0))

        self.sync_rev_label = tk.Label(
            fw_row, text=f"Sync Rev: {self._config_rev}",
            bg=CARD_BG, fg=FG_MUTED, font=FONT_METRIC_SM
        )
        self.sync_rev_label.pack(side="right")

    def _toggle_settings_advanced(self) -> None:
        self._settings_advanced_open = not self._settings_advanced_open
        if self._settings_advanced_open:
            self.btn_settings_advanced_toggle.config(text="▾  Advanced (Network Adapters, Ports, Driver Tools)")
            self.settings_advanced_frame.pack(fill="x")
        else:
            self.btn_settings_advanced_toggle.config(text="▸  Advanced (Network Adapters, Ports, Driver Tools)")
            self.settings_advanced_frame.pack_forget()

    def _check_virtual_device_status(self) -> None:
        devs = detect_virtual_devices()
        virt = [d for d in devs if d.get("is_virtual")]
        has_as_virt = any(d.get("is_airspeaker_virtual") for d in devs)
        default_is_16ch = any(
            d.get("is_default") and ("16ch" in (d.get("name") or "").lower() or "cable in 16" in (d.get("name") or "").lower())
            for d in devs
        )
        hint_16ch = (
            '⚠ Switch macOS output from "BlackHole 16ch" to "BlackHole 2ch"'
            if _IS_MAC else
            '⚠ Switch Windows output from "CABLE In 16ch" to "CABLE Input"'
        )
        ready_name = "BlackHole 2ch" if _IS_MAC else AIRSPEAKER_VIRTUAL_SPEAKER_NAME
        missing_msg = (
            "⚠ BlackHole 2ch not installed — click Install BlackHole"
            if _IS_MAC else
            "⚠ AirSpeaker Virtual Speaker not installed yet"
        )

        if hasattr(self, "virt_status_label"):
            if has_as_virt and default_is_16ch:
                self.virt_status_label.config(text=hint_16ch, fg="#FFB300")
            elif has_as_virt:
                self.virt_status_label.config(text=f"✔ {ready_name}: Active & Ready", fg=ACCENT)
            elif virt:
                names = ", ".join(d["name"] for d in virt[:2])
                self.virt_status_label.config(text=f"✔ Virtual Audio Active: {names}", fg=ACCENT)
            else:
                self.virt_status_label.config(text=missing_msg, fg="#FFB300")

        if hasattr(self, "serve_vs_status_lbl"):
            if has_as_virt and default_is_16ch:
                self.serve_vs_status_lbl.config(text="Switch output from 16ch to 2ch", fg=WARN)
            elif has_as_virt:
                self.serve_vs_status_lbl.config(text="Ready", fg=ACCENT)
            else:
                self.serve_vs_status_lbl.config(text="Auto-setup on Serve", fg=FG_MUTED)
            if hasattr(self, "serve_vs_create_btn"):
                self.serve_vs_create_btn.pack_forget()
            if hasattr(self, "serve_vs_chk") and not self.serve_vs_chk.winfo_ismapped():
                self.serve_vs_chk.pack(side="left")

    def _select_virtual_or_default_capture(self) -> None:
        self._refresh_audio_devices()
        for i, d in enumerate(self._audio_devices):
            name_l = d.get("name", "").lower()
            if "16ch" in name_l:
                continue
            if any(k in name_l for k in ("airspeaker", "cable", "blackhole 2ch", "blackhole", "soundflower", "airspeaker_sink", "vb-audio")):
                self.audio_dev_combo.current(i + 1)
                return
        self.audio_dev_combo.current(0)

    def _on_use_virtual_speaker_toggled(self) -> None:
        enabled = bool(self.use_virtual_speaker_var.get())
        self.cfg["use_virtual_speaker"] = enabled
        self._schedule_save_config(100)
        if self._normal_streaming or self._party_streaming:
            if enabled:
                if VirtualOutputRouter.activate_virtual_output(self.cfg):
                    time.sleep(0.25)
                    try:
                        set_system_volume_and_mute(1.0, False)
                        self._last_os_vol = 1.0
                        self._last_os_mute = False
                    except Exception:
                        pass
                    self._select_virtual_or_default_capture()
                    self._status_set(f"Routed {_HOST_LABEL} audio to virtual speaker", ACCENT)
                else:
                    self._refresh_audio_devices()
                    self._status_set("Virtual speaker not ready — check Settings", WARN)
            else:
                VirtualOutputRouter.restore_physical_output(self.cfg)
                self._refresh_audio_devices()
                self.audio_dev_combo.current(0)
                self._status_set(f"Restored {_HOST_LABEL} physical speakers", ACCENT)
            self.root.after(200, self._on_capture_source_selected)

    def _auto_provision_virtual_speaker_if_needed(self) -> None:
        if has_airspeaker_virtual_speaker():
            if not self.cfg.get("virtual_driver_auto_provisioned"):
                self.cfg["virtual_driver_auto_provisioned"] = True
                self._schedule_save_config(100)
            return

        if _IS_LINUX:
            self._run_virtual_provision_bg(silent=True)
            return

        if sys.platform.startswith("win") and not self.cfg.get("virtual_driver_auto_provisioned"):
            self.cfg["virtual_driver_auto_provisioned"] = True
            self._schedule_save_config(100)
            self._run_virtual_provision_bg(silent=True)

    def _run_virtual_provision_bg(self, silent: bool = False) -> None:
        if hasattr(self, "serve_vs_status_lbl"):
            self.serve_vs_status_lbl.config(text="⏳ Setting up AirSpeaker Virtual Speaker...", fg=PRIMARY)
        if hasattr(self, "serve_vs_create_btn"):
            self.serve_vs_create_btn.pack_forget()
        if hasattr(self, "virt_status_label"):
            self.virt_status_label.config(text="⏳ Setting up AirSpeaker Virtual Speaker...", fg=PRIMARY)

        def _worker():
            ok, msg, reboot_req = create_airspeaker_virtual_device()
            if reboot_req:
                msg = f"{msg}\n\nPlease reboot Windows to complete audio endpoint registration."
            self._ui_queue.put(("driver_done", (ok, msg, silent)))

        threading.Thread(target=_worker, name="AutoVirtProvision", daemon=True).start()

    def _refresh_all_devices(self) -> None:
        self._refresh_adapters()
        if self.use_virtual_speaker_var.get() and (self._normal_streaming or self._party_streaming):
            VirtualOutputRouter.activate_virtual_output(self.cfg)
        self._refresh_audio_devices()
        self._refresh_pc_outputs()
        self._check_virtual_device_status()

    def _on_capture_source_selected(self, event=None) -> None:
        if not self._streaming:
            return
        dev_idx = None
        sel = self.audio_dev_combo.current()
        if sel >= 1 and (sel - 1) < len(self._audio_devices):
            dev_idx = self._audio_devices[sel - 1]["index"]
        f_ms = 5 if self.codec_var.get() == CODEC_PCM16 else int(self.frame_ms_var.get())
        if self._audio_capture:
            self._audio_capture.stop()
            self._audio_capture = None
        if self._queue_adapter is not None:
            self._audio_capture = AudioCapture(
                device_index=dev_idx,
                output_queue=self._queue_adapter,
                on_error=self._on_audio_error,
                frame_ms=f_ms,
            )
            self._audio_capture.start()

    def _refresh_adapters(self) -> None:
        adapters = list_real_adapters()
        entries = [f"{a['name']} [{a['ip']}]" + (" (down)" if not a["is_up"] else "") for a in adapters]
        self._adapter_data = adapters
        self.adapter_combo["values"] = entries if entries else ["(none found)"]
        if hasattr(self, "adapter_listbox"):
            self.adapter_listbox.delete(0, tk.END)
            for a in adapters:
                st = "ACTIVE (UP)" if a["is_up"] else "DOWN"
                self.adapter_listbox.insert(tk.END, f"  {a['name']:<24} {a['ip']:<16} [{st}]")
        if entries:
            saved = self.cfg.get("adapter_name", "")
            best_idx = 0
            if saved:
                for i, a in enumerate(adapters):
                    if a["name"] == saved and (a.get("is_up") or not any(x.get("is_up") for x in adapters)):
                        best_idx = i
                        break
            self.adapter_combo.current(best_idx)
            self.pc_self_ip_var.set(adapters[best_idx].get("ip", "Unknown"))
        else:
            self.pc_self_ip_var.set("No Network")

    def _refresh_audio_devices(self) -> None:
        prev_idx = self.audio_dev_combo.current()
        loopbacks = list_loopback_devices()
        self._audio_devices = loopbacks
        if _IS_MAC:
            default_lbl = "Auto (BlackHole / Default Input)"
            pfx = "[CoreAudio]"
        elif _IS_LINUX:
            default_lbl = "Auto (PipeWire/PulseAudio Monitor)"
            pfx = "[Monitor]"
        else:
            default_lbl = "Auto (Windows Default Loopback)"
            pfx = "[Loopback]"
        entries = [default_lbl] + [f"{pfx} {d['name']}" for d in loopbacks]
        self.audio_dev_combo["values"] = entries
        if 0 <= prev_idx < len(entries):
            self.audio_dev_combo.current(prev_idx)
        else:
            self.audio_dev_combo.current(0)

    def _refresh_pc_outputs(self) -> None:
        prev_idx = self.pc_output_combo.current()
        outputs = list_output_devices()
        self._pc_output_devices = outputs
        default_lbl = (
            "Auto (System Default Output)"
            if not sys.platform.startswith("linux")
            else "Auto (Linux Default Output)"
        )
        entries = [default_lbl] + [
            f"{d['name']}" + (" (Default)" if d.get("is_default") else "") for d in outputs
        ]
        self.pc_output_combo["values"] = entries
        if 0 <= prev_idx < len(entries):
            self.pc_output_combo.current(prev_idx)
        else:
            self.pc_output_combo.current(0)

    def _on_adapter_selected(self, event=None) -> None:
        sel = self.adapter_combo.current()
        if 0 <= sel < len(self._adapter_data):
            self.cfg["adapter_name"] = self._adapter_data[sel]["name"]
            self.pc_self_ip_var.set(self._adapter_data[sel].get("ip", "Unknown"))
        self._refresh_party_qr()

    def _selected_pc_output_index(self) -> Optional[object]:
        if not hasattr(self, "pc_output_combo"):
            return None
        sel = self.pc_output_combo.current()
        if sel > 0 and (sel - 1) < len(self._pc_output_devices):
            return self._pc_output_devices[sel - 1]["index"]
        return None

    def _on_pc_output_selected(self, event=None) -> None:
        pc_out_idx = self._selected_pc_output_index()
        if self._phone_receiver:
            self._phone_receiver.set_output_device(pc_out_idx)
        if self._party_join_receiver:
            self._party_join_receiver.set_output_device(pc_out_idx)

    def _sanitize_ip_and_port(self) -> Tuple[str, int]:
        raw_ip = self.ip_var.get().strip()
        for prefix in ("http://", "https://", "udp://"):
            if raw_ip.lower().startswith(prefix):
                raw_ip = raw_ip[len(prefix):].strip()
        raw_ip = raw_ip.split("/")[0].strip()

        port_str = self.ip_port_var.get().strip()
        if ":" in raw_ip:
            parts = raw_ip.rsplit(":", 1)
            raw_ip = parts[0].strip()
            if parts[1].strip().isdigit():
                port_str = parts[1].strip()
                self.ip_port_var.set(port_str)

        if raw_ip != self.ip_var.get():
            self.ip_var.set(raw_ip)

        try:
            port = int(port_str)
            if not (1 <= port <= 65535):
                raise ValueError()
        except ValueError:
            port = AUDIO_PORT
            self.ip_port_var.set(str(AUDIO_PORT))

        return raw_ip, port

    def _get_all_target_ips(self) -> List[str]:
        if self._party_streaming and not self._normal_streaming:
            with self._party_lock:
                return [ip for ip in self._party_devices.keys() if ip]
        cur_ip = self.ip_var.get().strip()
        if not self.party_mode_var.get():
            return [cur_ip] if cur_ip else []
        ips = []
        if cur_ip and cur_ip not in ips:
            ips.append(cur_ip)
        with self._party_lock:
            for dev_ip in self._party_devices.keys():
                if dev_ip and dev_ip not in ips:
                    ips.append(dev_ip)
        return ips

    def _register_party_device(self, ip: str, name: str = "Android Phone", port: int = AUDIO_PORT, force: bool = False, manual: bool = False) -> None:
        ip = (ip or "").strip()
        if not ip or ip in ("0.0.0.0", "127.0.0.1", "255.255.255.255"):
            return
        local_ips = [a.get("ip") for a in self._adapter_data if a.get("ip")]
        if ip in local_ips:
            return
        if not force and getattr(self, "_party_view_state", "CHOOSER") != "HOST" and not getattr(self, "party_extend_var", tk.BooleanVar(value=False)).get() and not getattr(self, "party_mode_var", tk.BooleanVar(value=False)).get():
            return
        with self._party_lock:
            is_new_peer = ip not in self._party_devices
            existing = self._party_devices.get(ip, {})
            was_manual = existing.get("manual", False)
            self._party_devices[ip] = {
                "name": name or "Android Phone",
                "last_seen": time.monotonic(),
                "port": int(port),
                "manual": manual or was_manual,
            }
        if self._udp_sender:
            self._udp_sender.add_party_target(ip, int(port))
        self._refresh_party_ui()
        if is_new_peer and (self._party_streaming or self._party_view_state == "HOST"):
            self._send_config_reliable([ip], self._get_current_config())

    def _refresh_party_ui(self) -> None:
        now = time.monotonic()
        with self._party_lock:
            to_prune = [
                dev_ip for dev_ip, dev_info in self._party_devices.items()
                if dev_ip != self._manual_ip_override and not dev_info.get("manual", False) and (now - dev_info["last_seen"]) > 12.0
            ]
            for dev_ip in to_prune:
                self._party_devices.pop(dev_ip, None)
            snapshot = list(self._party_devices.items())

        for dev_ip in to_prune:
            if self._udp_sender:
                self._udp_sender.remove_party_target(dev_ip)

        n = len(snapshot)
        if n == 0:
            cur = self.ip_var.get().strip()
            if cur:
                self.party_status_var.set(f"1 Device ({cur})")
            else:
                self.party_status_var.set("Waiting for devices to join...")
        else:
            self.party_status_var.set(f"{n} Connected")
            if self._party_view_state == "HOST" and self.party_mode_var.get() and not self._manual_ip_override:
                first_ip, first_info = snapshot[0]
                first_name = first_info["name"]
                self.conn_device_name_var.set(f"{first_name} (+{n-1} party)" if n > 1 else first_name)
                self.conn_device_ip_var.set(f"{first_ip} • Party Active")

        if getattr(self, "party_joiners_container", None) is not None:
            for child in list(self.party_joiners_container.winfo_children()):
                child.destroy()
            if not snapshot:
                tk.Label(
                    self.party_joiners_container, text="No connected joiners yet",
                    bg=PANEL_BG, fg=FG_MUTED, font=FONT_MONO_SM, pady=10
                ).pack(fill="x")
            else:
                for dev_ip, dev_info in snapshot:
                    if dev_info.get("manual", False):
                        state_tag = "Manual"
                        tag_col = PRIMARY
                    else:
                        age = max(0.0, now - dev_info["last_seen"])
                        state_tag = "Live" if age < 5.0 else f"Idle ({int(age)}s)"
                        tag_col = ACCENT if age < 5.0 else WARN
                    row = tk.Frame(
                        self.party_joiners_container, bg=CARD_BG,
                        highlightbackground=BORDER_COL, highlightthickness=1, padx=8, pady=5
                    )
                    row.pack(fill="x", pady=2)
                    info_lbl = tk.Label(
                        row,
                        text=f"{dev_info['name']}  •  {dev_ip}:{dev_info['port']}",
                        bg=CARD_BG, fg=FG, font=FONT_MONO_SM, anchor="w"
                    )
                    info_lbl.pack(side="left", fill="x", expand=True)
                    tk.Label(row, text=state_tag, bg=CARD_BG, fg=tag_col, font=FONT_UI_XS, padx=8).pack(side="left")
                    StudioButton(
                        row, text="Kick", bg=ERROR_BG, fg=ERROR_COLOR,
                        activebackground="#5A2229", activeforeground="#FFFFFF",
                        font=FONT_MONO_SM, padx=9, pady=2, cursor="hand2",
                        command=lambda target_ip=dev_ip: self._kick_party_device(target_ip),
                    ).pack(side="right")

        if hasattr(self, "party_extend_peers_label"):
            ext_peers = [f"{d['name']} ({ip})" for ip, d in snapshot]
            if ext_peers:
                self.party_extend_peers_label.config(
                    text=f"Repeater Peers ({len(ext_peers)}): {', '.join(ext_peers)}",
                    fg=ACCENT
                )
            else:
                self.party_extend_peers_label.config(
                    text="Repeater Peers: Waiting for devices...",
                    fg=FG_MUTED
                )

    def _kick_party_device(self, ip_to_remove: str) -> None:
        if not ip_to_remove:
            return
        with self._party_lock:
            removed = self._party_devices.pop(ip_to_remove, None)
        if removed is not None:
            if self._udp_sender:
                self._udp_sender.remove_party_target(ip_to_remove)
            send_control_message(
                ip_to_remove,
                {"type": "PARTY_KICK", "target_ip": ip_to_remove, "reason": "Removed by party host"},
                CONTROL_PORT,
            )
            self._refresh_party_ui()

    def _on_add_party_device_manual(self, event=None) -> None:
        raw = self.party_add_ip_var.get().strip()
        for prefix in ("http://", "https://", "udp://"):
            if raw.lower().startswith(prefix):
                raw = raw[len(prefix):].strip()
        raw = raw.split("/")[0].strip()
        port = AUDIO_PORT
        if ":" in raw:
            parts = raw.rsplit(":", 1)
            raw = parts[0].strip()
            if parts[1].strip().isdigit():
                port = int(parts[1].strip())
        if not raw:
            return
        name = self.party_add_name_var.get().strip() or f"Phone ({raw})"
        self._manual_ip_override = raw
        if not self.ip_var.get().strip():
            self.ip_var.set(raw)
        self._register_party_device(raw, name, port, force=True, manual=True)
        self.party_add_ip_var.set("")
        self.party_add_name_var.set("")
        send_control_message(raw, self._get_current_config(), CONTROL_PORT)

    def _remove_selected_party_device(self) -> None:
        with self._party_lock:
            ips = list(self._party_devices.keys())
        if ips:
            self._kick_party_device(ips[-1])

    def _clear_party_devices(self) -> None:
        with self._party_lock:
            ips_to_kick = list(self._party_devices.keys())
            self._party_devices.clear()
        if self._udp_sender:
            self._udp_sender.clear_party_targets()
        for ip in ips_to_kick:
            send_control_message(
                ip,
                {"type": "PARTY_KICK", "target_ip": ip, "reason": "Removed by party host"},
                CONTROL_PORT,
            )
        self._refresh_party_ui()

    def _enter_party_host_mode(self) -> None:
        self._party_view_state = "HOST"
        self._discovered_party_hosts.clear()
        self._refresh_discovered_hosts_ui()
        self.party_mode_var.set(False)
        if self._control_listener:
            self._control_listener.set_party_mode(False)
        if hasattr(self, "party_chooser_frame"):
            self.party_chooser_frame.pack_forget()
        if hasattr(self, "party_join_frame"):
            self.party_join_frame.pack_forget()
        if hasattr(self, "party_host_frame"):
            self.party_host_frame.pack(fill="both", expand=True)
        self._refresh_party_qr()
        self._on_eq_changed()

    def _enter_party_join_mode(self) -> None:
        self._party_view_state = "JOIN"
        self.party_mode_var.set(False)
        with self._party_lock:
            self._party_devices.clear()
        if self._udp_sender:
            self._udp_sender.clear_party_targets()
        if self._control_listener:
            self._control_listener.set_party_mode(False)
        if hasattr(self, "party_chooser_frame"):
            self.party_chooser_frame.pack_forget()
        if hasattr(self, "party_host_frame"):
            self.party_host_frame.pack_forget()
        if hasattr(self, "party_join_frame"):
            self.party_join_frame.pack(fill="both", expand=True)
        self._send_party_discover_probe()
        self._refresh_discovered_hosts_ui()
        if not self._party_joined_active and hasattr(self, "party_extend_card"):
            self.party_extend_card.pack_forget()
        self._on_eq_changed()

    def _back_to_party_chooser(self) -> None:
        if self._party_streaming:
            self._stop_stream(from_party=True)
        if self._party_join_receiver and self._party_join_receiver.is_running:
            self._stop_party_join()
        self._party_view_state = "CHOOSER"
        self._discovered_party_hosts.clear()
        self._refresh_discovered_hosts_ui()
        self.party_mode_var.set(False)
        self._party_joined_active = False
        self.party_extend_var.set(False)
        if self._control_listener:
            self._control_listener.set_party_mode(False)
        if hasattr(self, "party_host_frame"):
            self.party_host_frame.pack_forget()
        if hasattr(self, "party_join_frame"):
            self.party_join_frame.pack_forget()
        if hasattr(self, "party_extend_card"):
            self.party_extend_card.pack_forget()
        if hasattr(self, "party_extend_details_frame"):
            self.party_extend_details_frame.pack_forget()
        if hasattr(self, "party_chooser_frame"):
            self.party_chooser_frame.pack(fill="both", expand=True)
        self._on_eq_changed()

    def _toggle_party_extend_pc(self) -> None:
        active = not self.party_extend_var.get()
        self.party_extend_var.set(active)
        if self._control_listener:
            self._control_listener.set_party_mode(active, is_extended=active)
        if active:
            if hasattr(self, "party_extend_details_frame"):
                self.party_extend_details_frame.pack(fill="x", expand=True)
            if hasattr(self, "btn_party_extend"):
                self.btn_party_extend.config(
                    text="Disable Repeater",
                    bg=ERROR_BG, fg=ERROR_COLOR,
                    activebackground="#5A2229", activeforeground="#FFFFFF"
                )
            self._refresh_party_extend_qr()
        else:
            if hasattr(self, "_party_relay_sock") and self._party_relay_sock:
                try:
                    self._party_relay_sock.close()
                except Exception:
                    pass
                self._party_relay_sock = None
            if hasattr(self, "party_extend_details_frame"):
                self.party_extend_details_frame.pack_forget()
            if hasattr(self, "btn_party_extend"):
                self.btn_party_extend.config(
                    text="Enable Repeater",
                    bg=INPUT_BG, fg=PRIMARY,
                    activebackground=PRIMARY_BG, activeforeground=PRIMARY_FG
                )
        self._refresh_party_ui()

    def _refresh_party_extend_qr(self) -> None:
        bind_ip = "127.0.0.1"
        try:
            adapter_sel = self.adapter_combo.current()
            if 0 <= adapter_sel < len(self._adapter_data):
                bind_ip = self._adapter_data[adapter_sel].get("ip", "")
            if not bind_ip or bind_ip.startswith("127."):
                adapters = list_real_adapters()
                if adapters:
                    bind_ip = adapters[0].get("ip", "127.0.0.1")
        except Exception:
            pass

        if hasattr(self, "party_extend_ip_label"):
            self.party_extend_ip_label.config(text=f"📡 EXTENDED HOST IP: {bind_ip} : {AUDIO_PORT}")

        if not hasattr(self, "party_extend_qr_label") or not _QR_AVAILABLE or Image is None or ImageTk is None:
            return

        ext_host_name = f"{socket.gethostname() or _HOST_LABEL} (Extended)"
        encoded_ext_name = urllib.parse.quote(ext_host_name)
        uri = f"airspeaker://join?host={bind_ip}&port={AUDIO_PORT}&name={encoded_ext_name}"
        try:
            qr = qrcode.QRCode(
                version=1,
                error_correction=qrcode.constants.ERROR_CORRECT_L,
                box_size=3,
                border=2,
            )
            qr.add_data(uri)
            qr.make(fit=True)
            img = qr.make_image(fill_color="#000000", back_color="#FFFFFF").convert("RGB")
            img = img.resize((120, 120), Image.Resampling.NEAREST)
            self._party_extend_qr_photo = ImageTk.PhotoImage(img)
            self.party_extend_qr_label.config(image=self._party_extend_qr_photo, width=120, height=120)
            self.party_extend_qr_label.bind("<Button-1>", lambda e: self._copy_party_join_link(uri))
            self.party_extend_qr_label.config(cursor="hand2")
        except Exception as exc:
            logger.debug("Failed to render extend QR code: %s", exc)

    def _relay_party_packet(self, raw_data: bytes, sender_addr: Tuple[str, int]) -> None:
        if not getattr(self, "party_extend_var", None) or not self.party_extend_var.get():
            return
        if len(raw_data) < 12:
            return
        sender_ip = sender_addr[0]
        raw_codec = raw_data[8]
        hop_count = (raw_codec >> 4) & 0x07
        if hop_count >= 4:
            return
        new_codec = (raw_codec & 0x8F) | (((hop_count + 1) & 0x07) << 4)
        fwd_pkt = bytearray(raw_data)
        fwd_pkt[8] = new_codec
        fwd_bytes = bytes(fwd_pkt)
        with self._party_lock:
            peers = [ip for ip in self._party_devices.keys() if ip != sender_ip]
        if not peers:
            return
        if not hasattr(self, "_party_relay_sock") or self._party_relay_sock is None:
            try:
                self._party_relay_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            except Exception:
                return
        for p_ip in peers:
            try:
                self._party_relay_sock.sendto(fwd_bytes, (p_ip, AUDIO_PORT))
            except Exception:
                pass

    def _refresh_party_qr(self) -> None:
        bind_ip = "127.0.0.1"
        try:
            adapter_sel = self.adapter_combo.current()
            if 0 <= adapter_sel < len(self._adapter_data):
                bind_ip = self._adapter_data[adapter_sel].get("ip", "")
            if not bind_ip or bind_ip.startswith("127."):
                adapters = list_real_adapters()
                if adapters:
                    bind_ip = adapters[0].get("ip", "127.0.0.1")
        except Exception:
            pass

        if hasattr(self, "party_host_ip_label"):
            self.party_host_ip_label.config(text=f"Host IP: {bind_ip} : {AUDIO_PORT}")

        if not hasattr(self, "party_qr_label") or not _QR_AVAILABLE or Image is None or ImageTk is None:
            return

        host_name = socket.gethostname() or f"{_HOST_LABEL} Host"
        encoded_name = urllib.parse.quote(host_name)
        uri = f"airspeaker://join?host={bind_ip}&port={AUDIO_PORT}&name={encoded_name}"
        try:
            qr = qrcode.QRCode(
                version=1,
                error_correction=qrcode.constants.ERROR_CORRECT_L,
                box_size=3,
                border=2,
            )
            qr.add_data(uri)
            qr.make(fit=True)
            img = qr.make_image(fill_color="#000000", back_color="#FFFFFF").convert("RGB")
            img = img.resize((112, 112), Image.Resampling.NEAREST)
            self._party_qr_photo = ImageTk.PhotoImage(img)
            self.party_qr_label.config(image=self._party_qr_photo, width=112, height=112)
            self.party_qr_label.bind("<Button-1>", lambda e: self._copy_party_join_link(uri))
            self.party_qr_label.config(cursor="hand2")
        except Exception as exc:
            logger.debug("Failed to render QR code: %s", exc)

    def _copy_party_join_link(self, uri: str) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(uri)
            messagebox.showinfo(
                "Party Mode",
                f"Copied Party Join link to clipboard:\n\n{uri}\n\nShare this link or scan the QR code to join this party!",
            )
        except Exception:
            pass

    def _parse_join_uri(self, raw: str) -> Tuple[str, int]:
        raw = (raw or "").strip()
        if not raw:
            return ("", AUDIO_PORT)
        if "://" in raw:
            try:
                import urllib.parse
                parsed = urllib.parse.urlparse(raw)
                qs = urllib.parse.parse_qs(parsed.query)
                host = qs.get("host", [""])[0] or parsed.netloc.split(":")[0]
                port = int(qs.get("port", [str(AUDIO_PORT)])[0])
                if host:
                    return (host, port)
            except Exception:
                pass
        for p in ("http://", "https://", "udp://", "airspeaker://"):
            if raw.lower().startswith(p):
                raw = raw[len(p):].strip()
        raw = raw.split("/")[0].strip()
        port = AUDIO_PORT
        if ":" in raw:
            parts = raw.split(":")
            raw = parts[0].strip()
            try:
                port = int(parts[1].strip())
            except ValueError:
                port = AUDIO_PORT
        return (raw, port)

    def _on_paste_party_join_link(self) -> None:
        try:
            raw = self.root.clipboard_get().strip()
        except Exception:
            raw = ""
        if not raw:
            import tkinter.simpledialog as sd
            raw = sd.askstring("Join Party", "Enter Party Host IP or airspeaker:// join link:")
            if raw:
                raw = raw.strip()
        if not raw:
            return
        ip, port = self._parse_join_uri(raw)
        if ip:
            self.party_join_host_ip_var.set(ip)
            self.party_join_port_var.set(str(port))
            self._start_party_join()
        else:
            messagebox.showwarning("Party Mode", f"Could not recognize a valid host IP or QR link:\n{raw[:100]}")

    def _is_party_join_discovering(self) -> bool:
        if getattr(self, "_party_view_state", "CHOOSER") != "JOIN":
            return False
        if hasattr(self, "notebook") and hasattr(self, "tab_party"):
            try:
                return str(self.notebook.select()) == str(self.tab_party)
            except Exception:
                return True
        return True

    def _send_party_discover_probe(self) -> None:
        probe = {
            "type": "BEACON",
            "app": "AirSpeaker",
            "version": 1,
            "device": socket.gethostname(),
            "platform": "pc",
            "party_discover": True,
            "party_join": False,
            "is_party_host": False,
            "is_extended_host": False,
            "audio_port": int(self._get_pc_listen_port()),
        }
        targets = ["255.255.255.255"]
        for a in self._adapter_data:
            if not a.get("is_up"):
                continue
            bcast = a.get("broadcast")
            if not bcast:
                ip = a.get("ip", "")
                parts = ip.split(".")
                if len(parts) == 4 and not parts[0].startswith("127"):
                    bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
            if bcast and bcast not in targets:
                targets.append(bcast)
        for t in targets:
            send_control_message(t, probe, CONTROL_PORT)

    def _on_notebook_tab_changed(self, event=None) -> None:
        self._sync_pill_tab_styles()
        if self._is_party_join_discovering():
            self._send_party_discover_probe()
            self._refresh_discovered_hosts_ui()
        elif not self._party_joined_active:
            self._discovered_party_hosts.clear()
            self._refresh_discovered_hosts_ui()
        # Immediately repaint the newly visible tab's delay graph if history exists
        if getattr(self, "_delay_history", None):
            try:
                est_total, _ = self._compute_expected_delay_ms()
                tgt = float(self.custom_buffer_var.get() or 30.0)
                cur = float(self._delay_history[-1])
                self._draw_delay_graph(cur, tgt, est_total, int(self._phone_stats.get("lost_packets", 0) or 0), append_history=False)
            except Exception:
                pass

    def _on_rescan_party_hosts(self) -> None:
        self._send_party_discover_probe()
        self._refresh_discovered_hosts_ui()

    def _join_discovered_host(self, ip: str, port: int = AUDIO_PORT) -> None:
        if self._party_joined_active:
            self._stop_party_join()
        self.party_join_host_ip_var.set(ip)
        self.party_join_port_var.set(str(port))
        self._start_party_join()

    def _refresh_discovered_hosts_ui(self) -> None:
        container = getattr(self, "party_hosts_container", None)
        if container is None:
            return
        now = time.monotonic()
        to_del = [ip for ip, data in self._discovered_party_hosts.items() if (now - data.get("last_seen", 0)) > 6.0]
        for ip in to_del:
            self._discovered_party_hosts.pop(ip, None)

        for child in list(container.winfo_children()):
            child.destroy()

        if not self._discovered_party_hosts:
            tk.Label(
                container, text="No active party hosts detected yet — tap Rescan or paste a join link",
                bg=PANEL_BG, fg=FG_MUTED, font=FONT_MONO_SM, pady=12
            ).pack(fill="x")
        else:
            cur_ip = self.party_join_host_ip_var.get().strip()
            for ip, data in self._discovered_party_hosts.items():
                name = data.get("name", "Host")
                port = int(data.get("port", AUDIO_PORT))
                is_active = self._party_joined_active and (ip == cur_ip)
                card = tk.Frame(
                    container, bg=CARD_BG,
                    highlightbackground=ACCENT if is_active else BORDER_COL,
                    highlightthickness=1, padx=8, pady=6
                )
                card.pack(fill="x", pady=2)
                info = tk.Label(
                    card, text=f"{name}  •  {ip}:{port}",
                    bg=CARD_BG, fg=ACCENT if is_active else FG, font=FONT_MONO_SM, anchor="w"
                )
                info.pack(side="left", fill="x", expand=True)
                StudioButton(
                    card,
                    text="Leave" if is_active else "Join",
                    bg=ERROR_BG if is_active else ACCENT_BG,
                    fg=ERROR_COLOR if is_active else ACCENT,
                    font=FONT_MONO_BOLD, padx=10, pady=2, cursor="hand2",
                    command=(self._stop_party_join if is_active else lambda h=ip, p=port: self._join_discovered_host(h, p)),
                ).pack(side="right")

    def _on_select_discovered_host(self, event=None) -> None:
        if not self.party_join_host_ip_var.get().strip() and self._discovered_party_hosts:
            first_ip = next(iter(self._discovered_party_hosts))
            self.party_join_host_ip_var.set(first_ip)
            self.party_join_port_var.set(str(self._discovered_party_hosts[first_ip].get("port", AUDIO_PORT)))

    def _on_join_selected_host(self) -> None:
        if self._party_joined_active:
            self._stop_party_join()
            return
        self._on_select_discovered_host()
        if not self.party_join_host_ip_var.get().strip():
            self._on_paste_party_join_link()
            return
        self._start_party_join()

    def _toggle_party_join(self) -> None:
        if self._party_join_receiver and self._party_join_receiver.is_running:
            self._stop_party_join()
        else:
            self._start_party_join()

    def _start_party_join(self) -> None:
        if self._play_active or (self._phone_receiver and self._phone_receiver.is_running):
            self._stop_audio_receiver()
        if self._streaming:
            self._stop_stream(from_party=False)
            self._stop_stream(from_party=True)
        if self._control_listener:
            self._control_listener.set_play_state(False, target_server_ip="")

        host_ip = self.party_join_host_ip_var.get().strip()
        if not host_ip:
            self._on_select_discovered_host()
            host_ip = self.party_join_host_ip_var.get().strip()

        if not host_ip:
            messagebox.showwarning("Party Mode", "Please select an active Party Host from the list or paste a link/IP.")
            return

        try:
            port = int(self.party_join_port_var.get().strip())
        except ValueError:
            port = AUDIO_PORT
            self.party_join_port_var.set(str(AUDIO_PORT))

        pc_out_idx = self._selected_pc_output_index()

        try:
            self._party_join_receiver = AudioReceiver(
                port=port,
                output_device_index=pc_out_idx,
                target_buffer_ms=self.custom_buffer_var.get(),
                auto_mode=(self.buffer_mode_var.get() == "AUTO"),
                on_stats=self._on_party_join_stats,
                on_packet=self._relay_party_packet,
            )
            self._party_join_receiver.set_volume_gain(self.volume_gain_var.get())
            self._party_join_receiver.set_muted(self.muted_var.get())
            self._party_join_receiver.set_allowed_sender_ip(host_ip, require_match=True)
            if not self._party_join_receiver.start():
                raise RuntimeError(f"Could not bind UDP port {port} or open audio output device")
            self._on_eq_changed()
            if hasattr(self, "party_join_status_label"):
                self.party_join_status_label.config(fg=PRIMARY)
        except Exception as exc:
            messagebox.showerror("Party Mode", f"Failed to start party audio receiver on port {port}:\n{exc}")
            self._party_join_receiver = None
            return

        try:
            send_control_message(
                host_ip,
                {
                    "type": "BEACON",
                    "app": "AirSpeaker",
                    "version": 1,
                    "party_join": True,
                    "party_host_ip": host_ip,
                    "is_party_host": False,
                    "is_extended_host": bool(self.party_extend_var.get()),
                    "device": socket.gethostname(),
                    "audio_port": port,
                },
                CONTROL_PORT,
            )
        except Exception:
            pass

        self.party_join_btn.config(
            text="Leave Party", bg=ERROR_BG, fg=ERROR_COLOR,
            activebackground="#5A2229", activeforeground="#FFFFFF"
        )
        self.party_join_status_var.set(f"Connected to {host_ip}:{port}")
        self._party_joined_active = True
        if hasattr(self, "party_extend_card"):
            self.party_extend_card.pack(fill="x", pady=(0, 8))
        self._refresh_discovered_hosts_ui()
        logger.info("Joined party at %s:%d", host_ip, port)

    def _stop_party_join(self) -> None:
        host_ip = self.party_join_host_ip_var.get().strip()
        if host_ip:
            try:
                send_control_message(
                    host_ip,
                    {
                        "type": "BEACON",
                        "app": "AirSpeaker",
                        "version": 1,
                        "party_join": False,
                        "party_leave": True,
                        "party_host_ip": host_ip,
                        "is_party_host": False,
                        "is_extended_host": False,
                        "device": socket.gethostname(),
                        "audio_port": AUDIO_PORT,
                    },
                    CONTROL_PORT,
                )
            except Exception:
                pass
        if self._party_join_receiver:
            self._party_join_receiver.stop()
            self._party_join_receiver = None
        if hasattr(self, "_party_relay_sock") and self._party_relay_sock:
            try:
                self._party_relay_sock.close()
            except Exception:
                pass
            self._party_relay_sock = None
        if hasattr(self, "party_join_btn"):
            self.party_join_btn.config(
                text="Join Party Stream", bg=ACCENT_BG, fg=ACCENT,
                activebackground="#194E38", activeforeground=ACCENT_FG
            )
        self._party_joined_active = False
        self.party_extend_var.set(False)
        if self._control_listener and not self._party_streaming:
            self._control_listener.set_party_mode(False)
        if hasattr(self, "party_extend_card"):
            self.party_extend_card.pack_forget()
        if hasattr(self, "party_extend_details_frame"):
            self.party_extend_details_frame.pack_forget()
        if hasattr(self, "btn_party_extend"):
            self.btn_party_extend.config(
                text="Enable Repeater",
                bg=INPUT_BG, fg=PRIMARY,
                activebackground=PRIMARY_BG, activeforeground=PRIMARY_FG
            )
        self.party_join_status_var.set("Standby — Select an active host below or paste a join link")
        if hasattr(self, "party_join_status_label"):
            self.party_join_status_label.config(fg=PRIMARY)
        self._refresh_discovered_hosts_ui()
        logger.info("Left party stream")

    def _on_party_join_stats(self, pps: int) -> None:
        self._party_join_rx_pps = pps
        self._ui_queue.put(("party_join_pps", pps))

    def _clear_connected_peer(self, peer_ip: str = "", clear_manual: bool = False) -> None:
        cur_ip = self.ip_var.get().strip()
        if peer_ip and cur_ip and peer_ip != cur_ip:
            return
        if self._manual_ip_override is not None:
            if clear_manual and (not peer_ip or self._manual_ip_override == peer_ip):
                self._manual_ip_override = None
            elif not clear_manual:
                return
        if not cur_ip and self._last_phone_seen_time == 0.0 and self._connected_phone_name == "Waiting for phone...":
            return

        old_name = self._connected_phone_name
        self._last_phone_seen_time = 0.0
        self._last_phone_rx_pps_time = 0.0
        self._phone_stats = {}
        self._connected_phone_name = "Waiting for phone..."
        if cur_ip:
            self._peer_device_playing.pop(cur_ip, None)
        if old_name:
            self._peer_device_playing.pop(old_name, None)

        self.ip_var.set("")
        self.conn_device_name_var.set("Waiting for phone connection...")
        self.conn_device_ip_var.set("Open AirSpeaker on your phone (Auto-Discovery active)")
        self.phone_ip_var.set("Destination: --")
        self.latency_var.set("Phone Buffer: --")
        self.loss_var.set("Dropped: 0")

        if self._control_listener:
            self._control_listener.set_target_ip("")
        if self._normal_streaming and self._udp_sender:
            self._udp_sender.clear_primary_target()

        self._update_combined_status()
        if not getattr(self, "_play_selected_server_ip", "") and not getattr(self, "_party_devices", None):
            self._update_sync_badge("disconnected")
        self._schedule_save_config(250)

    def _on_manual_ip_applied(self, event=None) -> None:
        new_ip, new_port = self._sanitize_ip_and_port()
        if not new_ip:
            self._clear_connected_peer(clear_manual=True)
            return
        self._manual_ip_override = new_ip
        if self._control_listener:
            self._control_listener.set_target_ip(new_ip)
        self.phone_ip_var.set(f"Phone: {new_ip}")
        self.conn_device_ip_var.set(f"{new_ip}  •  TARGET SET")
        if self._normal_streaming and self._udp_sender:
            self._udp_sender.update_target(new_ip, new_port)
            self._update_combined_status()
        if not getattr(self, "_play_selected_server_ip", "") and not getattr(self, "_party_devices", None):
            self._update_sync_badge("disconnected")
        self._schedule_save_config(250)
        send_control_message(new_ip, self._get_current_config(), CONTROL_PORT)

    # ------------------------------------------------------------------
    # Settings & 2-Way Sync Engine
    # ------------------------------------------------------------------

    def _compute_expected_delay_ms(self) -> Tuple[int, str]:
        codec = self.codec_var.get()
        try:
            bitrate = int(self.bitrate_var.get() or "128")
        except ValueError:
            bitrate = 128
        frame_ms = 5 if codec == CODEC_PCM16 else int(self.frame_ms_var.get() or "5")
        try:
            buf_ms = int(self.custom_buffer_var.get() or 30)
        except ValueError:
            buf_ms = 30
        capture_ms = 10  # WASAPI shared loopback period
        hw_ms = 10       # Android Oboe low-latency burst
        if codec == CODEC_PCM16:
            codec_net_ms = 3
            quality_note = "Lossless 1536 kbps"
        else:
            if bitrate <= 32:
                codec_net_ms = 9
                quality_note = f"Opus {bitrate}k (Voice/Low BW)"
            elif bitrate <= 96:
                codec_net_ms = 6
                quality_note = f"Opus {bitrate}k (Balanced)"
            elif bitrate <= 192:
                codec_net_ms = 5
                quality_note = f"Opus {bitrate}k (High Quality)"
            else:
                codec_net_ms = 6
                quality_note = f"Opus {bitrate}k (Studio Max)"
        total_ms = capture_ms + frame_ms + codec_net_ms + buf_ms + hw_ms
        buf_note = f"Auto {buf_ms}ms" if self.buffer_mode_var.get() == "AUTO" else f"{buf_ms}ms buf"
        return total_ms, f"Expected Delay: ~{total_ms} ms ({quality_note}, {frame_ms}ms frame + {buf_note})"

    def _update_expected_delay_label(self) -> None:
        _, text = self._compute_expected_delay_ms()
        self.expected_delay_var.set(text)

    def _update_party_join_host_cfg_label(self) -> None:
        codec_str = f"Opus {self.bitrate_var.get()} kbps ({self.frame_ms_var.get()}ms)" if self.codec_var.get() == CODEC_OPUS else "Lossless PCM16 (5ms)"
        bmode = self.buffer_mode_var.get()
        bms = self.custom_buffer_var.get()
        self.party_join_host_cfg_var.set(
            f"🔒 Controlled by Party Host: {codec_str}  •  Buffer: {bmode} ({bms:.1f} ms)\n"
            f"Only the Party Host can change bitrate, buffer size, and target delay."
        )

    def _send_config_reliable(self, targets: List[str], cfg: Dict[str, Any]) -> None:
        clean_targets = []
        for t in targets:
            ip = (t or "").strip()
            if ip and ip not in ("0.0.0.0", "127.0.0.1") and ip not in clean_targets:
                clean_targets.append(ip)
        if not clean_targets:
            return
        for tip in clean_targets:
            send_control_message(tip, cfg, CONTROL_PORT)
        # Redundant 80ms retry with identical sync_id/rev so single Wi-Fi UDP drops never require a second click
        def _retry():
            for tip in clean_targets:
                send_control_message(tip, cfg, CONTROL_PORT)
        self.root.after(80, _retry)

    def _on_slider_press(self, event=None) -> None:
        self._is_dragging_slider = True
        self._last_local_slider_time = time.monotonic()

    def _on_buffer_slider_release(self, event=None) -> None:
        self._is_dragging_slider = False
        self._last_local_slider_time = time.monotonic()
        if self._buffer_sync_after_id is not None:
            try:
                self.root.after_cancel(self._buffer_sync_after_id)
            except Exception:
                pass
            self._buffer_sync_after_id = None
        self._on_local_setting_changed()

    def _on_gain_slider_release(self, event=None) -> None:
        self._is_dragging_slider = False
        self._last_local_slider_time = time.monotonic()
        if self._gain_sync_after_id is not None:
            try:
                self.root.after_cancel(self._gain_sync_after_id)
            except Exception:
                pass
            self._gain_sync_after_id = None
        self._on_local_setting_changed()

    def _get_current_config(self) -> Dict[str, Any]:
        sync_id = (int(time.time() * 1000) ^ (self._config_rev << 12) ^ self._session_id) & 0x7FFFFFFF
        is_host = bool(self._party_streaming)
        cfg = {
            "type": "CONFIG_SYNC",
            "session_id": self._session_id,
            "rev": self._config_rev,
            "sync_id": sync_id,
            "direction": self.direction_var.get(),
            "pc_source": "SYSTEM_AUDIO",
            "phone_source": "INTERNAL_AUDIO",
            "audio_profile": self.audio_profile_var.get(),
            "codec": self.codec_var.get(),
            "opus_bitrate_kbps": int(self.bitrate_var.get()),
            "frame_ms": int(self.frame_ms_var.get()),
            "buffer_mode": self.buffer_mode_var.get(),
            "custom_buffer_ms": self.custom_buffer_var.get(),
            "auto_buffer": (self.buffer_mode_var.get() == "AUTO"),
            "volume_gain": self.volume_gain_var.get(),
            "muted": self.muted_var.get(),
            "pc_name": socket.gethostname(),
            "pc_streaming": bool(self._streaming),
            "party_mode": is_host,
            "is_party_host": is_host,
            "party_host_sync": is_host,
            "party_ips": self._get_all_target_ips(),
        }
        if self._play_selected_server_ip and not self._party_joined_active and not is_host and not self._normal_streaming:
            cfg["target_server_ip"] = self._play_selected_server_ip
        return cfg

    def _on_local_setting_changed(self) -> None:
        if self._suppress_sync:
            return
        self._update_expected_delay_label()
        self._update_party_join_host_cfg_label()

        # Party Joiners cannot override Host bitrate, buffer size, or target delay
        if self._party_joined_active:
            return

        self._config_rev += 1
        self.sync_rev_label.config(text=f"Sync Rev: {self._config_rev}")
        cfg = self._get_current_config()
        self._schedule_save_config(250)

        if self._streaming:
            c = self.codec_var.get()
            f_ms = int(self.frame_ms_var.get())
            if c == CODEC_PCM16 and f_ms != 5:
                f_ms = 5
                self.frame_ms_var.set("5")
            br = int(self.bitrate_var.get()) * 1000
            gain = self.volume_gain_var.get()
            muted = self.muted_var.get()

            if self._audio_capture:
                self._audio_capture.set_frame_ms(f_ms)

            if self._udp_sender:
                self._udp_sender.set_codec_and_bitrate(c, br, f_ms)
                self._udp_sender.set_routing_and_gain(True, 1.0, muted)

        if self._party_streaming:
            targets = self._get_all_target_ips()
            if targets:
                self._send_config_reliable(targets, cfg)
                if callable(getattr(self, "_update_sync_badge", None)):
                    self._update_sync_badge("sending")
        else:
            play_tgt = getattr(self, "_play_selected_server_ip", "")
            serve_tgts = [t for t in self._get_all_target_ips() if t and t != play_tgt]
            sent_any = False
            if play_tgt:
                play_cfg = dict(cfg)
                play_cfg["target_server_ip"] = play_tgt
                self._send_config_reliable([play_tgt], play_cfg)
                sent_any = True
            if serve_tgts:
                serve_cfg = dict(cfg)
                serve_cfg.pop("target_server_ip", None)
                self._send_config_reliable(serve_tgts, serve_cfg)
                sent_any = True
            if sent_any and callable(getattr(self, "_update_sync_badge", None)):
                self._update_sync_badge("sending")

    def _on_audio_profile_selected(self) -> None:
        prof = self.audio_profile_var.get()
        if prof != "CUSTOM":
            self._apply_profile_presets(prof)
        self._on_local_setting_changed()

    def _apply_profile_presets(self, profile: str) -> None:
        self._suppress_sync = True
        try:
            if profile == "QUALITY":
                self.codec_var.set(CODEC_OPUS)
                self.bitrate_var.set("256")
                self.frame_ms_var.set("10")
                self.buffer_mode_var.set("HIGH")
                self.custom_buffer_var.set(80.0)
            elif profile == "GAMING":
                self.codec_var.set(CODEC_OPUS)
                self.bitrate_var.set("128")
                self.frame_ms_var.set("5")
                self.buffer_mode_var.set("LOW")
                self.custom_buffer_var.set(20.0)
            elif profile == "BALANCED":
                self.codec_var.set(CODEC_OPUS)
                self.bitrate_var.set("192")
                self.frame_ms_var.set("5")
                self.buffer_mode_var.set("AUTO")
                self.custom_buffer_var.set(30.0)
            for lbl in getattr(self, "_buffer_val_labels", []):
                try:
                    lbl.config(text=f"{self.custom_buffer_var.get():.1f} ms")
                except Exception:
                    pass
            if hasattr(self, "buffer_val_label"):
                self.buffer_val_label.config(text=f"{self.custom_buffer_var.get():.1f} ms")
            if self._phone_receiver:
                self._phone_receiver.set_target_buffer_ms(self.custom_buffer_var.get())
                self._phone_receiver.set_auto_mode(self.buffer_mode_var.get() == "AUTO")
            if self._party_join_receiver:
                self._party_join_receiver.set_target_buffer_ms(self.custom_buffer_var.get())
                self._party_join_receiver.set_auto_mode(self.buffer_mode_var.get() == "AUTO")
            self._update_codec_ui_state()
            self._last_buf_slider_val = round(float(self.custom_buffer_var.get()), 1)
            self._last_gain_slider_val = round(float(self.volume_gain_var.get()), 2)
            if hasattr(self, "root") and hasattr(self.root, "update_idletasks"):
                try:
                    self.root.update_idletasks()
                except Exception:
                    pass
        finally:
            self._suppress_sync = False

    def _update_codec_ui_state(self) -> None:
        is_opus = (self.codec_var.get() == CODEC_OPUS)
        state = "readonly" if is_opus else "disabled"
        if hasattr(self, "bitrate_combo_tab1"):
            self.bitrate_combo_tab1.config(state=state)
        if hasattr(self, "bitrate_combo_tab2"):
            self.bitrate_combo_tab2.config(state=state)
        if hasattr(self, "bitrate_combo_party_host"):
            self.bitrate_combo_party_host.config(state=state)
        if hasattr(self, "frame_combo_tab2"):
            self.frame_combo_tab2.config(state=state)
        if not is_opus and self.frame_ms_var.get() != "5":
            self.frame_ms_var.set("5")

    def _on_codec_changed(self) -> None:
        if not self._suppress_sync:
            self.audio_profile_var.set("CUSTOM")
        self._update_codec_ui_state()
        self._on_local_setting_changed()

    def _on_bitrate_changed(self) -> None:
        if not self._suppress_sync:
            self.audio_profile_var.set("CUSTOM")
        self._on_local_setting_changed()

    def _on_frame_ms_changed(self) -> None:
        if not self._suppress_sync:
            self.audio_profile_var.set("CUSTOM")
        self._on_local_setting_changed()



    def _on_buffer_mode_changed(self) -> None:
        if self._suppress_sync or self._party_joined_active:
            return
        self._suppress_sync = True
        try:
            self.audio_profile_var.set("CUSTOM")
            mode = self.buffer_mode_var.get()
            if mode == "LOW":
                self.custom_buffer_var.set(20.0)
            elif mode == "MEDIUM":
                self.custom_buffer_var.set(40.0)
            elif mode == "HIGH":
                self.custom_buffer_var.set(80.0)
            cur_ms = round(float(self.custom_buffer_var.get()), 1)
            self._last_buf_slider_val = cur_ms
            for lbl in getattr(self, "_buffer_val_labels", []):
                try:
                    lbl.config(text=f"{cur_ms:.1f} ms")
                except Exception:
                    pass
            if hasattr(self, "buffer_val_label"):
                self.buffer_val_label.config(text=f"{cur_ms:.1f} ms")
            if hasattr(self, "play_target_var"):
                self.play_target_var.set(f"{cur_ms:.1f} ms")
            is_auto = (mode == "AUTO")
            if self._phone_receiver:
                self._phone_receiver.set_auto_mode(is_auto)
                self._phone_receiver.set_target_buffer_ms(cur_ms)
            if self._party_join_receiver:
                self._party_join_receiver.set_auto_mode(is_auto)
                self._party_join_receiver.set_target_buffer_ms(cur_ms)
        finally:
            self._suppress_sync = False
        self._on_local_setting_changed()

    def _on_buffer_slider_changed(self, val) -> None:
        if self._suppress_sync or self._party_joined_active:
            return
        fval = round(float(val), 1)
        if getattr(self, "_last_buf_slider_val", None) == fval:
            return
        self._last_buf_slider_val = fval
        self._last_local_slider_time = time.monotonic()

        for lbl in getattr(self, "_buffer_val_labels", []):
            try:
                lbl.config(text=f"{fval:.1f} ms")
            except Exception:
                pass
        if hasattr(self, "buffer_val_label"):
            self.buffer_val_label.config(text=f"{fval:.1f} ms")
        if hasattr(self, "play_target_var"):
            self.play_target_var.set(f"{fval:.1f} ms")
        if self._phone_receiver:
            self._phone_receiver.set_auto_mode(False)
            self._phone_receiver.set_target_buffer_ms(fval)
        if self._party_join_receiver:
            self._party_join_receiver.set_auto_mode(False)
            self._party_join_receiver.set_target_buffer_ms(fval)
        self.buffer_mode_var.set("CUSTOM")
        self.audio_profile_var.set("CUSTOM")
        self._update_expected_delay_label()
        if self._buffer_sync_after_id is not None:
            try:
                self.root.after_cancel(self._buffer_sync_after_id)
            except Exception:
                pass
        self._buffer_sync_after_id = self.root.after(50, self._on_local_setting_changed)

    def _set_os_volume_async(self, vol: float, muted: bool) -> None:
        if sys.platform.startswith("win"):
            set_system_volume_and_mute(vol, muted)
        else:
            threading.Thread(
                target=set_system_volume_and_mute,
                args=(vol, muted),
                name="SetVolThread",
                daemon=True,
            ).start()

    def _on_gain_slider_changed(self, val) -> None:
        if self._suppress_sync:
            return
        gain = round(float(val), 2)
        if getattr(self, "_last_gain_slider_val", None) == gain:
            return
        self._last_gain_slider_val = gain
        self._last_local_slider_time = time.monotonic()

        pct_text = f"{int(round(gain * 100))}%"
        self.gain_val_label.config(text=pct_text)
        if hasattr(self, "conn_vol_pct_label"):
            self.conn_vol_pct_label.config(text=pct_text)

        muted = self.muted_var.get()
        sync_os = bool(getattr(self, "sync_os_vol_var", None) and self.sync_os_vol_var.get())
        rx_gain = max(1.0, gain) if sync_os else gain
        if self._udp_sender:
            self._udp_sender.set_routing_and_gain(True, 1.0, muted)
        if self._phone_receiver:
            self._phone_receiver.set_volume_gain(rx_gain)
        if self._party_join_receiver:
            self._party_join_receiver.set_volume_gain(rx_gain)

        if sync_os:
            vs_active = bool(self._streaming and getattr(self, "use_virtual_speaker_var", None) and self.use_virtual_speaker_var.get())
            if not vs_active:
                os_target = min(1.0, max(0.0, gain))
                self._set_os_volume_async(os_target, muted)
                self._last_os_vol = os_target

        if self._party_joined_active:
            return

        if hasattr(self, "_gain_sync_after_id") and self._gain_sync_after_id:
            try:
                self.root.after_cancel(self._gain_sync_after_id)
            except Exception:
                pass
        self._gain_sync_after_id = self.root.after(50, self._on_local_setting_changed)

    def _toggle_mute(self) -> None:
        m = not self.muted_var.get()
        self.muted_var.set(m)
        self.mute_btn.config(bg=ERROR_BG if m else INPUT_BG, text="MUTED" if m else "MUTE")
        if hasattr(self, "conn_mute_icon_btn"):
            self.conn_mute_icon_btn.config(text="🔇" if m else "🔊")
        if self._udp_sender:
            self._udp_sender.set_routing_and_gain(True, 1.0, m)
        if self._phone_receiver:
            self._phone_receiver.set_muted(m)
        if self._party_join_receiver:
            self._party_join_receiver.set_muted(m)
        if getattr(self, "sync_os_vol_var", None) and self.sync_os_vol_var.get():
            vs_active = bool(self._streaming and getattr(self, "use_virtual_speaker_var", None) and self.use_virtual_speaker_var.get())
            if not vs_active:
                self._set_os_volume_async(self.volume_gain_var.get(), m)
                self._last_os_mute = m
        self._on_local_setting_changed()

    def _on_config_request(self, msg: dict) -> None:
        self._ui_queue.put(("config_request", msg))

    def _send_config_request(self, target_ip: str) -> None:
        clean_ip = (target_ip or "").strip()
        if not clean_ip or clean_ip in ("0.0.0.0", "127.0.0.1", "255.255.255.255"):
            return
        req = {
            "type": "CONFIG_REQUEST",
            "app": "AirSpeaker",
            "device": socket.gethostname(),
            "target_server_ip": clean_ip,
        }
        self._send_config_reliable([clean_ip], req)

    def _on_config_sync_received(self, msg: dict) -> None:
        self._ui_queue.put(("config_sync", msg))

    def _on_party_kicked(self, msg: dict) -> None:
        target_ip = (msg.get("target_ip") or "").strip()
        if target_ip:
            local_ips = {a.get("ip") for a in self._adapter_data if a.get("ip")}
            if local_ips and target_ip not in local_ips:
                return
        reason = msg.get("reason", "Removed by party host")
        self._ui_queue.put(("party_kick", reason))

    def _handle_party_kicked(self, reason: str) -> None:
        if self._party_join_receiver and self._party_join_receiver.is_running:
            self._stop_party_join()
        self.party_join_status_var.set(f"KICKED: {reason}")
        if hasattr(self, "party_join_status_label"):
            try:
                self.party_join_status_label.config(fg=ERROR_COLOR)
            except Exception:
                pass

    def _is_ip_recently_seen(self, ip: str, max_age: float = 3.5) -> bool:
        clean = (ip or "").strip()
        if not clean or clean in ("127.0.0.1", "0.0.0.0", "255.255.255.255"):
            return False
        return (time.monotonic() - self._peer_last_seen.get(clean, 0.0)) < max_age

    def _apply_incoming_config(self, msg: dict) -> None:
        if not isinstance(msg, dict):
            return

        sender_ip = msg.get("_sender_ip", "")

        targeted_us, targeted_other = self._check_target_server_ownership(msg)
        if targeted_other:
            return
        if not self._party_joined_active:
            cur_paired_ip = self.ip_var.get().strip()
            play_sel = self._play_selected_server_ip
            servers_map = getattr(self, "_discovered_servers", None)
            play_entry = servers_map.get(play_sel, {}) if isinstance(servers_map, dict) and play_sel else {}
            play_all_ips = play_entry.get("all_ips") if isinstance(play_entry, dict) else None
            matches_play = bool(play_sel and (sender_ip == play_sel or (play_all_ips and sender_ip in play_all_ips)))
            matches_serve = bool(
                (not self._party_streaming) and (
                    targeted_us
                    or (self._manual_ip_override is not None and sender_ip == self._manual_ip_override)
                    or (bool(cur_paired_ip) and sender_ip == cur_paired_ip)
                )
            )
            if self._play_active:
                if not (matches_play or matches_serve):
                    return
            elif not (matches_play or matches_serve):
                return

        # Party Host Authority: Host rejects all joiner CONFIG_SYNC overrides
        is_party_host_active = bool(self._party_streaming)
        if is_party_host_active:
            with self._party_lock:
                is_known_joiner = sender_ip in self._party_devices
            if is_known_joiner or msg.get("party_join") is True or not msg.get("is_party_host", False):
                # Still allow iOS force_pcm compatibility downgrade if an iOS joiner requires PCM16
                dev_name_chk = str(msg.get("device", "")).lower()
                if (msg.get("force_pcm") is True or msg.get("platform") == "ios" or "iphone" in dev_name_chk or "ipad" in dev_name_chk) and self._is_active_tx_target(sender_ip) and self.codec_var.get() != CODEC_PCM16:
                    self._suppress_sync = True
                    try:
                        self.codec_var.set(CODEC_PCM16)
                        self._update_codec_ui_state()
                    finally:
                        self._suppress_sync = False
                    self._on_local_setting_changed()
                return

        # Party Joiner Authority: Joiners ONLY accept CONFIG_SYNC from their active Party Host
        is_party_host_sync = bool(msg.get("party_host_sync") or msg.get("is_party_host"))
        if self._party_joined_active:
            joined_host = self.party_join_host_ip_var.get().strip()
            if joined_host and sender_ip and sender_ip != joined_host:
                return

        try:
            incoming_rev = int(msg.get("rev", 0))
        except (ValueError, TypeError):
            incoming_rev = 0

        incoming_sync_id = msg.get("sync_id")
        incoming_session_id = msg.get("session_id")
        force_sync = bool(msg.get("force_sync", False))
        dev_name = msg.get("device", "")
        is_ios_sender = (
            msg.get("force_pcm") is True
            or msg.get("platform") == "ios"
            or ("iphone" in dev_name.lower())
            or ("ipad" in dev_name.lower())
        )
        allow_pcm_override = is_ios_sender and self._is_active_tx_target(sender_ip) and (self.codec_var.get() != CODEC_PCM16)

        if incoming_sync_id is not None and incoming_sync_id in self._seen_sync_ids:
            return

        if incoming_session_id is not None:
            try:
                sess_key = int(incoming_session_id)
            except (ValueError, TypeError):
                sess_key = 0
            last_sess_rev = self._last_applied_rev_by_session.get(sess_key, 0)
            if incoming_rev <= last_sess_rev and not allow_pcm_override and not force_sync:
                return
            self._last_applied_rev_by_session[sess_key] = incoming_rev
        else:
            if incoming_sync_id is not None:
                if incoming_rev < self._config_rev and not allow_pcm_override and not force_sync:
                    return
            elif incoming_rev <= self._config_rev and not allow_pcm_override and not force_sync:
                return

        if incoming_sync_id is not None:
            self._seen_sync_ids.append(incoming_sync_id)

        slider_protected = (not self._party_joined_active) and (
            self._is_dragging_slider or (time.monotonic() - self._last_local_slider_time) < 0.35
        )

        self._suppress_sync = True
        try:
            self._config_rev = max(self._config_rev, incoming_rev)
            self.sync_rev_label.config(text=f"Sync Rev: {self._config_rev}")

            if dev_name and dev_name != "Android" and not self._party_joined_active:
                self._connected_phone_name = dev_name
                self.conn_device_name_var.set(dev_name)
            if sender_ip and not self._party_joined_active:
                if targeted_us and self._manual_ip_override is None and not self.ip_var.get().strip():
                    self.ip_var.set(sender_ip)
                if targeted_us or (self.ip_var.get().strip() and sender_ip == self.ip_var.get().strip()):
                    self.conn_device_ip_var.set(f"{sender_ip}  •  CONNECTED")

            if is_ios_sender and self._is_active_tx_target(sender_ip):
                self.codec_var.set(CODEC_PCM16)
                self._update_codec_ui_state()
            elif "codec" in msg:
                try:
                    c_val = int(msg["codec"])
                    if c_val in (CODEC_PCM16, CODEC_OPUS):
                        self.codec_var.set(c_val)
                except (ValueError, TypeError):
                    pass

            if "opus_bitrate_kbps" in msg:
                try:
                    b_val = str(int(msg["opus_bitrate_kbps"]))
                    if b_val in OPUS_BITRATES:
                        self.bitrate_var.set(b_val)
                except (ValueError, TypeError):
                    pass

            if "audio_profile" in msg:
                prof = msg["audio_profile"]
                self.audio_profile_var.set(prof)
                if "frame_ms" not in msg:
                    if prof == "QUALITY":
                        self.frame_ms_var.set("10")
                    elif prof in ("GAMING", "BALANCED"):
                        self.frame_ms_var.set("5")

            if "frame_ms" in msg:
                try:
                    f_val = str(int(msg["frame_ms"]))
                    if f_val in FRAME_SIZES_MS:
                        self.frame_ms_var.set(f_val)
                except (ValueError, TypeError):
                    pass

            if not slider_protected:
                buf_after = getattr(self, "_buffer_sync_after_id", None)
                if buf_after is not None and hasattr(self, "root"):
                    try:
                        self.root.after_cancel(buf_after)
                    except Exception:
                        pass
                    self._buffer_sync_after_id = None
                gain_after = getattr(self, "_gain_sync_after_id", None)
                if gain_after is not None and hasattr(self, "root"):
                    try:
                        self.root.after_cancel(gain_after)
                    except Exception:
                        pass
                    self._gain_sync_after_id = None

                if "buffer_mode" in msg:
                    bmode = str(msg["buffer_mode"])
                    if bmode in ("LOW", "MEDIUM", "HIGH", "AUTO", "CUSTOM"):
                        self.buffer_mode_var.set(bmode)
                        if "custom_buffer_ms" not in msg and bmode in ("LOW", "MEDIUM", "HIGH"):
                            preset_ms = {"LOW": 20.0, "MEDIUM": 40.0, "HIGH": 80.0}[bmode]
                            self._last_buf_slider_val = round(preset_ms, 1)
                            self.custom_buffer_var.set(preset_ms)
                            for lbl in getattr(self, "_buffer_val_labels", []):
                                try:
                                    lbl.config(text=f"{preset_ms:.1f} ms")
                                except Exception:
                                    pass
                            if hasattr(self, "buffer_val_label"):
                                self.buffer_val_label.config(text=f"{preset_ms:.1f} ms")
                            if hasattr(self, "play_target_var"):
                                self.play_target_var.set(f"{preset_ms:.1f} ms")
                            if self._phone_receiver:
                                self._phone_receiver.set_target_buffer_ms(preset_ms)
                            if self._party_join_receiver:
                                self._party_join_receiver.set_target_buffer_ms(preset_ms)

                is_auto_sync = (self.buffer_mode_var.get() == "AUTO")
                if "auto_buffer" in msg:
                    is_auto_sync = bool(msg["auto_buffer"])
                if self._phone_receiver:
                    self._phone_receiver.set_auto_mode(is_auto_sync)
                if self._party_join_receiver:
                    self._party_join_receiver.set_auto_mode(is_auto_sync)

                if "custom_buffer_ms" in msg:
                    try:
                        c = float(msg["custom_buffer_ms"])
                        if math.isfinite(c):
                            c = max(10.0, min(200.0, round(c / 2.5) * 2.5))
                            self._last_buf_slider_val = round(c, 1)
                            self.custom_buffer_var.set(c)
                            for lbl in getattr(self, "_buffer_val_labels", []):
                                try:
                                    lbl.config(text=f"{c:.1f} ms")
                                except Exception:
                                    pass
                            if hasattr(self, "buffer_val_label"):
                                self.buffer_val_label.config(text=f"{c:.1f} ms")
                            if hasattr(self, "play_target_var"):
                                self.play_target_var.set(f"{c:.1f} ms")
                            if self._phone_receiver:
                                self._phone_receiver.set_target_buffer_ms(c)
                            if self._party_join_receiver:
                                self._party_join_receiver.set_target_buffer_ms(c)
                    except (ValueError, TypeError):
                        pass

                # In Party Joiner mode, preserve each joiner's own local volume & mute
                if not (self._party_joined_active and is_party_host_sync):
                    vol_or_mute_updated = False
                    if "volume_gain" in msg:
                        try:
                            g = float(msg["volume_gain"])
                            if math.isfinite(g):
                                g = max(0.0, min(2.0, round(g / 0.02) * 0.02))
                                self._last_gain_slider_val = round(g, 2)
                                self.volume_gain_var.set(g)
                                self.gain_val_label.config(text=f"{int(round(g * 100))}%")
                                if hasattr(self, "conn_vol_pct_label"):
                                    self.conn_vol_pct_label.config(text=f"{int(round(g * 100))}%")
                                sync_os = bool(getattr(self, "sync_os_vol_var", None) and self.sync_os_vol_var.get())
                                rx_gain = max(1.0, g) if sync_os else g
                                if self._phone_receiver:
                                    self._phone_receiver.set_volume_gain(rx_gain)
                                if self._party_join_receiver:
                                    self._party_join_receiver.set_volume_gain(rx_gain)
                                vol_or_mute_updated = True
                        except (ValueError, TypeError):
                            pass

                    if "muted" in msg:
                        m = bool(msg["muted"])
                        self.muted_var.set(m)
                        self.mute_btn.config(bg=ERROR_BG if m else INPUT_BG, text="MUTED" if m else "MUTE")
                        if hasattr(self, "conn_mute_icon_btn"):
                            self.conn_mute_icon_btn.config(text="🔇" if m else "🔊")
                        if self._udp_sender:
                            self._udp_sender.set_muted(m)
                        if self._phone_receiver:
                            self._phone_receiver.set_muted(m)
                        if self._party_join_receiver:
                            self._party_join_receiver.set_muted(m)
                        vol_or_mute_updated = True

                    if vol_or_mute_updated:
                        sync_os = bool(getattr(self, "sync_os_vol_var", None) and self.sync_os_vol_var.get())
                        vs_active = bool(self._streaming and getattr(self, "use_virtual_speaker_var", None) and self.use_virtual_speaker_var.get())
                        if sync_os and not vs_active:
                            try:
                                os_target = min(1.0, max(0.0, float(self.volume_gain_var.get())))
                                os_mute = bool(self.muted_var.get())
                                if callable(getattr(self, "_set_os_volume_async", None)):
                                    self._set_os_volume_async(os_target, os_mute)
                                self._last_os_vol = os_target
                                self._last_os_mute = os_mute
                            except Exception:
                                pass

            if "direction" in msg and not self._party_joined_active:
                d = str(msg["direction"])
                if d in ("PC_TO_PHONE", "PHONE_TO_PC", "FULL_DUPLEX"):
                    self.direction_var.set(d)

            if "audio_output_engine" in msg:
                self._phone_audio_engine = str(msg["audio_output_engine"])
            if "enable_audio_effects" in msg:
                self._phone_audio_fx = bool(msg["enable_audio_effects"])
            if "exclusive_audio_mode" in msg:
                self._phone_exclusive_mode = str(msg["exclusive_audio_mode"])
            if "stop_on_headset_disconnect" in msg:
                self._phone_headset_disc = bool(msg["stop_on_headset_disconnect"])

            self._update_codec_ui_state()
            self._update_expected_delay_label()
            self._update_party_join_host_cfg_label()

            hist = getattr(self, "_delay_history", None)
            if isinstance(hist, (list, collections.deque)) and len(hist) > 0 and callable(getattr(self, "_draw_delay_graph", None)):
                try:
                    self._draw_delay_graph(
                        float(hist[-1]),
                        float(self.custom_buffer_var.get() or 30.0),
                        self._compute_expected_delay_ms()[0],
                        int(self._phone_stats.get("lost_packets", 0) or 0),
                        append_history=False,
                    )
                except Exception:
                    pass
            if callable(getattr(self, "_flash_sync_badge", None)):
                self._flash_sync_badge(dev_name or sender_ip)

            if self._streaming:
                c = self.codec_var.get()
                f_ms = int(self.frame_ms_var.get())
                if c == CODEC_PCM16 and f_ms != 5:
                    f_ms = 5
                    self.frame_ms_var.set("5")
                br = int(self.bitrate_var.get()) * 1000
                gain = self.volume_gain_var.get()
                muted = self.muted_var.get()

                if self._audio_capture:
                    self._audio_capture.set_frame_ms(f_ms)

                if self._udp_sender:
                    self._udp_sender.set_codec_and_bitrate(c, br, f_ms)
                    self._udp_sender.set_routing_and_gain(True, 1.0, muted)

            self._schedule_save_config(250)
            logger.info("Applied incoming CONFIG_SYNC rev %d (session=%s, sync_id=%s)", incoming_rev, incoming_session_id, incoming_sync_id)
            if hasattr(self, "root") and hasattr(self.root, "update_idletasks"):
                try:
                    self.root.update_idletasks()
                except Exception:
                    pass
        finally:
            self._suppress_sync = False

    # ------------------------------------------------------------------
    # Streaming Start / Stop
    # ------------------------------------------------------------------

    def _toggle_streaming(self) -> None:
        """Start/Stop Normal Stream (PC -> 1 Phone, 1-to-1 point-to-point)."""
        if self._normal_streaming:
            self._stop_stream(from_party=False)
        else:
            self._start_streaming(as_party=False)

    def _toggle_party_broadcast(self) -> None:
        """Start/Stop Party Broadcast (1 Host -> Multiple Joiners)."""
        if self._party_streaming:
            self._stop_stream(from_party=True)
        else:
            self._start_streaming(as_party=True)

    def _start_streaming(self, as_party: bool = False) -> None:
        if self._party_join_receiver and self._party_join_receiver.is_running:
            self._stop_party_join()

        if as_party and self._normal_streaming:
            self._stop_stream(from_party=False)
        elif not as_party and self._party_streaming:
            self._stop_stream(from_party=True)

        if self.use_virtual_speaker_var.get():
            if not has_airspeaker_virtual_speaker():
                if not getattr(self, "_virt_provisioning_inflight", False):
                    self._virt_provisioning_inflight = True
                    self._pending_serve_start_as_party = bool(as_party)
                    if as_party and hasattr(self, "party_start_btn"):
                        self.party_start_btn.config(text="Setting up Virtual Speaker...", bg=PRIMARY_BG, fg=PRIMARY_FG)
                    elif hasattr(self, "start_btn"):
                        self.start_btn.config(text="Setting up Virtual Speaker...", bg=PRIMARY_BG, fg=PRIMARY_FG)
                    self._status_set("Setting up AirSpeaker Virtual Speaker...", PRIMARY)
                    self._run_virtual_provision_bg(silent=True)
                else:
                    self._pending_serve_start_as_party = bool(as_party)
                return

            activated = VirtualOutputRouter.activate_virtual_output(self.cfg)
            if activated:
                time.sleep(0.25)
                try:
                    set_system_volume_and_mute(1.0, False)
                    self._last_os_vol = 1.0
                    self._last_os_mute = False
                except Exception:
                    pass
                self._select_virtual_or_default_capture()
            else:
                self._refresh_audio_devices()
        else:
            self._refresh_audio_devices()
        self._refresh_pc_outputs()

        self.direction_var.set("FULL_DUPLEX" if self._play_active else "PC_TO_PHONE")
        target_ip, target_port = self._sanitize_ip_and_port()
        if self._control_listener and target_ip:
            self._control_listener.set_target_ip(target_ip)
        if as_party:
            target_ip = ""
        elif not target_ip:
            # Wait in standby until a player explicitly selects this PC or user enters an IP
            target_ip = ""

        codec = self.codec_var.get()
        bitrate = int(self.bitrate_var.get()) * 1000
        frame_ms = int(self.frame_ms_var.get())

        self._save_config()

        # If already streaming (the other mode was active), reconfigure UDPSender mode
        if self._udp_sender is not None and self._audio_capture is not None:
            if as_party:
                self._udp_sender.set_party_mode(True)
                for dev_ip, dev_info in self._party_devices.items():
                    self._udp_sender.add_party_target(dev_ip, dev_info.get("port", AUDIO_PORT))
            else:
                self._udp_sender.update_target(target_ip, target_port)
                if not self._party_streaming:
                    self._udp_sender.set_party_mode(False)
        else:
            # Unconditionally start PC -> Phone Stream whenever _start_streaming is called
            if codec == CODEC_OPUS:
                self._opus_encoder = OpusEncoder(bitrate=bitrate, frame_ms=frame_ms)
                if not self._opus_encoder.available:
                    codec = CODEC_PCM16
                    self._opus_encoder = None
            else:
                self._opus_encoder = None

            if codec == CODEC_PCM16 and frame_ms != 5:
                frame_ms = 5
                self.frame_ms_var.set("5")

            self._audio_queue = AudioQueue()

            self._udp_sender = UDPSender(
                audio_queue=self._audio_queue,
                opus_encoder=self._opus_encoder,
                on_stats=self._on_pps_update,
            )
            self._udp_sender.set_party_mode(as_party or self.party_mode_var.get())
            self._udp_sender.configure(target_ip, target_port, codec, frame_ms, is_party_host=as_party)
            if as_party or self.party_mode_var.get():
                for dev_ip, dev_info in self._party_devices.items():
                    self._udp_sender.add_party_target(dev_ip, dev_info.get("port", AUDIO_PORT))
            self._udp_sender.set_routing_and_gain(True, 1.0, self.muted_var.get())
            self._udp_sender.start()
            self._on_eq_changed()

            # Audio capture device
            dev_idx = None
            sel = self.audio_dev_combo.current()
            if sel >= 1 and (sel - 1) < len(self._audio_devices):
                dev_idx = self._audio_devices[sel - 1]["index"]

            self._queue_adapter = _QueueAdapter(self._audio_queue, mirror_callback=None)
            self._audio_capture = AudioCapture(
                device_index=dev_idx,
                output_queue=self._queue_adapter,
                on_error=self._on_audio_error,
                frame_ms=frame_ms,
            )
            ok = self._audio_capture.start()
            if not ok:
                self._stop_streaming()
                self._status_set("CAPTURE ERROR", ERROR_COLOR)
                return

        self._streaming = True
        if as_party:
            self._party_streaming = True
            self.party_mode_var.set(True)
            if self._control_listener:
                self._control_listener.set_party_mode(True)
            if hasattr(self, "party_start_btn"):
                self.party_start_btn.config(
                    text="Stop Party Broadcast", bg=ERROR_BG, fg=ERROR_COLOR,
                    activebackground="#5A2229", activeforeground="#FFFFFF"
                )
        else:
            self._normal_streaming = True
            self.start_btn.config(
                text="Stop Serving Audio", bg=ERROR_BG, fg=ERROR_COLOR,
                activebackground="#5A2229", activeforeground="#FFFFFF"
            )

        self._on_eq_changed()
        self._update_combined_status()
        self._refresh_party_ui()
        if self._control_listener:
            self._control_listener.set_serving(bool(self._normal_streaming))
            self._control_listener.set_party_mode(bool(self._party_streaming))
            self._control_listener.broadcast_announce()
        logger.info("Streaming started (as_party=%s, target=%s:%d)", as_party, target_ip, target_port)
        cfg = self._get_current_config()
        cfg["force_sync"] = True
        cfg.pop("target_server_ip", None)
        serve_tgts = self._get_all_target_ips()
        if serve_tgts:
            self._send_config_reliable(serve_tgts, cfg)

    def _stop_stream(self, from_party: bool = False) -> None:
        if from_party:
            self._party_streaming = False
            self.party_mode_var.set(False)
            if self._control_listener:
                self._control_listener.set_party_mode(False)
            if hasattr(self, "party_start_btn"):
                self.party_start_btn.config(
                    text="Start Party Broadcast",
                    bg=ACCENT_BG, fg=ACCENT,
                    activebackground="#194E38", activeforeground=ACCENT_FG
                )
            if self._normal_streaming and self._udp_sender:
                self._udp_sender.clear_party_targets()
                self._udp_sender.set_party_mode(False)
        else:
            self._normal_streaming = False
            self.start_btn.config(
                text=f"Start Serving Audio ({_HOST_LABEL} → Receiver)", bg=ACCENT_BG, fg=ACCENT,
                activebackground="#194E38", activeforeground=ACCENT_FG
            )
            if self._party_streaming and self._udp_sender:
                self._udp_sender.clear_primary_target()
                self._udp_sender.set_party_mode(True)

        if not self._normal_streaming and not self._party_streaming:
            if self._audio_capture:
                self._audio_capture.stop()
                self._audio_capture = None
            self._queue_adapter = None
            if self._udp_sender:
                self._udp_sender.stop()
                self._udp_sender = None
            if self._opus_encoder:
                try:
                    self._opus_encoder.destroy()
                except Exception:
                    pass
                self._opus_encoder = None

            self._streaming = False
            if self.cfg.get("virtual_output_active"):
                VirtualOutputRouter.restore_physical_output(self.cfg)
            self._peak_level = 0.0
            self.pps_var.set("TX Packets: 0/s")
            self._level_canvas.coords(self._level_bar, 0, 0, 0, 12)
            if self._control_listener:
                self._control_listener.set_serving(False)
                self._control_listener.broadcast_announce()

        self._on_eq_changed()
        self._update_combined_status()
        self._refresh_party_ui()
        if self._control_listener:
            self._control_listener.set_serving(bool(self._normal_streaming))
            self._control_listener.set_party_mode(bool(self._party_streaming))
            self._control_listener.broadcast_announce()
        logger.info("Streaming stopped (from_party=%s, normal=%s, party=%s)", from_party, self._normal_streaming, self._party_streaming)

    def _stop_streaming(self) -> None:
        self._stop_stream(from_party=False)
        self._stop_stream(from_party=True)
        self._stop_party_join()
        if self.cfg.get("virtual_output_active"):
            VirtualOutputRouter.restore_physical_output(self.cfg)

    def _get_pc_listen_port(self) -> int:
        try:
            val = int(str(self.pc_listen_port_var.get()).strip())
            if 1024 <= val <= 65535:
                return val
        except Exception:
            pass
        return AUDIO_PORT

    def _on_pc_listen_port_applied(self) -> None:
        port = self._get_pc_listen_port()
        self.pc_listen_port_var.set(str(port))
        self.cfg["listen_port"] = port
        self._schedule_save_config(100)
        if self._control_listener:
            self._control_listener.set_play_state(
                self._play_active,
                target_server_ip=self._play_selected_server_ip,
                listen_port=port,
            )
        if self._play_active:
            self._stop_audio_receiver()
            self._start_audio_receiver()
        elif hasattr(self, "play_rx_btn"):
            self.play_rx_btn.config(text=f"Start Audio Receiver (Port {port})")

    def _copy_pc_ip_port(self) -> None:
        ip = self.pc_self_ip_var.get().strip()
        port = self._get_pc_listen_port()
        text = f"{ip}:{port}"
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self._status_set(f"Copied {text} to clipboard", SUCCESS)
        except Exception:
            pass

    def _is_stream_delivering(self, max_age: float = 2.5) -> bool:
        """True ONLY when the remote phone confirms live audio receipt (rx_pps > 0)."""
        return self._normal_streaming and (time.monotonic() - self._last_phone_rx_pps_time) <= max_age

    def _auto_refresh_adapters_if_changed(self, force: bool = False, prefer_subnet_of: Optional[str] = None) -> None:
        now = time.monotonic()
        min_gap = 0.0 if force else 3.0
        if (now - self._last_adapter_poll_time) < min_gap:
            return
        self._last_adapter_poll_time = now
        try:
            adapters = list_real_adapters()
            sig = "|".join(f"{a.get('name')}:{a.get('ip')}:{a.get('is_up')}" for a in adapters)
            if sig != self._last_adapter_sig or prefer_subnet_of:
                self._last_adapter_sig = sig
                self._refresh_adapters()
                if prefer_subnet_of:
                    pref = ".".join(prefer_subnet_of.split(".")[:3]) + "."
                    for idx, a in enumerate(self._adapter_data):
                        if a.get("is_up") and a.get("ip", "").startswith(pref):
                            if self.adapter_combo.current() != idx:
                                self.adapter_combo.current(idx)
                                self._on_adapter_selected()
                            break
        except Exception:
            pass

    def _get_local_adapter_ips(self) -> Set[str]:
        ips = {"127.0.0.1"}
        try:
            for ad in self._adapter_data:
                ip = (ad.get("ip") or "").strip()
                if ip and ip not in ("0.0.0.0", "255.255.255.255"):
                    ips.add(ip)
        except Exception:
            pass
        try:
            cl_get = getattr(getattr(self, "_control_listener", None), "_get_local_ips", None)
            if callable(cl_get):
                for ip in (cl_get() or []):
                    clean = str(ip or "").strip()
                    if clean and clean not in ("0.0.0.0", "255.255.255.255"):
                        ips.add(clean)
        except Exception:
            pass
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                clean = str(info[4][0] or "").strip()
                if clean and clean not in ("0.0.0.0", "255.255.255.255"):
                    ips.add(clean)
        except Exception:
            pass
        return ips

    def _check_target_server_ownership(self, msg_or_ip: object) -> Tuple[bool, bool]:
        if isinstance(msg_or_ip, dict):
            tip = str(msg_or_ip.get("target_server_ip", "")).strip()
        else:
            tip = str(msg_or_ip or "").strip()
        if not tip or tip in ("0.0.0.0", "255.255.255.255"):
            return False, False
        if tip in self._get_local_adapter_ips():
            return True, False
        try:
            self._auto_refresh_adapters_if_changed(force=True)
        except Exception:
            pass
        if tip in self._get_local_adapter_ips():
            return True, False
        return False, True

    def _register_discovered_server(
        self,
        ip: str,
        hostname: str,
        port: int,
        serving: bool,
        platform: str,
        extra_ips: Optional[List[str]] = None,
    ) -> None:
        clean_ip = (ip or "").strip()
        if not clean_ip or clean_ip in ("127.0.0.1", "0.0.0.0", "255.255.255.255"):
            return
        local_ips = self._get_local_adapter_ips()
        if clean_ip in local_ips:
            return
        now = time.monotonic()
        entry = self._discovered_servers.get(clean_ip, {})
        resolved_name = (hostname or "").strip() or entry.get("name") or entry.get("hostname") or "AirSpeaker Server"
        merged_ips: List[str] = list(entry.get("all_ips", []))
        for cand in [clean_ip] + list(extra_ips or []):
            c_ip = str(cand or "").strip()
            if c_ip and c_ip not in ("127.0.0.1", "0.0.0.0", "255.255.255.255") and c_ip not in local_ips and c_ip not in merged_ips:
                merged_ips.append(c_ip)
        entry["ip"] = clean_ip
        entry["all_ips"] = merged_ips
        entry["name"] = resolved_name
        entry["hostname"] = resolved_name
        entry["port"] = int(port or entry.get("port", AUDIO_PORT))
        entry["serving"] = bool(serving)
        entry["platform"] = platform or entry.get("platform", "pc")
        entry["last_seen"] = now
        self._discovered_servers[clean_ip] = entry
        self._refresh_play_servers_ui()

    def _get_play_allowed_ips(self, ip: str) -> str:
        clean = (ip or "").strip()
        if not clean:
            return ""
        servers = getattr(self, "_discovered_servers", None)
        info = servers.get(clean, {}) if isinstance(servers, dict) else {}
        all_ips = [clean]
        for extra in (info.get("all_ips") or []):
            e = str(extra or "").strip()
            if e and e not in all_ips:
                all_ips.append(e)
        return ",".join(all_ips)

    def _select_play_server(self, ip: str, name: str = "", manual: bool = True) -> None:
        clean_ip = (ip or "").strip()
        if not clean_ip or clean_ip in ("0.0.0.0", "127.0.0.1", "255.255.255.255"):
            return
        self._play_selected_server_ip = clean_ip
        if self._phone_receiver:
            self._phone_receiver.set_allowed_sender_ip(self._get_play_allowed_ips(clean_ip), require_match=True)
        if self._control_listener:
            self._control_listener.set_play_state(
                self._play_active,
                target_server_ip=clean_ip,
                listen_port=self._get_pc_listen_port(),
            )
        info = self._discovered_servers.get(clean_ip, {})
        disp_name = name or info.get("name") or info.get("hostname") or clean_ip
        self.play_server_status_var.set(f"✔ Connected: {disp_name} ({clean_ip})")
        self._refresh_play_servers_ui(force_redraw=True)
        self._send_config_request(clean_ip)

    def _clear_play_server_selection(self) -> None:
        prev_ip = self._play_selected_server_ip
        self._play_selected_server_ip = ""
        if self._play_active:
            self._stop_audio_receiver()
        if self._phone_receiver:
            self._phone_receiver.set_allowed_sender_ip("", require_match=True)
        if self._control_listener:
            self._control_listener.set_play_state(
                False,
                target_server_ip="",
                listen_port=self._get_pc_listen_port(),
            )
        if prev_ip:
            disc_msg = {
                "type": "BEACON",
                "app": "AirSpeaker",
                "version": 1,
                "device": socket.gethostname(),
                "platform": "pc",
                "serving": bool(self._streaming),
                "playing": False,
                "audio_port": int(self._get_pc_listen_port()),
                "disconnected_server_ip": prev_ip,
            }
            send_control_message(prev_ip, disc_msg, CONTROL_PORT)
            self.root.after(80, lambda ip=prev_ip, m=disc_msg: send_control_message(ip, m, CONTROL_PORT))
        self._refresh_play_servers_ui(force_redraw=True)
        if not self.ip_var.get().strip() and not self._party_devices:
            self._update_sync_badge("disconnected")

    def _on_connect_manual_play_server(self) -> None:
        raw = (self.play_manual_server_ip_var.get() or "").strip()
        for prefix in ("http://", "https://", "udp://"):
            if raw.lower().startswith(prefix):
                raw = raw[len(prefix):].strip()
        raw = raw.split("/")[0].split(":")[0].strip()
        if not raw or raw in self._get_local_adapter_ips():
            return
        self.play_manual_server_ip_var.set(raw)
        self._select_play_server(raw, f"Manual ({raw})", manual=True)
        if not self._play_active:
            self._start_audio_receiver()

    def _on_connect_selected_play_server(self) -> None:
        if hasattr(self, "play_servers_listbox"):
            sel = self.play_servers_listbox.curselection()
            if sel:
                item_text = self.play_servers_listbox.get(sel[0])
                for ip, info in self._discovered_servers.items():
                    if ip in item_text:
                        disp_name = info.get("name") or info.get("hostname") or ip
                        self._select_play_server(ip, disp_name, manual=True)
                        if not self._play_active:
                            self._start_audio_receiver()
                        return
        if hasattr(self, "play_manual_server_ip_var") and self.play_manual_server_ip_var.get().strip():
            self._on_connect_manual_play_server()
            return
        messagebox.showinfo(
            "Select a Server",
            "Click a server from 'Available Servers on Wi-Fi' (or enter a Manual Server IP) first."
        )

    def _refresh_play_servers_ui(self, skip_auto_connect: bool = False, force_redraw: bool = False) -> None:
        now = time.monotonic()
        stale = [ip for ip, info in self._discovered_servers.items() if (now - info.get("last_seen", 0.0)) > 6.0]
        for ip in stale:
            self._discovered_servers.pop(ip, None)

        servers = sorted(
            self._discovered_servers.items(),
            key=lambda kv: (kv[1].get("name") or kv[1].get("hostname") or kv[0]).lower()
        )

        # NO automatic connection — even when only 1 server is found on Wi-Fi.
        if self._play_selected_server_ip:
            info = self._discovered_servers.get(self._play_selected_server_ip, {})
            dname = info.get("name") or info.get("hostname") or self._play_selected_server_ip
            self.play_server_status_var.set(f"✔ Connected: {dname} ({self._play_selected_server_ip})")
        elif len(servers) == 1:
            self.play_server_status_var.set("1 server found on Wi-Fi — select & click Connect")
        elif len(servers) > 1:
            self.play_server_status_var.set(f"{len(servers)} servers on Wi-Fi — select one & click Connect")
        else:
            self.play_server_status_var.set("Scanning Wi-Fi for available servers...")

        if not hasattr(self, "play_servers_listbox"):
            return

        sig = f"{self._play_selected_server_ip}|" + ";".join(
            f"{ip}:{info.get('name', info.get('hostname', ''))}:{info.get('serving', False)}:{info.get('platform', 'pc')}"
            for ip, info in servers
        )
        if not force_redraw and sig == self._last_play_servers_sig:
            return
        self._last_play_servers_sig = sig

        prev_sel_ip = None
        prev_sel = self.play_servers_listbox.curselection()
        if prev_sel and prev_sel[0] < self.play_servers_listbox.size():
            prev_txt = self.play_servers_listbox.get(prev_sel[0])
            for ip in self._discovered_servers.keys():
                if ip in prev_txt:
                    prev_sel_ip = ip
                    break

        self.play_servers_listbox.delete(0, tk.END)
        if not servers:
            self.play_servers_listbox.insert(tk.END, "  (No other servers detected on Wi-Fi yet...)")
            return

        reselect_idx = -1
        for idx, (ip, info) in enumerate(servers):
            icon = "💻" if info.get("platform") == "pc" else "📱"
            dname = info.get("name") or info.get("hostname") or "Server"
            state_tag = "STREAMING" if info.get("serving") else "READY"
            locked_tag = "  • Connected" if ip == self._play_selected_server_ip else ""
            self.play_servers_listbox.insert(
                tk.END,
                f" {icon} {dname:<18} • {ip} [{state_tag}]{locked_tag}"
            )
            if ip == prev_sel_ip:
                reselect_idx = idx
        if reselect_idx >= 0:
            self.play_servers_listbox.selection_set(reselect_idx)

    def _toggle_audio_receiver(self) -> None:
        """Start/Stop incoming audio receiver on configured listen port."""
        if self._play_active:
            self._stop_audio_receiver()
        else:
            self._start_audio_receiver()

    def _start_audio_receiver(self) -> None:
        if self._play_active:
            return
        if not self._play_selected_server_ip:
            messagebox.showwarning(
                "No Server Selected",
                "Select a server from 'Available Servers on Wi-Fi' (or enter a Manual Server IP) before starting the Audio Receiver."
            )
            return
        if self._party_join_receiver and self._party_join_receiver.is_running:
            self._stop_party_join()
        pc_out_idx = self._selected_pc_output_index()

        port = self._get_pc_listen_port()
        self._phone_receiver = AudioReceiver(
            port=port,
            output_device_index=pc_out_idx,
            target_buffer_ms=self.custom_buffer_var.get(),
            auto_mode=(self.buffer_mode_var.get() == "AUTO"),
            on_stats=self._on_rx_pps_update,
        )
        if self._play_selected_server_ip:
            self._phone_receiver.set_allowed_sender_ip(
                self._get_play_allowed_ips(self._play_selected_server_ip),
                require_match=True,
            )
        self._phone_receiver.set_volume_gain(self.volume_gain_var.get())
        self._phone_receiver.set_muted(self.muted_var.get())
        if not self._phone_receiver.start():
            self._phone_receiver = None
            self._play_active = False
            self._status_set(f"AUDIO RECEIVER ERROR (PORT {port} / OUTPUT DEVICE)", ERROR_COLOR)
            messagebox.showerror(
                "Audio Receiver Error",
                f"Failed to start Audio Receiver on UDP port {port}.\n"
                f"Check that port {port} is free and a valid output device is selected.",
            )
            return
        if self._control_listener:
            self._control_listener.set_play_state(
                True,
                target_server_ip=self._play_selected_server_ip,
                listen_port=port,
            )
        self._on_eq_changed()
        self._play_active = True
        if hasattr(self, "play_rx_btn"):
            self.play_rx_btn.config(
                text=f"Stop Audio Receiver (Port {port})",
                bg=ERROR_BG, fg=ERROR_COLOR,
                activebackground="#5A2229", activeforeground="#FFFFFF"
            )
        if hasattr(self, "play_rx_pps_var"):
            self.play_rx_pps_var.set("Listening...")
        self._update_combined_status()

    def _stop_audio_receiver(self) -> None:
        if self._phone_receiver:
            self._phone_receiver.stop()
            self._phone_receiver = None
        self._play_active = False
        port = self._get_pc_listen_port()
        if self._control_listener:
            self._control_listener.set_play_state(
                False,
                target_server_ip=self._play_selected_server_ip,
                listen_port=port,
            )
        if hasattr(self, "play_rx_btn"):
            self.play_rx_btn.config(
                text=f"Start Audio Receiver (Port {port})",
                bg=ACCENT_BG, fg=ACCENT,
                activebackground="#194E38", activeforeground=ACCENT_FG
            )
        if hasattr(self, "play_buf_level_var"):
            self.play_buf_level_var.set("-- ms")
        if hasattr(self, "play_rx_pps_var"):
            self.play_rx_pps_var.set("0 pps")
        if hasattr(self, "play_underruns_var"):
            self.play_underruns_var.set("0")
        if hasattr(self, "play_lost_var"):
            self.play_lost_var.set("0 (0.0%)")
        if hasattr(self, "play_late_var"):
            self.play_late_var.set("0")
        self._update_combined_status()

    def _update_combined_status(self) -> None:
        cur_serve_ip = self.ip_var.get().strip()
        if self._streaming and cur_serve_ip:
            spk = f"Serve Live → {cur_serve_ip}"
        elif self._streaming:
            spk = "Serve Ready"
        else:
            spk = "Serve Idle"
        rx_on = bool(self._play_active and self._phone_receiver and self._phone_receiver.is_running)
        if rx_on and self._rx_pps > 0:
            rx = f"Play Live ({self._rx_pps} pps)"
        elif rx_on:
            rx = f"Play Listening (:{self._get_pc_listen_port()})"
        else:
            rx = "Play Stopped"
        self._status_set(f"{spk}  •  {rx}", ACCENT if (self._streaming or (rx_on and self._rx_pps > 0)) else FG_MUTED)

    # ------------------------------------------------------------------
    # Background Event Callbacks & UI Queue
    # ------------------------------------------------------------------

    def _on_pps_update(self, pps: int) -> None:
        self._pps = pps
        self._ui_queue.put(("pps", pps))

    def _on_rx_pps_update(self, pps: int) -> None:
        self._rx_pps = pps
        self._ui_queue.put(("rx_pps", pps))

    def _on_audio_error(self, msg: str) -> None:
        self._ui_queue.put(("error", msg))

    def _on_beacon(self, msg: dict) -> None:
        self._ui_queue.put(("beacon", msg))

    def _on_pc_announce(self, msg: dict) -> None:
        self._ui_queue.put(("pc_announce", msg))

    def _on_phone_stats(self, stats: dict) -> None:
        self._phone_stats = stats
        self._ui_queue.put(("stats", stats))

    def _active_delay_canvas(self) -> Optional[tk.Canvas]:
        try:
            if hasattr(self, "notebook"):
                cur = str(self.notebook.select())
                if cur == str(getattr(self, "tab_play", "")):
                    return getattr(self, "_delay_canvas", None)
                if cur == str(getattr(self, "tab_serve", "")):
                    return getattr(self, "_serve_delay_canvas", None)
                if cur == str(getattr(self, "tab_party", "")):
                    state = getattr(self, "_party_view_state", "CHOOSER")
                    if state == "HOST":
                        return getattr(self, "_party_host_delay_canvas", None)
                    if state == "JOIN":
                        return getattr(self, "_party_join_delay_canvas", None)
                return None
        except Exception:
            pass
        return getattr(self, "_serve_delay_canvas", None)

    def _draw_delay_graph(self, current_buf: float, target_buf: float, est_total: int, losses: int, append_history: bool = True) -> None:
        if append_history:
            self._delay_history.append(current_buf)

        self.delay_header_var.set(
            f"Delay: {current_buf:.1f} ms (Est. Total: ~{est_total} ms)  •  Target: {target_buf:.0f} ms  •  Loss: {losses}"
        )

        # Skip heavy canvas redraws when tab/subview is hidden
        c = self._active_delay_canvas()
        if c is None:
            return

        max_ms = max(160.0, target_buf + 40.0)
        n_pts = len(self._delay_history)
        line_color = WARN if (current_buf > target_buf + 20.0) else ACCENT

        w = c.winfo_width()
        if w <= 10:
            w = 360
        h = c.winfo_height()
        if h <= 10:
            h = 56

        c.delete("all")
        c.create_rectangle(0, 0, w, h, fill=PANEL_BG, outline="")

        for ms in [50.0, 100.0, 150.0]:
            y = max(1.0, min(float(h - 1), h - (ms / max_ms) * h))
            c.create_line(0, y, w, y, fill=BORDER_COL, width=1)

        target_y = max(2.0, min(float(h - 2), h - (min(target_buf, max_ms) / max_ms) * h))
        c.create_line(0, target_y, w, target_y, fill=FG_MUTED, width=1, dash=(4, 4))

        points = []
        step_x = float(w) / max(1, n_pts - 1)
        for idx, val in enumerate(self._delay_history):
            x = idx * step_x
            y = max(2.0, min(float(h - 2), h - (min(val, max_ms) / max_ms) * h))
            points.extend([x, y])

        if len(points) >= 4:
            c.create_line(*points, fill=line_color, width=2)

    def _apply_os_volume_state(self, os_state: Optional[Tuple[float, bool]]) -> None:
        if os_state is None:
            return
        os_vol, os_mute = os_state
        ignore_os_mute = bool(self._streaming and not self.use_virtual_speaker_var.get())
        eff_mute = self.muted_var.get() if (ignore_os_mute and os_mute) else os_mute
        update_vol = not (ignore_os_mute and os_vol <= 0.01)

        if self._last_os_vol is None:
            self._last_os_vol = os_vol
            self._last_os_mute = os_mute
        elif abs(os_vol - self._last_os_vol) >= 0.015 or os_mute != self._last_os_mute:
            self._last_os_vol = os_vol
            self._last_os_mute = os_mute
            if not update_vol and eff_mute == self.muted_var.get():
                return
            self._suppress_sync = True
            try:
                if update_vol:
                    snapped_vol = max(0.0, min(2.0, round(os_vol / 0.02) * 0.02))
                    self._last_gain_slider_val = round(snapped_vol, 2)
                    self.volume_gain_var.set(snapped_vol)
                    pct_str = f"{int(round(snapped_vol * 100))}%"
                    self.gain_val_label.config(text=pct_str)
                    if hasattr(self, "conn_vol_pct_label"):
                        self.conn_vol_pct_label.config(text=pct_str)
                if not (ignore_os_mute and os_mute):
                    self.muted_var.set(eff_mute)
                    self.mute_btn.config(bg=ERROR_BG if eff_mute else INPUT_BG, text="MUTED" if eff_mute else "MUTE")
                    if hasattr(self, "conn_mute_icon_btn"):
                        self.conn_mute_icon_btn.config(text="🔇" if eff_mute else "🔊")
                if self._phone_receiver:
                    self._phone_receiver.set_volume_gain(1.0)
                if self._party_join_receiver:
                    self._party_join_receiver.set_volume_gain(1.0)
                if hasattr(self, "root") and hasattr(self.root, "update_idletasks"):
                    try:
                        self.root.update_idletasks()
                    except Exception:
                        pass
            finally:
                self._suppress_sync = False
            self._on_local_setting_changed()

    def _schedule_ui_update(self) -> None:
        try:
            self._process_ui_queue()
            self._auto_refresh_adapters_if_changed()

            cap_level = getattr(self._audio_capture, "peak_level", 0.0) if (self._streaming and self._audio_capture) else 0.0
            recv_level = getattr(self._phone_receiver, "peak_level", 0.0) if self._phone_receiver else 0.0
            party_recv_level = getattr(self._party_join_receiver, "peak_level", 0.0) if getattr(self, "_party_join_receiver", None) else 0.0
            target_level = max(cap_level, recv_level, party_recv_level)
            if self._audio_capture:
                self._audio_capture.peak_level = 0.0
            if self._phone_receiver:
                self._phone_receiver.peak_level = 0.0
            if getattr(self, "_party_join_receiver", None):
                self._party_join_receiver.peak_level = 0.0

            if target_level > self._peak_level:
                self._peak_level = target_level
            else:
                self._peak_level = max(0.0, self._peak_level * 0.80 - 0.01)
            canvas_w = max(100, self._level_canvas.winfo_width())
            bar_w = int(min(1.0, self._peak_level) * canvas_w)
            self._level_canvas.coords(self._level_bar, 0, 0, bar_w, 12)

            # Live Delay Graph update at 100 ms interval
            now = time.monotonic()
            if (now - self._last_graph_tick) >= 0.1:
                self._last_graph_tick = now
                buf_val = 0.0
                tgt_val = float(self.custom_buffer_var.get() or 30.0)
                losses = 0
                if self._phone_stats:
                    b = self._phone_stats.get("buffer_ms")
                    if isinstance(b, (int, float)):
                        buf_val = float(b)
                    t = self._phone_stats.get("target_ms")
                    if isinstance(t, (int, float)):
                        tgt_val = float(t)
                    losses = self._phone_stats.get("lost_packets", 0)
                if buf_val == 0.0 and getattr(self, "_party_joined_active", False) and getattr(self, "_party_join_receiver", None) and getattr(self, "_party_join_rx_pps", 0) > 0:
                    try:
                        f_ms = float(getattr(self._party_join_receiver, "_frame_duration_ms", 5.0))
                        buf_val = float(len(self._party_join_receiver._pcm_queue) * f_ms)
                    except Exception:
                        pass
                if self._play_active and self._phone_receiver and self._phone_receiver.is_running:
                    try:
                        rx_stats = self._phone_receiver.get_stats()
                        buf_val = float(rx_stats["buffer_ms"])
                        tgt_val = float(rx_stats["target_ms"])
                        losses = int(rx_stats["lost_packets"])
                        if hasattr(self, "play_buf_level_var"):
                            self.play_buf_level_var.set(f"{buf_val:.1f} ms")
                        if hasattr(self, "play_target_var"):
                            self.play_target_var.set(f"{tgt_val:.1f} ms")
                        if hasattr(self, "play_codec_var"):
                            self.play_codec_var.set(f"{rx_stats['codec']} (48kHz Stereo)")
                        if hasattr(self, "play_rx_pps_var"):
                            self.play_rx_pps_var.set(f"{int(rx_stats['rx_pps'])} pps")
                        if hasattr(self, "play_underruns_var"):
                            self.play_underruns_var.set(str(int(rx_stats["underruns"])))
                        if hasattr(self, "play_lost_var"):
                            self.play_lost_var.set(f"{losses} ({rx_stats['packet_loss_pct']:.1f}%)")
                        if hasattr(self, "play_late_var"):
                            self.play_late_var.set(str(int(rx_stats["late_packets"])))
                    except Exception:
                        pass
                elif buf_val == 0.0 and self._streaming and self._pps > 0:
                    try:
                        q_ms = float((self._audio_queue.qsize() if self._audio_queue else 0) * int(self.frame_ms_var.get() or 5))
                        buf_val = tgt_val + q_ms
                    except Exception:
                        pass
                est_total, _ = self._compute_expected_delay_ms()
                self._draw_delay_graph(buf_val, tgt_val, est_total, losses)

            # Poll Windows Sound Bar / macOS / Linux system volume (every ~250ms on Win, ~500ms on Mac/Linux)
            vs_active_poll = bool(
                self._streaming
                and getattr(self, "use_virtual_speaker_var", None)
                and self.use_virtual_speaker_var.get()
            )
            if getattr(self, "sync_os_vol_var", None) and self.sync_os_vol_var.get() and not vs_active_poll:
                if not hasattr(self, "_last_vol_poll"):
                    self._last_vol_poll = 0.0
                if not hasattr(self, "_vol_poll_inflight"):
                    self._vol_poll_inflight = False
                poll_interval = 0.5 if not sys.platform.startswith("win") else 0.25
                if (now - self._last_vol_poll) >= poll_interval:
                    self._last_vol_poll = now
                    if not sys.platform.startswith("win"):
                        if not self._vol_poll_inflight:
                            self._vol_poll_inflight = True
                            def _bg_vol_poll():
                                try:
                                    res = get_system_volume_and_mute()
                                    self._ui_queue.put(("os_vol", res))
                                finally:
                                    self._vol_poll_inflight = False
                            threading.Thread(target=_bg_vol_poll, name="VolPollThread", daemon=True).start()
                    else:
                        os_state = get_system_volume_and_mute()
                        self._apply_os_volume_state(os_state)

            # Check phone connection timeout (heartbeat > 5.0s / 6.0s)
            if hasattr(self, "_last_phone_seen_time") and self._last_phone_seen_time > 0:
                age = now - self._last_phone_seen_time
                if age > 6.0 and self._manual_ip_override is None:
                    self._clear_connected_peer(peer_ip=self.ip_var.get().strip())
                elif age > 5.0:
                    self.conn_device_ip_var.set(f"{self.ip_var.get().strip() or 'Phone'}  •  WAITING / OFFLINE")

            if not hasattr(self, "_last_party_refresh"):
                self._last_party_refresh = 0.0
            if (now - self._last_party_refresh) >= 1.0:
                self._last_party_refresh = now
                self._refresh_party_ui()
                self._refresh_discovered_hosts_ui()
                self._refresh_play_servers_ui()
                if getattr(self, "_party_view_state", "CHOOSER") == "HOST":
                    self._refresh_party_qr()
                elif getattr(self, "party_extend_var", None) and self.party_extend_var.get():
                    self._refresh_party_extend_qr()

                # Keep-alive re-announcement to host if PC is an active party joiner
                if getattr(self, "_party_joined_active", False) and self._party_join_receiver and self._party_join_receiver.is_running:
                    host_ip = self.party_join_host_ip_var.get().strip()
                    if host_ip:
                        try:
                            port = int(self.party_join_port_var.get().strip())
                        except ValueError:
                            port = AUDIO_PORT
                        try:
                            send_control_message(
                                host_ip,
                                {
                                    "type": "BEACON",
                                    "app": "AirSpeaker",
                                    "version": 1,
                                    "party_join": True,
                                    "party_host_ip": host_ip,
                                    "is_party_host": False,
                                    "is_extended_host": bool(self.party_extend_var.get()),
                                    "device": socket.gethostname(),
                                    "audio_port": port,
                                },
                                CONTROL_PORT,
                            )
                        except Exception:
                            pass
        except Exception as exc:
            logger.debug("UI update error: %s", exc)
        finally:
            self.root.after(50, self._schedule_ui_update)

    def _process_ui_queue(self) -> None:
        try:
            while True:
                item = self._ui_queue.get_nowait()
                try:
                    kind, data = item[0], item[1]

                    if kind == "party_kick":
                        self._handle_party_kicked(str(data))
                    elif kind == "pps":
                        self.pps_var.set(f"TX Packets: {data}/s")
                    elif kind == "rx_pps":
                        self._rx_pps = data
                        if hasattr(self, "play_rx_pps_var"):
                            self.play_rx_pps_var.set(f"{data} pps")
                        self._update_combined_status()
                    elif kind == "party_join_pps":
                        if self._party_join_receiver and self._party_join_receiver.is_running:
                            host_ip = self.party_join_host_ip_var.get().strip()
                            port = self.party_join_port_var.get().strip()
                            ext_suffix = ""
                            if self.party_extend_var.get():
                                with self._party_lock:
                                    n_ext = len(self._party_devices)
                                ext_suffix = f" • 📡 Extending to {n_ext} peer(s)"
                            self.party_join_status_var.set(
                                f"🎧 Playing Host {host_ip}:{port} • {data} pkts/s{ext_suffix}"
                            )
                    elif kind == "driver_done":
                        if len(data) == 3:
                            ok, msg, silent = data
                        else:
                            ok, msg = data
                            silent = False
                        self._virt_provisioning_inflight = False
                        pending_serve = getattr(self, "_pending_serve_start_as_party", None)
                        if isinstance(pending_serve, bool):
                            self._pending_serve_start_as_party = None
                        self._check_virtual_device_status()
                        self._refresh_audio_devices()
                        self._refresh_pc_outputs()
                        if ok:
                            if not silent:
                                messagebox.showinfo("Virtual Audio Setup", msg)
                            self._status_set("VIRTUAL AUDIO READY", ACCENT)
                            if isinstance(pending_serve, bool):
                                self.root.after(50, lambda p=pending_serve: self._start_streaming(as_party=p))
                        else:
                            if not silent:
                                messagebox.showerror("Virtual Audio Error", msg)
                            if isinstance(pending_serve, bool):
                                if pending_serve and hasattr(self, "party_start_btn"):
                                    self.party_start_btn.config(
                                        text="Start Party Broadcast", bg=ACCENT_BG, fg=ACCENT
                                    )
                                elif hasattr(self, "start_btn"):
                                    self.start_btn.config(
                                        text=f"Start Serving Audio ({_HOST_LABEL} → Receiver)",
                                        bg=ACCENT_BG, fg=ACCENT
                                    )
                            self._status_set("VIRTUAL AUDIO FAILED", ERROR_COLOR)
                    elif kind == "os_vol":
                        self._apply_os_volume_state(data)
                    elif kind == "error":
                        self._status_set(f"ERROR: {data}", ERROR_COLOR)
                        if self._streaming:
                            self._stop_streaming()
                    elif kind == "config_request":
                        sender_ip = str(data.get("_sender_ip") or "").strip()
                        targeted_us, targeted_other = self._check_target_server_ownership(data)
                        if targeted_other or not sender_ip:
                            continue
                        if self._party_streaming and not self._normal_streaming:
                            with self._party_lock:
                                is_party_peer = sender_ip in self._party_devices
                            if not is_party_peer:
                                continue
                        self._config_rev += 1
                        if hasattr(self, "sync_rev_label"):
                            self.sync_rev_label.config(text=f"Sync Rev: {self._config_rev}")
                        cfg = self._get_current_config()
                        cfg["force_sync"] = True
                        cfg.pop("target_server_ip", None)
                        self._send_config_reliable([sender_ip], cfg)
                    elif kind == "config_sync":
                        sender_ip = data.get("_sender_ip")
                        targeted_us, targeted_other = self._check_target_server_ownership(data)
                        if targeted_other:
                            continue
                        if targeted_us or (self._manual_ip_override is not None and sender_ip == self._manual_ip_override):
                            self._last_phone_seen_time = time.monotonic()
                        if self._play_active and self._play_selected_server_ip:
                            allowed_play_ips = {
                                ip.strip() for ip in self._get_play_allowed_ips(self._play_selected_server_ip).split(",") if ip.strip()
                            }
                            if sender_ip and sender_ip not in allowed_play_ips:
                                continue
                        if sender_ip:
                            self._peer_last_seen[sender_ip] = time.monotonic()
                        if sender_ip:
                            cur_ip_cs = self.ip_var.get().strip()
                            if (
                                not (self._party_streaming and not self._normal_streaming)
                                and targeted_us
                                and self._manual_ip_override is None
                                and not data.get("party_join")
                                and cur_ip_cs != sender_ip
                                and not self._is_stream_delivering()
                                and (not self._streaming or not self._is_ip_recently_seen(cur_ip_cs))
                            ):
                                self.ip_var.set(sender_ip)
                                if self._control_listener:
                                    self._control_listener.set_target_ip(sender_ip)
                                if self._normal_streaming and self._udp_sender:
                                    self._udp_sender.update_target(sender_ip, int(self.ip_port_var.get() or AUDIO_PORT))
                            if data.get("party_join") is True:
                                if self._is_addressed_to_this_pc(data) and (self._party_view_state == "HOST" or self._party_streaming or self.party_extend_var.get()):
                                    self._register_party_device(sender_ip, data.get("device", "Phone Joiner"), data.get("audio_port", AUDIO_PORT), force=False)
                            elif data.get("party_leave") is True:
                                if self._is_addressed_to_this_pc(data):
                                    with self._party_lock:
                                        self._party_devices.pop(sender_ip, None)
                                    if self._udp_sender:
                                        self._udp_sender.remove_party_target(sender_ip)
                                    self._refresh_party_ui()

                            is_host = bool(data.get("is_party_host") or data.get("is_extended_host") or data.get("party_mode"))
                            if is_host:
                                if self._is_party_join_discovering() or self._party_joined_active:
                                    self._discovered_party_hosts[sender_ip] = {
                                        "name": data.get("device", "Phone Host"),
                                        "last_seen": time.monotonic(),
                                        "port": data.get("audio_port", AUDIO_PORT),
                                    }
                                    self._refresh_discovered_hosts_ui()
                            elif data.get("party_leave") is True or "is_party_host" in data or "is_extended_host" in data:
                                if self._discovered_party_hosts.pop(sender_ip, None) is not None:
                                    self._refresh_discovered_hosts_ui()
                        self._apply_incoming_config(data)
                    elif kind == "pc_announce":
                        host_ip = data.get("_sender_ip")
                        if host_ip and host_ip not in ("127.0.0.1", "0.0.0.0"):
                            dev_name = data.get("device") or data.get("pc_name") or "PC Host"
                            port = data.get("port") or data.get("audio_port", AUDIO_PORT)
                            is_serving = bool(data.get("serving", False))
                            platform = data.get("platform", "pc")
                            is_host = bool(
                                data.get("is_party_host")
                                or data.get("is_extended_host")
                                or data.get("party_mode")
                            )
                            if is_host:
                                # Party Hosts must NEVER appear in PLAY tab Available Servers
                                if self._discovered_servers.pop(host_ip, None) is not None:
                                    self._refresh_play_servers_ui()
                                if self._is_party_join_discovering() or self._party_joined_active:
                                    self._discovered_party_hosts[host_ip] = {
                                        "name": dev_name,
                                        "last_seen": time.monotonic(),
                                        "port": data.get("audio_port", AUDIO_PORT),
                                    }
                                    self._refresh_discovered_hosts_ui()
                            else:
                                extra_ips = data.get("ips") or []
                                self._register_discovered_server(host_ip, dev_name, port, is_serving, platform, extra_ips=extra_ips)
                                if self._discovered_party_hosts.pop(host_ip, None) is not None:
                                    self._refresh_discovered_hosts_ui()

                            # When this PC is hosting a party (not 1-to-1 SERVE), reject 1-to-1 PLAY pairing
                            if self._party_streaming and not self._normal_streaming:
                                continue

                            targeted_us, targeted_other = self._check_target_server_ownership(data)
                            cur_serve_ip = self.ip_var.get().strip()
                            disc_ip = str(data.get("disconnected_server_ip", "")).strip()
                            if disc_ip and disc_ip in self._get_local_adapter_ips() and cur_serve_ip == host_ip:
                                self._clear_connected_peer(peer_ip=cur_serve_ip, clear_manual=True)
                            elif not targeted_us and cur_serve_ip == host_ip and (targeted_other or self._manual_ip_override is None):
                                self._clear_connected_peer(peer_ip=cur_serve_ip, clear_manual=targeted_other)
                            elif targeted_us and self._manual_ip_override is None:
                                self._last_phone_seen_time = time.monotonic()
                                if data.get("playing") and not self._is_stream_delivering():
                                    self.ip_var.set(host_ip)
                                    self.ip_port_var.set(str(int(port or AUDIO_PORT)))
                                    if self._control_listener:
                                        self._control_listener.set_target_ip(host_ip)
                                    if self._normal_streaming and self._udp_sender:
                                        self._udp_sender.update_target(host_ip, int(port or AUDIO_PORT))
                                        self._update_combined_status()
                                    self.conn_device_name_var.set(dev_name)
                                    self.conn_device_ip_var.set(f"{host_ip}  •  CONNECTED (PLAYER ON)")
                                    self.phone_ip_var.set(f"Phone: {host_ip}:{int(port or AUDIO_PORT)}")
                                elif not data.get("playing") and cur_serve_ip == host_ip:
                                    self.conn_device_name_var.set(dev_name)
                                    self.conn_device_ip_var.set(f"{host_ip}  •  DETECTED (PLAYER OFF)")
                    elif kind == "beacon":
                        msg = data
                        sender_ip = msg.get("_sender_ip")
                        if sender_ip:
                            self._peer_last_seen[sender_ip] = time.monotonic()
                        is_host = bool(
                            msg.get("is_party_host")
                            or msg.get("is_extended_host")
                            or msg.get("party_mode")
                        )
                        is_serving_beacon = bool(msg.get("serving", False)) and not is_host
                        if is_host:
                            if sender_ip and self._discovered_servers.pop(sender_ip, None) is not None:
                                self._refresh_play_servers_ui()
                        elif is_serving_beacon and sender_ip and sender_ip not in ("127.0.0.1", "0.0.0.0"):
                            b_dev = msg.get("device", "Phone Server")
                            b_port = msg.get("audio_port", AUDIO_PORT)
                            b_plat = msg.get("platform", "android")
                            extra_ips = msg.get("ips") or []
                            self._register_discovered_server(sender_ip, b_dev, b_port, is_serving_beacon, b_plat, extra_ips=extra_ips)
                        elif not is_serving_beacon and sender_ip in self._discovered_servers:
                            if self._discovered_servers[sender_ip].get("platform") != "pc":
                                self._discovered_servers.pop(sender_ip, None)
                                self._refresh_play_servers_ui()
                        ips = msg.get("ips", [])
                        candidates = []
                        if sender_ip and sender_ip not in candidates:
                            candidates.append(sender_ip)
                        for ip in ips:
                            if ip and ip not in candidates:
                                candidates.append(ip)
                        for c in candidates:
                            self._peer_last_seen[c] = time.monotonic()

                        if not candidates:
                            continue

                        adapter_sel = self.adapter_combo.current()
                        active_adapter_ip = ""
                        if 0 <= adapter_sel < len(self._adapter_data):
                            active_adapter_ip = self._adapter_data[adapter_sel].get("ip", "")

                        if sender_ip and active_adapter_ip:
                            act_prefix = ".".join(active_adapter_ip.split(".")[:3]) + "."
                            if not sender_ip.startswith(act_prefix):
                                self._auto_refresh_adapters_if_changed(force=True, prefer_subnet_of=sender_ip)
                                adapter_sel = self.adapter_combo.current()
                                if 0 <= adapter_sel < len(self._adapter_data):
                                    active_adapter_ip = self._adapter_data[adapter_sel].get("ip", "")

                        all_up_adapters = [(i, a) for i, a in enumerate(self._adapter_data) if a.get("is_up")]
                        best_ip = None
                        matching_adapter_idx = None

                        if active_adapter_ip:
                            act_prefix = ".".join(active_adapter_ip.split(".")[:3]) + "."
                            for c in candidates:
                                if c.startswith(act_prefix):
                                    best_ip = c
                                    break

                        if not best_ip:
                            for idx, a in all_up_adapters:
                                a_ip = a.get("ip", "")
                                if a_ip:
                                    a_prefix = ".".join(a_ip.split(".")[:3]) + "."
                                    for c in candidates:
                                        if c.startswith(a_prefix):
                                            best_ip = c
                                            matching_adapter_idx = idx
                                            break
                                if best_ip:
                                    break

                        if not best_ip:
                            best_ip = candidates[0]

                        if msg.get("party_join") is True:
                            if self._is_addressed_to_this_pc(msg) and (self._party_view_state == "HOST" or self._party_streaming or self.party_extend_var.get()):
                                self._register_party_device(best_ip, msg.get("device", "Phone Joiner"), msg.get("audio_port", AUDIO_PORT), force=False)
                        elif msg.get("party_leave") is True:
                            if self._is_addressed_to_this_pc(msg):
                                with self._party_lock:
                                    self._party_devices.pop(best_ip, None)
                                if self._udp_sender:
                                    self._udp_sender.remove_party_target(best_ip)
                                self._refresh_party_ui()

                        if is_host:
                            if self._is_party_join_discovering() or self._party_joined_active:
                                self._discovered_party_hosts[best_ip] = {
                                    "name": msg.get("device", "Phone Host"),
                                    "last_seen": time.monotonic(),
                                    "port": msg.get("audio_port", AUDIO_PORT),
                                }
                                self._refresh_discovered_hosts_ui()
                        elif msg.get("party_leave") is True or "is_party_host" in msg or "is_extended_host" in msg:
                            if self._discovered_party_hosts.pop(best_ip, None) is not None:
                                self._refresh_discovered_hosts_ui()

                        # When this PC is hosting a party (not 1-to-1 SERVE), reject 1-to-1 PLAY pairing
                        if self._party_streaming and not self._normal_streaming:
                            continue

                        targeted_us, targeted_other = self._check_target_server_ownership(msg)
                        cur_serve_ip = self.ip_var.get().strip()
                        disc_ip = str(msg.get("disconnected_server_ip", "")).strip()
                        if disc_ip and disc_ip in self._get_local_adapter_ips():
                            if cur_serve_ip and (cur_serve_ip == sender_ip or cur_serve_ip == best_ip or cur_serve_ip in candidates):
                                self._clear_connected_peer(peer_ip=cur_serve_ip, clear_manual=True)
                                continue

                        is_explicitly_paired = bool(
                            targeted_us or (not targeted_other and self._manual_ip_override is not None and best_ip == self._manual_ip_override)
                        )

                        if not is_explicitly_paired and cur_serve_ip and (
                            cur_serve_ip == sender_ip or cur_serve_ip == best_ip or cur_serve_ip in candidates
                        ):
                            self._clear_connected_peer(peer_ip=cur_serve_ip, clear_manual=targeted_other)

                        if is_explicitly_paired:
                            self._last_phone_seen_time = time.monotonic()
                            dev_name = msg.get("device", "")
                            if dev_name and dev_name != "Android":
                                self._connected_phone_name = dev_name
                                self.conn_device_name_var.set(dev_name)
                            elif self._connected_phone_name == "Waiting for phone...":
                                self.conn_device_name_var.set("Android Phone")
                            is_playing = bool(msg.get("playing", False))
                            dev_key = dev_name or best_ip
                            was_playing = self._peer_device_playing.get(dev_key, False)
                            self._peer_device_playing[dev_key] = is_playing
                            is_serving = bool(msg.get("serving", False))
                            if is_playing and is_serving:
                                self.conn_device_ip_var.set(f"{best_ip}  •  CONNECTED (PLAYING + SERVING)")
                            elif is_playing:
                                self.conn_device_ip_var.set(f"{best_ip}  •  CONNECTED (PLAYER ON)")
                            elif is_serving:
                                self.conn_device_ip_var.set(f"{best_ip}  •  CONNECTED (SERVING AUDIO)")
                            else:
                                self.conn_device_ip_var.set(f"{best_ip}  •  DETECTED (PLAYER OFF — Tap Start on Phone)")

                            if matching_adapter_idx is not None and matching_adapter_idx != adapter_sel:
                                self.adapter_combo.current(matching_adapter_idx)
                                self._on_adapter_selected()

                            is_ip_focused = False
                            try:
                                is_ip_focused = (self.root.focus_get() == self.ip_entry)
                            except Exception:
                                pass

                            is_port_focused = False
                            try:
                                is_port_focused = (self.root.focus_get() == self.port_entry)
                            except Exception:
                                pass

                            adv_audio_port = msg.get("audio_port")
                            if adv_audio_port and isinstance(adv_audio_port, int) and 1024 <= adv_audio_port <= 65535 and not is_port_focused:
                                cur_port_str = self.ip_port_var.get().strip()
                                if str(adv_audio_port) != cur_port_str and not self._is_stream_delivering():
                                    self.ip_port_var.set(str(adv_audio_port))
                                    if self._normal_streaming and self._udp_sender:
                                        self._udp_sender.update_target(self.ip_var.get().strip(), adv_audio_port)

                            if not is_ip_focused and self._manual_ip_override is None and not msg.get("party_join"):
                                current_ip = self.ip_var.get().strip()
                                current_ip_alive = self._is_ip_recently_seen(current_ip)
                                up_prefixes = {
                                    ".".join(a["ip"].split(".")[:3]) + "."
                                    for a in self._adapter_data
                                    if a.get("is_up") and a.get("ip")
                                }
                                current_ip_on_up_subnet = bool(current_ip) and any(current_ip.startswith(p) for p in up_prefixes)

                                should_update_ip = (
                                    not current_ip
                                    or current_ip in ("127.0.0.1", "0.0.0.0", "255.255.255.255")
                                    or (not current_ip_on_up_subnet and not self._is_stream_delivering())
                                    or (current_ip not in candidates and (not self._streaming or not current_ip_alive or not self._is_stream_delivering()))
                                )
                                if not should_update_ip and active_adapter_ip and not self._is_stream_delivering():
                                    act_prefix = ".".join(active_adapter_ip.split(".")[:3]) + "."
                                    if not current_ip.startswith(act_prefix) and best_ip.startswith(act_prefix):
                                        should_update_ip = True

                                if should_update_ip:
                                    old_ip = current_ip
                                    self.ip_var.set(best_ip)
                                    if self._control_listener:
                                        self._control_listener.set_target_ip(best_ip)
                                    if self._normal_streaming and self._udp_sender:
                                        self._udp_sender.update_target(best_ip, int(self.ip_port_var.get() or AUDIO_PORT))
                                        self._update_combined_status()
                                    if old_ip != best_ip or not old_ip:
                                        cfg_pair = self._get_current_config()
                                        cfg_pair["force_sync"] = True
                                        cfg_pair.pop("target_server_ip", None)
                                        self._send_config_reliable([best_ip], cfg_pair)

                                if self._normal_streaming and is_playing and not was_playing:
                                    if self._manual_ip_override is None and self._udp_sender:
                                        self._udp_sender.update_target(self.ip_var.get().strip(), int(self.ip_port_var.get() or AUDIO_PORT))
                                    cfg_pair = self._get_current_config()
                                    cfg_pair["force_sync"] = True
                                    cfg_pair.pop("target_server_ip", None)
                                    self._send_config_reliable([best_ip], cfg_pair)
                                    if self._audio_capture:
                                        threading.Thread(target=self._audio_capture.ensure_alive, daemon=True).start()

                            is_ios = (msg.get("platform") == "ios" or msg.get("force_pcm") is True or
                                      "iphone" in dev_name.lower() or "ipad" in dev_name.lower())
                            if is_ios and (is_explicitly_paired or self._is_active_tx_target(best_ip)) and self.codec_var.get() != CODEC_PCM16:
                                self.codec_var.set(CODEC_PCM16)
                                self._update_codec_ui_state()
                                self._on_local_setting_changed()

                            self.phone_ip_var.set(f"Phone: {self.ip_var.get().strip() or best_ip}:{self.ip_port_var.get().strip() or AUDIO_PORT}")

                    elif kind == "stats":
                        s = data
                        targeted_us, targeted_other = self._check_target_server_ownership(s)
                        if targeted_other:
                            continue
                        cur_ip = self.ip_var.get().strip()
                        sender_ip_stat = s.get("_sender_ip")
                        if sender_ip_stat:
                            self._peer_last_seen[sender_ip_stat] = time.monotonic()
                        if self._party_streaming and not self._normal_streaming:
                            with self._party_lock:
                                is_joined_peer = bool(sender_ip_stat and sender_ip_stat in self._party_devices)
                            if is_joined_peer:
                                self._phone_stats = s
                                self.latency_var.set(
                                    f"Phone Buffer: {s.get('buffer_ms', '--'):.1f} ms"
                                    if isinstance(s.get("buffer_ms"), (int, float)) else "Phone Buffer: --"
                                )
                                self.loss_var.set(f"Dropped: {s.get('lost_packets', '--')}")
                            continue
                        is_paired_stat = bool(targeted_us or (self._manual_ip_override is not None and sender_ip_stat == self._manual_ip_override))
                        if not is_paired_stat:
                            continue
                        self._last_phone_seen_time = time.monotonic()
                        dev_name = s.get("device", "")
                        if dev_name and dev_name != "Android":
                            self._connected_phone_name = dev_name
                            self.conn_device_name_var.set(dev_name)
                        elif self._connected_phone_name == "Waiting for phone...":
                            self.conn_device_name_var.set("Android Phone")

                        is_ios = (s.get("platform") == "ios" or s.get("force_pcm") is True or
                                  "iphone" in dev_name.lower() or "ipad" in dev_name.lower())
                        if is_ios and self._is_active_tx_target(s.get("_sender_ip")) and self.codec_var.get() != CODEC_PCM16:
                            self.codec_var.set(CODEC_PCM16)
                            self._update_codec_ui_state()
                            self._on_local_setting_changed()
                        sender_ip = s.get("_sender_ip") or cur_ip
                        rx_pps_phone = int(s.get("rx_pps", 0) or 0)
                        if rx_pps_phone > 0:
                            self._last_phone_rx_pps_time = time.monotonic()
                        is_playing = bool(s.get("playing", False)) or rx_pps_phone > 0
                        is_serving = bool(s.get("serving", False)) or int(s.get("serve_pps", 0) or 0) > 0

                        up_prefixes = {
                            ".".join(a["ip"].split(".")[:3]) + "."
                            for a in self._adapter_data
                            if a.get("is_up") and a.get("ip")
                        }
                        cur_ip_on_up_subnet = bool(cur_ip) and any(cur_ip.startswith(p) for p in up_prefixes)

                        if self._normal_streaming and is_playing and sender_ip and self._manual_ip_override is None and not s.get("party_join"):
                            should_stat_switch = (
                                targeted_us
                                and sender_ip != cur_ip
                                and rx_pps_phone == 0
                                and not self._is_stream_delivering()
                                and (not self._is_ip_recently_seen(cur_ip) or not cur_ip_on_up_subnet)
                            )
                            if should_stat_switch:
                                self.ip_var.set(sender_ip)
                                if self._control_listener:
                                    self._control_listener.set_target_ip(sender_ip)
                                if self._udp_sender:
                                    self._udp_sender.update_target(sender_ip, int(self.ip_port_var.get() or AUDIO_PORT))
                                cfg_pair = self._get_current_config()
                                cfg_pair["force_sync"] = True
                                cfg_pair.pop("target_server_ip", None)
                                self._send_config_reliable([sender_ip], cfg_pair)
                                cur_ip = sender_ip
                                self._update_combined_status()
                        if cur_ip:
                            if is_playing and rx_pps_phone > 0:
                                self.conn_device_ip_var.set(f"{cur_ip}  •  STREAMING LIVE ({rx_pps_phone} pps)")
                            elif is_playing:
                                self.conn_device_ip_var.set(f"{cur_ip}  •  CONNECTED (PLAYER ON)")
                            elif is_serving:
                                self.conn_device_ip_var.set(f"{cur_ip}  •  CONNECTED (SERVING AUDIO)")
                            else:
                                self.conn_device_ip_var.set(f"{cur_ip}  •  DETECTED (PLAYER OFF — Tap Start on Phone)")
                        if sender_ip and s.get("party_join") is True:
                            if self._is_addressed_to_this_pc(s) and (self._party_view_state == "HOST" or self._party_streaming or self.party_extend_var.get()):
                                self._register_party_device(sender_ip, dev_name or "Phone Joiner", s.get("audio_port", AUDIO_PORT), force=False)
                        elif sender_ip and s.get("party_join") is False:
                            if self._is_addressed_to_this_pc(s):
                                with self._party_lock:
                                    self._party_devices.pop(sender_ip, None)
                                if self._udp_sender:
                                    self._udp_sender.remove_party_target(sender_ip)
                                self._refresh_party_ui()

                        # Remote phone STATS update SERVE tab metrics only; PLAY tab reads local self._phone_receiver.get_stats()
                        if not self._play_active:
                            if hasattr(self, "play_buf_level_var"):
                                self.play_buf_level_var.set("-- ms")
                            if hasattr(self, "play_target_var"):
                                self.play_target_var.set(f"{self.custom_buffer_var.get():.1f} ms")
                        self._update_combined_status()

                        self.latency_var.set(
                            f"Phone Buffer: {s.get('buffer_ms', '--'):.1f} ms"
                            if isinstance(s.get("buffer_ms"), (int, float)) else "Phone Buffer: --"
                        )
                        lost = s.get("lost_packets", "--")
                        self.loss_var.set(f"Dropped: {lost}")
                except Exception as exc:
                    logger.warning("Error processing UI queue item %s: %s", item[0] if item else "?", exc)
        except queue.Empty:
            pass

    def _status_set(self, text: str, color: str = FG) -> None:
        self.status_var.set(text)
        self.status_label.config(fg=color)
        if hasattr(self, "status_dot_label"):
            self.status_dot_label.config(fg=color)

    # ------------------------------------------------------------------
    # Virtual Device & Driver Actions
    # ------------------------------------------------------------------

    def _install_driver(self) -> None:
        self._status_set("Provisioning AirSpeaker Virtual Speaker...", ACCENT)
        threading.Thread(target=self._do_install_driver, daemon=True).start()

    def _do_install_driver(self) -> None:
        ok, msg, reboot_req = create_airspeaker_virtual_device()
        if reboot_req:
            msg = f"{msg}\n\nPlease reboot Windows to complete audio endpoint registration."
        self._ui_queue.put(("driver_done", (ok, msg)))

    def _remove_virtual_device(self) -> None:
        self._status_set("Removing AirSpeaker Virtual Speaker...", ACCENT)
        def _worker():
            ok, msg = remove_airspeaker_virtual_device(self.cfg)
            self._ui_queue.put(("driver_done", (ok, msg)))
        threading.Thread(target=_worker, daemon=True).start()

    def _switch_to_virtual_speaker(self) -> None:
        if VirtualOutputRouter.activate_virtual_output(self.cfg):
            self._status_set("Switched PC output to AirSpeaker Virtual Speaker", ACCENT)
        else:
            messagebox.showwarning("Virtual Speaker", "AirSpeaker Virtual Speaker is not installed or active.")

    def _restore_pc_speakers(self) -> None:
        if VirtualOutputRouter.restore_physical_output(self.cfg):
            self._status_set("Restored PC physical speakers", ACCENT)
        else:
            messagebox.showwarning("Virtual Speaker", "Could not restore physical speakers automatically.")

    def _show_firewall_dialog(self) -> None:
        from firewall import apply_firewall_rules
        os_name = "macOS" if sys.platform == "darwin" else ("Linux" if sys.platform.startswith("linux") else "Windows")
        dlg = tk.Toplevel(self.root)
        dlg.title(f"{os_name} Firewall Configuration")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)

        tk.Label(
            dlg, text=f"{os_name} Firewall Configuration",
            bg=BG, fg=FG, font=FONT_MONO_LG
        ).pack(anchor="w", padx=12, pady=(12, 6))

        tk.Label(
            dlg,
            text="Inbound UDP ports 5004 and 5005 must be allowed\nso Android, iOS, and PC/Mac/Linux can stream audio and sync settings.",
            bg=BG, fg=FG, font=FONT_MONO, justify="left",
        ).pack(anchor="w", padx=12, pady=4)

        btn_f = ttk.Frame(dlg)
        btn_f.pack(fill="x", padx=12, pady=12)

        def _apply():
            ok, msg = apply_firewall_rules()
            if ok:
                messagebox.showinfo("Firewall Rules", f"Rules applied successfully!\n\n{msg}", parent=dlg)
                dlg.destroy()
            else:
                messagebox.showwarning("Firewall Rules", msg, parent=dlg)

        ttk.Button(btn_f, text="Apply Automatically (Admin Prompt)", command=_apply).pack(side="left")
        ttk.Button(btn_f, text="Close", command=dlg.destroy).pack(side="right")

    # ------------------------------------------------------------------
    # Config & Lifecycle
    # ------------------------------------------------------------------

    def _load_config_into_ui(self) -> None:
        self._suppress_sync = True
        try:
            self.ip_var.set("")
            self.ip_port_var.set(str(self.cfg.get("phone_port", AUDIO_PORT)))
            self.codec_var.set(int(self.cfg.get("codec", CODEC_PCM16)))
            self.bitrate_var.set(str(self.cfg.get("opus_bitrate_kbps", 192)))
            self.frame_ms_var.set(str(self.cfg.get("frame_ms", 5)))
            self.buffer_mode_var.set(self.cfg.get("buffer_mode", "AUTO"))
            buf_ms = float(self.cfg.get("custom_buffer_ms", 30.0))
            self.custom_buffer_var.set(buf_ms)
            for lbl in getattr(self, "_buffer_val_labels", []):
                try:
                    lbl.config(text=f"{buf_ms:.1f} ms")
                except Exception:
                    pass
            if hasattr(self, "buffer_val_label"):
                self.buffer_val_label.config(text=f"{buf_ms:.1f} ms")
            if hasattr(self, "play_target_var"):
                self.play_target_var.set(f"{buf_ms:.1f} ms")
            is_auto_cfg = (self.buffer_mode_var.get() == "AUTO")
            if self._phone_receiver:
                self._phone_receiver.set_auto_mode(is_auto_cfg)
                self._phone_receiver.set_target_buffer_ms(buf_ms)
            if self._party_join_receiver:
                self._party_join_receiver.set_auto_mode(is_auto_cfg)
                self._party_join_receiver.set_target_buffer_ms(buf_ms)
            self.volume_gain_var.set(float(self.cfg.get("volume_gain", 1.0)))
            self.gain_val_label.config(text=f"{int(self.volume_gain_var.get() * 100)}%")
            if hasattr(self, "conn_vol_pct_label"):
                self.conn_vol_pct_label.config(text=f"{int(self.volume_gain_var.get() * 100)}%")
            m = bool(self.cfg.get("muted", False))
            self.muted_var.set(m)
            self.mute_btn.config(bg=ERROR_BG if m else INPUT_BG, text="MUTED" if m else "MUTE")
            if hasattr(self, "conn_mute_icon_btn"):
                self.conn_mute_icon_btn.config(text="🔇" if m else "🔊")
            self.direction_var.set(self.cfg.get("direction", "PC_TO_PHONE"))
            self.audio_profile_var.set(self.cfg.get("audio_profile", "BALANCED"))
            self.tray_var.set(bool(self.cfg.get("minimize_to_tray", True)))
            self.sync_os_vol_var.set(bool(self.cfg.get("sync_os_vol", True)))
            self.party_mode_var.set(False)
            if self._control_listener:
                self._control_listener.set_party_mode(False)
            self._update_codec_ui_state()
            self._update_expected_delay_label()
            self._update_party_join_host_cfg_label()
            self._last_buf_slider_val = round(float(self.custom_buffer_var.get()), 1)
            self._last_gain_slider_val = round(float(self.volume_gain_var.get()), 2)
            if hasattr(self, "root") and hasattr(self.root, "update_idletasks"):
                try:
                    self.root.update_idletasks()
                except Exception:
                    pass
        finally:
            self._suppress_sync = False

    def _save_config(self) -> None:
        self.cfg["phone_ip"] = self.ip_var.get().strip()
        try:
            self.cfg["phone_port"] = int(self.ip_port_var.get().strip())
        except ValueError:
            pass
        self.cfg["codec"] = self.codec_var.get()
        self.cfg["opus_bitrate_kbps"] = int(self.bitrate_var.get())
        self.cfg["bitrate"] = int(self.bitrate_var.get()) * 1000
        self.cfg["frame_ms"] = int(self.frame_ms_var.get())
        self.cfg["buffer_mode"] = self.buffer_mode_var.get()
        self.cfg["custom_buffer_ms"] = self.custom_buffer_var.get()
        self.cfg["volume_gain"] = self.volume_gain_var.get()
        self.cfg["muted"] = self.muted_var.get()
        self.cfg["direction"] = self.direction_var.get()
        self.cfg["audio_profile"] = self.audio_profile_var.get()
        self.cfg["minimize_to_tray"] = self.tray_var.get()
        self.cfg["sync_os_vol"] = bool(self.sync_os_vol_var.get())
        self.cfg["audio_output_engine"] = self._phone_audio_engine
        self.cfg["enable_audio_effects"] = self._phone_audio_fx
        self.cfg["exclusive_audio_mode"] = self._phone_exclusive_mode
        self.cfg["stop_on_headset_disconnect"] = self._phone_headset_disc
        self.cfg["party_mode"] = self.party_mode_var.get()
        with self._party_lock:
            self.cfg["party_ips"] = list(self._party_devices.keys())
        self.cfg["config_rev"] = self._config_rev
        self.cfg["listen_port"] = self._get_pc_listen_port()
        save(self.cfg)

    def _show_help_dialog(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("AirSpeaker — Guide")
        dlg.configure(bg=BG)
        dlg.geometry("620x480")
        dlg.resizable(True, True)

        header = tk.Frame(dlg, bg=BG)
        header.pack(fill="x", padx=14, pady=(12, 8))
        tk.Label(
            header, text="AirSpeaker Guide",
            bg=BG, fg=FG, font=FONT_UI_TITLE
        ).pack(side="left")
        StudioButton(header, text="Close", bg=INPUT_BG, fg=FG, font=FONT_MONO_SM, padx=10, pady=3, command=dlg.destroy).pack(side="right")

        text_frame = tk.Frame(dlg, bg=CARD_BG, highlightbackground=BORDER_COL, highlightthickness=1)
        text_frame.pack(fill="both", expand=True, padx=14, pady=(0, 14))

        scrollbar = ttk.Scrollbar(text_frame, orient="vertical")
        scrollbar.pack(side="right", fill="y")

        guide_text = tk.Text(
            text_frame, bg=CARD_BG, fg=FG, insertbackground=FG,
            font=FONT_MONO, wrap="word", yscrollcommand=scrollbar.set,
            padx=14, pady=12, bd=0, highlightthickness=0
        )
        guide_text.pack(fill="both", expand=True)
        scrollbar.config(command=guide_text.yview)

        help_content = (
            "AirSpeaker — Low-Latency Wireless Audio (UDP 5004 / 5005)\n\n"
            "Platforms Supported:\n"
            "• Windows 10 / 11 (WASAPI Loopback + Virtual Speaker auto-routing)\n"
            "• Linux (PipeWire / PulseAudio native AirSpeaker_Sink)\n"
            "• macOS (CoreAudio + BlackHole 2ch loopback)\n"
            "• Android & iOS (Ultra-low-latency audio player, internal serve, Party sync)\n\n"
            "Tabs:\n"
            "1. Play: Receive audio streamed from a phone or another PC/Mac over UDP 5004.\n"
            "2. Serve: Stream system audio to your phone or peer; virtual routing automatically mutes physical speakers and restores them on stop.\n"
            "3. Party: Host a multi-device broadcast with a scannable QR code, or Join a nearby host and optionally extend it over your hotspot.\n"
            "4. Settings: App updates, virtual speaker routing, Universal 5-Band EQ, tray/volume sync, and the collapsible Advanced drawer for adapters, ports, and firewall.\n"
        )
        guide_text.insert("1.0", help_content)
        guide_text.config(state="disabled")

    def _on_close(self) -> None:
        if _IS_MAC:
            if self.tray_var.get():
                self.root.iconify()
            else:
                self._quit_app()
            return
        if self.tray_var.get() and _TRAY_AVAILABLE:
            if not self._tray_icon:
                self._setup_tray()
            if self._tray_icon is not None:
                self.root.withdraw()
            else:
                self._quit_app()
        else:
            self._quit_app()

    def _setup_tray(self) -> None:
        if not _TRAY_AVAILABLE or pystray is None:
            return
        try:
            menu = pystray.Menu(
                pystray.MenuItem("Open", self._on_tray_open, default=True),
                pystray.MenuItem("Exit", self._on_tray_exit),
            )
            img = _make_tray_image(64)
            if img is None:
                return
            self._tray_icon = pystray.Icon("AirSpeaker", img, "AirSpeaker", menu)
            threading.Thread(target=self._tray_icon.run, daemon=True).start()
        except Exception as e:
            logger.warning("Failed to start tray icon: %s", e)

    def _on_tray_open(self, icon=None, item=None) -> None:
        self.root.after(0, self._restore_from_tray)

    def _restore_from_tray(self) -> None:
        self.root.deiconify()
        self.root.lift()

    def _on_tray_exit(self, icon=None, item=None) -> None:
        self.root.after(0, self._quit_app)

    def _quit_app(self) -> None:
        if self._streaming:
            self._stop_streaming()
        if self._party_joined_active or self._party_join_receiver:
            try:
                self._stop_party_join()
            except Exception:
                pass
        if self._phone_receiver:
            try:
                self._phone_receiver.stop()
            except Exception:
                pass
            self._phone_receiver = None
        if hasattr(self, "_party_relay_sock") and self._party_relay_sock:
            try:
                self._party_relay_sock.close()
            except Exception:
                pass
            self._party_relay_sock = None
        if self._control_listener:
            try:
                self._control_listener.stop()
            except Exception:
                pass
            self._control_listener = None
        if self._tray_icon:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        if self._save_config_after_id is not None:
            try:
                self.root.after_cancel(self._save_config_after_id)
            except Exception:
                pass
            self._save_config_after_id = None
        self._save_config()
        self.root.destroy()
        sys.exit(0)

    # ------------------------------------------------------------------
    # GitHub Automatic & Manual Update Handlers
    # ------------------------------------------------------------------

    def _check_updates_background(self) -> None:
        def _worker():
            try:
                info = updater.check_for_updates()
                if info and info.get("available"):
                    skipped = self.cfg.get("skipped_update_id", "")
                    if info.get("update_id") != skipped:
                        self.root.after(0, lambda: self._show_update_bar(info))
            except Exception as exc:
                logger.debug("Background update check failed: %s", exc)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_cancel_update_download(self) -> None:
        if getattr(self, "_update_downloading", False):
            self._update_cancel_event.set()
            if hasattr(self, "btn_cancel_update"):
                self.btn_cancel_update.config(state="disabled")
            if hasattr(self, "update_status_label"):
                self.update_status_label.config(text="Cancelling download...", fg=WARN)

    def _is_addressed_to_this_pc(self, msg: dict) -> bool:
        target_host = (msg.get("party_host_ip") or "").strip()
        if not target_host or target_host == "255.255.255.255":
            return True
        local_ips = {a.get("ip") for a in self._adapter_data if a.get("ip")}
        return target_host in local_ips

    def _show_update_bar(self, info: Dict[str, Any]) -> None:
        self._latest_update_info = info
        self._downloaded_update_path = None
        v_disp = info.get("display_version", info.get("tag_name", ""))
        self.update_bar_label.config(text=f"⬆ New Update Available ({v_disp})")
        if hasattr(self, "banner_install_btn"):
            self.banner_install_btn.pack_forget()
        if hasattr(self, "banner_files_btn"):
            self.banner_files_btn.pack_forget()
        self.update_now_btn.config(state="normal")
        if not self.update_now_btn.winfo_ismapped():
            self.update_now_btn.pack(side="left", padx=4, pady=2)
        anchor_widget = getattr(self, "tab_bar_frame", None) or getattr(self, "notebook", None)
        if anchor_widget is not None:
            self.update_bar_frame.pack(fill="x", padx=14, pady=(0, 8), before=anchor_widget)
        else:
            self.update_bar_frame.pack(fill="x", padx=14, pady=(0, 8))

        if hasattr(self, "update_done_actions_frame"):
            self.update_done_actions_frame.pack_forget()
        if hasattr(self, "update_status_label"):
            self.update_status_label.config(text=f"New update available: {v_disp} (Downloads/AirSpeaker)", fg="#00FFCC")
        if hasattr(self, "btn_download_update_settings"):
            self.btn_download_update_settings.config(text=f"⬇ Download Update ({v_disp})", state="normal")
            self.btn_download_update_settings.pack(fill="x", padx=4, pady=(2, 4))

    def _on_click_install_downloaded_update(self) -> None:
        if not self._downloaded_update_path:
            return
        info = self._latest_update_info or {}
        ok, msg, should_quit = updater.install_downloaded_update(
            self._downloaded_update_path,
            is_win_installed=bool(info.get("is_windows_installed", updater.is_windows_installed())),
        )
        if hasattr(self, "update_status_label"):
            self.update_status_label.config(text=msg, fg=ACCENT if ok else WARN)
        if ok and should_quit:
            self.root.after(500, self._quit_app)
        elif not ok:
            messagebox.showwarning("Install Update", msg)

    def _on_click_see_in_files(self) -> None:
        updater.open_downloads_folder(self._downloaded_update_path)

    def _on_click_update_now(self) -> None:
        if not self._latest_update_info:
            return
        if getattr(self, "_update_downloading", False):
            return
        info = self._latest_update_info
        download_url = info.get("download_url", "")
        asset_name = info.get("asset_name", "") or "AirSpeaker-Update"
        html_url = info.get("html_url", "")

        if not download_url or download_url == html_url:
            webbrowser.open(html_url or download_url)
            return

        self._update_downloading = True
        self._downloaded_update_path = None
        self._update_cancel_event.clear()
        self.update_now_btn.config(state="disabled")
        if hasattr(self, "btn_download_update_settings"):
            self.btn_download_update_settings.config(state="disabled")
            self.btn_download_update_settings.pack_forget()
        if hasattr(self, "update_done_actions_frame"):
            self.update_done_actions_frame.pack_forget()
        if hasattr(self, "banner_install_btn"):
            self.banner_install_btn.pack_forget()
        if hasattr(self, "banner_files_btn"):
            self.banner_files_btn.pack_forget()
        if hasattr(self, "btn_check_updates"):
            self.btn_check_updates.config(state="disabled")
        if hasattr(self, "btn_cancel_update"):
            self.btn_cancel_update.config(state="normal")
        if hasattr(self, "update_progress_frame"):
            self.update_progress_frame.pack(fill="x", padx=4, pady=4)
        if hasattr(self, "update_bar_progress"):
            self.update_bar_progress.pack(side="left", padx=4, pady=2)
            self.update_bar_progress.config(mode="indeterminate")
            self.update_bar_progress.start(10)

        init_txt = f"Downloading {asset_name} to Downloads/AirSpeaker..."
        self.update_bar_label.config(text=init_txt)
        if hasattr(self, "update_status_label"):
            self.update_status_label.config(text=init_txt, fg=PRIMARY)
        if hasattr(self, "update_progress_label"):
            self.update_progress_label.config(text=init_txt)

        def _on_progress(downloaded: int, total: int, speed: float) -> None:
            def _apply():
                pct = int((downloaded / total) * 100) if total > 0 else 0
                pct_str = f" ({pct}%)" if total > 0 else ""
                speed_str = f" • {updater.format_speed(speed)}" if speed > 0 else ""
                txt = f"{updater.format_bytes(downloaded)} / {updater.format_bytes(total) if total > 0 else '??'}{pct_str}{speed_str}"
                self.update_bar_label.config(text=f"⬇ {asset_name}: {txt}")
                if hasattr(self, "update_progress_label"):
                    self.update_progress_label.config(text=txt)
                if hasattr(self, "update_bar_progress") and total > 0:
                    self.update_bar_progress.stop()
                    self.update_bar_progress.config(mode="determinate", value=pct)
                if hasattr(self, "update_progress_bar"):
                    if total > 0:
                        self.update_progress_bar.config(mode="determinate", value=pct)
                    else:
                        self.update_progress_bar.config(mode="indeterminate")
            self.root.after(0, _apply)

        def _on_complete(saved_path: str) -> None:
            def _finish():
                self._update_downloading = False
                self._downloaded_update_path = saved_path
                if hasattr(self, "btn_check_updates"):
                    self.btn_check_updates.config(state="normal")
                if hasattr(self, "btn_cancel_update"):
                    self.btn_cancel_update.config(state="disabled")
                if hasattr(self, "update_bar_progress"):
                    self.update_bar_progress.stop()
                    self.update_bar_progress.pack_forget()
                if hasattr(self, "update_progress_bar"):
                    self.update_progress_bar.config(mode="determinate", value=100)
                if hasattr(self, "update_progress_frame"):
                    self.update_progress_frame.pack_forget()

                done_txt = f"✔ Saved to Downloads/AirSpeaker/{asset_name}"
                self.update_bar_label.config(text=done_txt)
                self.update_now_btn.pack_forget()
                if hasattr(self, "banner_install_btn"):
                    self.banner_install_btn.pack(side="left", padx=4, pady=2)
                if hasattr(self, "banner_files_btn"):
                    self.banner_files_btn.pack(side="left", padx=4, pady=2)
                if hasattr(self, "update_status_label"):
                    self.update_status_label.config(text=done_txt, fg=ACCENT)
                if hasattr(self, "update_done_actions_frame"):
                    self.update_done_actions_frame.pack(fill="x", padx=4, pady=(4, 2))
            self.root.after(0, _finish)

        def _on_error(exc: Exception) -> None:
            def _fail():
                self._update_downloading = False
                self.update_now_btn.config(state="normal")
                if hasattr(self, "btn_check_updates"):
                    self.btn_check_updates.config(state="normal")
                if hasattr(self, "btn_cancel_update"):
                    self.btn_cancel_update.config(state="disabled")
                if hasattr(self, "update_bar_progress"):
                    self.update_bar_progress.stop()
                    self.update_bar_progress.pack_forget()
                if hasattr(self, "update_progress_frame"):
                    self.update_progress_frame.pack_forget()
                if hasattr(self, "btn_download_update_settings") and self._latest_update_info:
                    self.btn_download_update_settings.config(state="normal")
                    self.btn_download_update_settings.pack(fill="x", padx=4, pady=(2, 4))
                msg = "Download cancelled." if isinstance(exc, InterruptedError) else f"Download failed: {exc}"
                self.update_bar_label.config(text=msg)
                if hasattr(self, "update_status_label"):
                    self.update_status_label.config(text=msg, fg=WARN)
            self.root.after(0, _fail)

        updater.download_update_to_downloads(
            download_url=download_url,
            filename=asset_name,
            on_progress=_on_progress,
            on_complete=_on_complete,
            on_error=_on_error,
            cancel_event=self._update_cancel_event,
        )

    def _on_click_skip_update(self) -> None:
        if self._latest_update_info:
            self.cfg["skipped_update_id"] = self._latest_update_info.get("update_id", "")
            self._save_config()
        self.update_bar_frame.pack_forget()

    def _on_check_updates_manual(self) -> None:
        self.update_status_label.config(text="Checking for updates...", fg=ACCENT)
        self.btn_check_updates.config(state="disabled")

        def _worker():
            try:
                info = updater.check_for_updates(raise_on_error=True)
                if info and info.get("available"):
                    def _show():
                        self.btn_check_updates.config(state="normal")
                        v_disp = info.get("display_version", info.get("tag_name", ""))
                        self.update_status_label.config(text=f"New update available: {v_disp}", fg="#00FFCC")
                        self._show_update_bar(info)
                    self.root.after(0, _show)
                else:
                    def _up_to_date():
                        self.btn_check_updates.config(state="normal")
                        self.update_status_label.config(text=f"AirSpeaker v{APP_VERSION} is up to date.", fg=ACCENT)
                        messagebox.showinfo("Up to Date", f"AirSpeaker v{APP_VERSION} is currently up to date!")
                    self.root.after(0, _up_to_date)
            except urllib.error.HTTPError as exc:
                def _http_err():
                    self.btn_check_updates.config(state="normal")
                    if exc.code == 404:
                        msg = "No published release found yet on GitHub."
                    elif exc.code == 403:
                        msg = "GitHub API rate limit exceeded — try again in a few minutes."
                    else:
                        msg = f"Update check failed (HTTP {exc.code})."
                    self.update_status_label.config(text=msg, fg=WARN)
                self.root.after(0, _http_err)
            except Exception as exc:
                def _err():
                    self.btn_check_updates.config(state="normal")
                    self.update_status_label.config(text="Could not check for updates (offline).", fg=WARN)
                self.root.after(0, _err)

        threading.Thread(target=_worker, daemon=True).start()


def run_ui(cfg: Dict[str, Any]) -> None:
    root = tk.Tk()
    app = AirSpeakerApp(root, cfg)
    root.mainloop()


if __name__ == "__main__":
    from config import load
    run_ui(load())
