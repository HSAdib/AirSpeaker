"""
audio_output.py — PC audio playback and zero-drop Audio Receiver
(reverse streaming / party join).
Supports Windows (WASAPI/PyAudio) and Linux (PipeWire/PulseAudio/PyAudio).
"""

import collections
import logging
import math
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from config import clean_subprocess_env
from equalizer import StereoFiveBandBiquadDSP

_PYAUDIO_IMPORT_ERROR: Optional[str] = None
try:
    try:
        import pyaudiowpatch as pyaudio
    except ImportError:
        import pyaudio
    _PYAUDIO_AVAILABLE = True
except ImportError as _exc:
    pyaudio = None
    _PYAUDIO_AVAILABLE = False
    _PYAUDIO_IMPORT_ERROR = str(_exc)

try:
    import soxr
    _SOXR_AVAILABLE = True
except ImportError:
    soxr = None
    _SOXR_AVAILABLE = False

from opus_codec import OpusDecoder
from protocol import (
    AUDIO_PORT,
    CODEC_OPUS,
    CODEC_PCM16,
    SAMPLE_RATE,
    CHANNELS,
    parse_header,
)

logger = logging.getLogger(__name__)
_IS_LINUX = sys.platform.startswith("linux")

_VIRTUAL_KEYWORDS = [
    "virtual",
    "cable",
    "airspeaker",
    "air speaker",
    "vb-audio",
    "voicemeeter",
    "vac",
    "null",
]

_MAPPER_KEYWORDS = [
    "microsoft sound mapper",
    "primary sound driver",
    "primary sound capture driver",
]

_BT_HFP_KEYWORDS = (
    "hands-free",
    "ag audio",
    "hfp",
    "sco",
)

_BT_KEYWORDS = (
    "bluetooth", "a2dp", "bth", "bluez", "airpods", "galaxy buds", "earbuds",
    "wf-1000", "wh-1000", "wh-ch", "soundcore", "qcy", "jbl", "bose", "beats",
    "anker", "edifier", "marshall", "jabra", "skullcandy", "oneplus buds",
    "redmi buds", "realme buds", "nothing ear", "oraimo", "boat ", "baseus",
    "tws", "wireless", " stereo)",
)


def is_bluetooth_hfp_name(name: str) -> bool:
    """Return True if the device name indicates a low-bandwidth Bluetooth Hands-Free (HFP/SCO) endpoint."""
    low = (name or "").lower()
    return any(kw in low for kw in _BT_HFP_KEYWORDS)


def is_bluetooth_device_name(name: str) -> bool:
    """Return True if the device name indicates a Bluetooth audio endpoint."""
    low = (name or "").lower()
    return is_bluetooth_hfp_name(low) or any(kw in low for kw in _BT_KEYWORDS)


def _bt_device_base_name(name: str) -> str:
    low = normalize_device_name(name)
    for token in ("hands-free ag audio", "hands-free", "ag audio", "stereo", "hfp", "sco", "a2dp"):
        low = low.replace(token, " ")
    for ch in "()-[]":
        low = low.replace(ch, " ")
    return " ".join(low.split()).strip()


def _prefer_a2dp_over_hfp(
    pa: "pyaudio.PyAudio",
    dev_idx: Optional[int],
    dev_name: str,
) -> Tuple[Optional[int], str]:
    """Never use a Bluetooth Hands-Free (HFP/SCO) output when a Stereo A2DP or non-HFP endpoint exists."""
    if not is_bluetooth_hfp_name(dev_name):
        return dev_idx, dev_name
    base = _bt_device_base_name(dev_name)
    best_cand: Optional[Tuple[int, int, str]] = None
    try:
        preferred_api = 0
        for api_idx in range(pa.get_host_api_count()):
            try:
                if "mme" in pa.get_host_api_info_by_index(api_idx).get("name", "").lower():
                    preferred_api = api_idx
                    break
            except Exception:
                continue
        for i in range(pa.get_device_count()):
            try:
                info = pa.get_device_info_by_index(i)
                if int(info.get("maxOutputChannels", 0)) <= 0 or info.get("isLoopbackDevice", False):
                    continue
                cname = info.get("name", "").strip()
                clow = cname.lower()
                if any(mk in clow for mk in _MAPPER_KEYWORDS) or is_virtual_device_name(cname):
                    continue
                if is_bluetooth_hfp_name(cname):
                    continue
                cbase = _bt_device_base_name(cname)
                api_penalty = 0 if int(info.get("hostApi", 0)) == preferred_api else 10
                if base and (base == cbase or base in cbase or cbase in base):
                    prio = 0 + api_penalty
                elif is_bluetooth_device_name(cname):
                    prio = 2 + api_penalty
                else:
                    prio = 5 + api_penalty
                if best_cand is None or prio < best_cand[0]:
                    best_cand = (prio, i, cname)
            except Exception:
                continue
    except Exception:
        pass
    if best_cand is not None:
        logger.info("Avoiding BT Hands-Free endpoint '%s'; selecting Stereo '%s' (idx=%d)", dev_name, best_cand[2], best_cand[1])
        return best_cand[1], best_cand[2]
    return dev_idx, dev_name


def normalize_device_name(name: str) -> str:
    """Normalize a device name so Loopback and Output endpoints of the same device can be matched."""
    s = (name or "").lower()
    for tag in ["[loopback]", "(loopback)", "monitor: ", "[pipewire/pulse] ", "(default)"]:
        s = s.replace(tag, "")
    return " ".join(s.split()).strip()


def is_virtual_device_name(name: str) -> bool:
    name_lower = (name or "").lower()
    return any(kw in name_lower for kw in _VIRTUAL_KEYWORDS)


def list_output_devices() -> List[Dict]:
    """
    Return real audio output devices (plus Linux PulseAudio/PipeWire sinks),
    excluding OS Sound Mapper redirectors that cause loopback feedback loops.
    Physical speakers/headphones are sorted first, followed by virtual cables.
    """
    devices = []
    if _IS_LINUX and shutil.which("pactl"):
        try:
            default_sink = ""
            res_def = subprocess.run(
                ["pactl", "get-default-sink"], capture_output=True, text=True, timeout=2, env=clean_subprocess_env()
            )
            if res_def.returncode == 0:
                default_sink = res_def.stdout.strip()

            res = subprocess.run(
                ["pactl", "list", "short", "sinks"], capture_output=True, text=True, timeout=2, env=clean_subprocess_env()
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 2:
                        sink_name = parts[1].strip()
                        is_virt = is_virtual_device_name(sink_name)
                        devices.append({
                            "index": f"pulse:{sink_name}",
                            "name": f"[PipeWire/Pulse] {sink_name}",
                            "sample_rate": SAMPLE_RATE,
                            "channels": CHANNELS,
                            "is_default": (sink_name == default_sink),
                            "is_virtual": is_virt,
                            "is_bluetooth": is_bluetooth_device_name(sink_name),
                            "is_bt_hfp": is_bluetooth_hfp_name(sink_name),
                        })
        except Exception:
            pass

    if _IS_LINUX and devices:
        devices.sort(key=lambda d: (not d.get("is_default", False), d.get("is_virtual", False), d.get("name", "")))
        return devices

    if not _PYAUDIO_AVAILABLE:
        return devices

    try:
        pa = pyaudio.PyAudio()
        try:
            default_name_norm = ""
            try:
                def_info = pa.get_default_output_device_info()
                default_name_norm = normalize_device_name(def_info.get("name", ""))
            except Exception:
                pass

            # Prefer MME host API on Windows for clean 100% paInt16 / 48kHz compatibility, fallback to 0
            preferred_api = 0
            for api_idx in range(pa.get_host_api_count()):
                try:
                    api_info = pa.get_host_api_info_by_index(api_idx)
                    if "mme" in api_info.get("name", "").lower():
                        preferred_api = api_idx
                        break
                except Exception:
                    continue

            seen_norm_names = set()
            norm_indices = collections.defaultdict(list)
            candidates = []
            for i in range(pa.get_device_count()):
                try:
                    info = pa.get_device_info_by_index(i)
                    max_out = int(info.get("maxOutputChannels", 0))
                    is_loopback = bool(info.get("isLoopbackDevice", False))
                    if max_out <= 0 or is_loopback:
                        continue

                    name = info.get("name", f"Output {i}").strip()
                    name_lower = name.lower()
                    if any(mk in name_lower for mk in _MAPPER_KEYWORDS):
                        continue

                    host_api = int(info.get("hostApi", 0))
                    norm_name = normalize_device_name(name)
                    is_virt = is_virtual_device_name(name)
                    is_def = bool(default_name_norm and (norm_name == default_name_norm))

                    norm_indices[norm_name].append(i)
                    candidates.append({
                        "index": i,
                        "name": name,
                        "norm_name": norm_name,
                        "host_api": host_api,
                        "sample_rate": int(info.get("defaultSampleRate", SAMPLE_RATE)),
                        "channels": max_out,
                        "is_default": is_def,
                        "is_virtual": is_virt,
                    })
                except Exception:
                    continue

            # Sort so preferred_api (MME) comes first before deduplicating by normalized name
            candidates.sort(key=lambda c: (c["host_api"] != preferred_api, c["host_api"]))
            for c in candidates:
                key = c["norm_name"]
                if key in seen_norm_names:
                    continue
                seen_norm_names.add(key)
                devices.append({
                    "index": c["index"],
                    "name": c["name"],
                    "sample_rate": c["sample_rate"],
                    "channels": c["channels"],
                    "is_default": c["is_default"],
                    "is_virtual": c["is_virtual"],
                    "is_bluetooth": is_bluetooth_device_name(c["name"]),
                    "is_bt_hfp": is_bluetooth_hfp_name(c["name"]),
                    "alt_indices": norm_indices[key],
                })

            # Sort real default speakers/headphones first, deprioritizing BT Hands-Free (HFP) and virtual cables
            devices.sort(key=lambda d: (
                not d.get("is_default", False),
                d.get("is_virtual", False),
                d.get("is_bt_hfp", False),
                d.get("name", ""),
            ))
        finally:
            pa.terminate()
    except Exception as exc:
        logger.error("Error enumerating output devices: %s", exc)

    return devices


def _open_pyaudio_output_with_fallback(
    pa: "pyaudio.PyAudio",
    device_index: Optional[object],
    sample_rate: int,
    channels: int,
    frames_per_buffer: int,
) -> tuple:
    """
    Attempts to open a PyAudio output stream.
    Collects candidate device indices matching the target device name across host APIs.
    Tries format=paInt16 across candidate sample rates, then falls back to format=paFloat32.
    Returns: (stream, open_rate, dev_channels, use_float32)
    """
    candidate_indices = []
    if isinstance(device_index, int):
        candidate_indices.append(device_index)
        try:
            target_norm = normalize_device_name(pa.get_device_info_by_index(device_index).get("name", ""))
            for i in range(pa.get_device_count()):
                if i != device_index:
                    info = pa.get_device_info_by_index(i)
                    if int(info.get("maxOutputChannels", 0)) > 0 and not info.get("isLoopbackDevice", False):
                        if normalize_device_name(info.get("name", "")) == target_norm:
                            candidate_indices.append(i)
        except Exception:
            pass
    else:
        candidate_indices.append(None)

    for idx in candidate_indices:
        dev_def_rate = sample_rate
        dev_channels = channels
        try:
            info = pa.get_device_info_by_index(idx) if idx is not None else pa.get_default_output_device_info()
            dev_def_rate = int(info.get("defaultSampleRate", sample_rate))
            dev_channels = min(2, max(1, int(info.get("maxOutputChannels", channels))))
        except Exception:
            pass

        # 1. Try paInt16 at (sample_rate, dev_def_rate, 44100)
        for r in (sample_rate, dev_def_rate, 44100):
            try:
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=dev_channels,
                    rate=r,
                    output=True,
                    output_device_index=idx,
                    frames_per_buffer=frames_per_buffer,
                )
                logger.info("Opened PyAudio output device idx=%s rate=%d ch=%d (paInt16)", idx, r, dev_channels)
                return stream, r, dev_channels, False
            except Exception:
                continue

        # 2. Try paFloat32 fallback at (dev_def_rate, sample_rate, 44100)
        for r in (dev_def_rate, sample_rate, 44100):
            try:
                stream = pa.open(
                    format=pyaudio.paFloat32,
                    channels=dev_channels,
                    rate=r,
                    output=True,
                    output_device_index=idx,
                    frames_per_buffer=frames_per_buffer,
                )
                logger.info("Opened PyAudio output device idx=%s rate=%d ch=%d (paFloat32 fallback)", idx, r, dev_channels)
                return stream, r, dev_channels, True
            except Exception:
                continue

    return None, sample_rate, channels, False


def resample_pcm16_stereo(pcm_bytes: bytes, in_rate: int, out_rate: int) -> bytes:
    """Resample interleaved int16 stereo PCM from in_rate to out_rate cleanly."""
    if not pcm_bytes or in_rate <= 0 or out_rate <= 0 or in_rate == out_rate:
        return pcm_bytes
    samples = np.frombuffer(pcm_bytes, dtype=np.int16)
    if samples.size < 4:
        return pcm_bytes
    stereo = samples.reshape(-1, 2).astype(np.float32)
    in_frames = stereo.shape[0]
    out_frames = max(1, int(round(in_frames * float(out_rate) / float(in_rate))))
    x_old = np.linspace(0.0, 1.0, in_frames, endpoint=False)
    x_new = np.linspace(0.0, 1.0, out_frames, endpoint=False)
    ch0 = np.interp(x_new, x_old, stereo[:, 0])
    ch1 = np.interp(x_new, x_old, stereo[:, 1])
    out = np.column_stack((ch0, ch1)).clip(-32768.0, 32767.0).astype(np.int16)
    return out.tobytes()


class AudioReceiver:
    """
    Listens on UDP port 5004 for incoming audio streams (from Phone or Party Host),
    decodes PCM16 or Opus without dropping burst packets, and plays it with low latency
    to the selected PC audio output device.
    """

    def __init__(
        self,
        port: int = AUDIO_PORT,
        output_device_index: Optional[object] = None,
        target_buffer_ms: float = 30.0,
        auto_mode: bool = True,
        on_stats: Optional[Callable[[int], None]] = None,
        on_packet: Optional[Callable[[bytes, Tuple[str, int]], None]] = None,
    ):
        self._port = port
        self._device_index = output_device_index
        self._follow_default_output: bool = (output_device_index is None)
        self._last_win_endpoint_id: Optional[str] = None
        self._last_endpoint_check_time: float = 0.0
        self._target_buffer_ms = max(10.0, min(200.0, float(target_buffer_ms)))
        self._auto_mode: bool = bool(auto_mode)
        self._rx_eq_dsp = StereoFiveBandBiquadDSP(SAMPLE_RATE)
        self._on_stats = on_stats
        self._on_packet = on_packet

        self._sock: Optional[socket.socket] = None
        self._pa: Optional["pyaudio.PyAudio"] = None
        self._stream = None
        self._pacat_proc: Optional[subprocess.Popen] = None
        self._dev_rate = SAMPLE_RATE
        self._is_bluetooth_output: bool = False
        self._dev_channels = CHANNELS
        self._use_float32: bool = False
        self._resampler = None
        self._opus_decoder: Optional[OpusDecoder] = None

        self._running = False
        self._muted = False
        self._manual_mute = False
        self._rx_thread: Optional[threading.Thread] = None
        self._play_thread: Optional[threading.Thread] = None
        self._pcm_queue: collections.deque = collections.deque(maxlen=128)
        self._is_prebuffering = True
        self._has_played_audio = False
        self._last_rx_time = 0.0
        self._last_seq: Optional[int] = None
        self._expected_seq: Optional[int] = None
        self._reorder_map: Dict[int, Tuple[bytes, int]] = {}
        self._last_sender_ip: str = ""
        self._conceal_count: int = 0
        self._last_valid_frame = b"\x00" * 960
        self._last_channels = CHANNELS
        self._queue_event = threading.Event()
        self._lock = threading.Lock()
        self._volume_gain: float = 1.0
        self._pps_count = 0
        self._current_rx_pps = 0
        self._last_pps_time = 0.0
        self._rx_packets: int = 0
        self._lost_packets: int = 0
        self._late_packets: int = 0
        self._underruns: int = 0
        self._active_codec: int = CODEC_PCM16
        self.peak_level: float = 0.0
        self._frame_duration_ms: float = 5.0
        self._allowed_sender_ip: str = ""
        self._allowed_sender_ips: set = set()
        self._require_allowed_sender: bool = False

    def _update_frame_duration_ms(self, decoded_pcm: bytes, channels: int = 2) -> float:
        if not decoded_pcm:
            return self._frame_duration_ms
        bytes_per_frame = max(1, channels) * 2
        total_samples_per_ch = len(decoded_pcm) // bytes_per_frame
        if total_samples_per_ch > 0:
            duration_ms = (total_samples_per_ch * 1000.0) / float(SAMPLE_RATE)
            if 1.0 <= duration_ms <= 100.0:
                self._frame_duration_ms = duration_ms
        return self._frame_duration_ms

    def _effective_target_ms(self) -> float:
        target_ms = max(10.0, min(200.0, float(self._target_buffer_ms)))
        if getattr(self, "_auto_mode", True) and getattr(self, "_is_bluetooth_output", False):
            target_ms = max(60.0, min(180.0, target_ms))
        return target_ms

    def _compute_buffer_packet_bounds(self) -> Tuple[int, int]:
        frame_ms = max(1.0, getattr(self, "_frame_duration_ms", 5.0))
        target_ms = self._effective_target_ms()
        queue_cap = self._pcm_queue.maxlen or 128
        min_packets = max(2, min(queue_cap - 6, int(round(target_ms / frame_ms))))
        max_packets = max(min_packets + 4, min(queue_cap - 1, int(round((target_ms + 30.0) / frame_ms))))
        return min_packets, max_packets

    def set_auto_mode(self, enabled: bool) -> None:
        self._auto_mode = bool(enabled)

    def set_target_buffer_ms(self, target_ms: float) -> None:
        val = float(target_ms)
        self._target_buffer_ms = max(10.0, min(200.0, val)) if math.isfinite(val) else 30.0

    def set_eq_gains(self, enabled: bool, gains_db: List[float]) -> None:
        self._rx_eq_dsp.set_gains(gains_db, enabled=enabled)

    def set_volume_gain(self, gain: float) -> None:
        val = float(gain)
        self._volume_gain = max(0.0, min(2.0, val)) if math.isfinite(val) else 1.0

    def set_allowed_sender_ip(self, ip: str, require_match: bool = False) -> None:
        raw = (ip or "").strip()
        seen = set()
        ordered = []
        for token in raw.split(","):
            clean = token.strip()
            if clean and clean not in ("0.0.0.0", "255.255.255.255") and clean not in seen:
                seen.add(clean)
                ordered.append(clean)
        self._allowed_sender_ips = seen
        self._allowed_sender_ip = ",".join(ordered)
        self._require_allowed_sender = bool(require_match)

    def get_allowed_sender_ip(self) -> str:
        return self._allowed_sender_ip

    @property
    def is_running(self) -> bool:
        return self._running

    def set_muted(self, muted: bool, manual: bool = True) -> None:
        self._muted = bool(muted)
        if manual:
            self._manual_mute = bool(muted)
        if self._muted:
            self.peak_level = 0.0
            self._pcm_queue.clear()
            self._is_prebuffering = True
            self._has_played_audio = False
            self._rx_eq_dsp.reset()

    def _open_audio_sink(self) -> bool:
        """Open either PipeWire/PulseAudio sink via pacat or PyAudio stream."""
        if _IS_LINUX and (
            (isinstance(self._device_index, str) and self._device_index.startswith("pulse:"))
            or not _PYAUDIO_AVAILABLE
        ):
            if shutil.which("pacat"):
                cmd = [
                    "pacat", "--playback",
                    f"--rate={SAMPLE_RATE}", "--format=s16le",
                    f"--channels={CHANNELS}", "--latency-msec=10",
                ]
                if isinstance(self._device_index, str) and self._device_index.startswith("pulse:"):
                    sink = self._device_index.split("pulse:", 1)[1]
                    cmd.append(f"--device={sink}")
                self._pacat_proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0, env=clean_subprocess_env()
                )
                self._dev_rate = SAMPLE_RATE
                sink_name = self._device_index.split("pulse:", 1)[1] if (
                    isinstance(self._device_index, str) and self._device_index.startswith("pulse:")
                ) else ""
                self._is_bluetooth_output = is_bluetooth_device_name(sink_name)
                self._dev_channels = CHANNELS
                self._use_float32 = False
                return True

        if not _PYAUDIO_AVAILABLE:
            if sys.platform != "win32":
                logger.warning("PyAudio failed to load: %s", _PYAUDIO_IMPORT_ERROR or "No module named pyaudio")
            else:
                logger.warning("PyAudioWPatch is not installed — cannot play audio")
            return False

        if self._pa is None:
            self._pa = pyaudio.PyAudio()

        dev_idx = self._device_index if isinstance(self._device_index, int) else None
        dev_name = ""
        try:
            info = self._pa.get_device_info_by_index(dev_idx) if dev_idx is not None else self._pa.get_default_output_device_info()
            dev_name = info.get("name", "")
        except Exception:
            pass
        dev_idx, dev_name = _prefer_a2dp_over_hfp(self._pa, dev_idx, dev_name)
        is_bt = is_bluetooth_device_name(dev_name)
        frames_buf = max(1920, int(SAMPLE_RATE * 0.040)) if is_bt else max(480, int(SAMPLE_RATE * 0.020))
        stream, rate, ch, use_f32 = _open_pyaudio_output_with_fallback(
            self._pa, dev_idx, SAMPLE_RATE, CHANNELS, frames_buf
        )
        if stream is not None:
            self._is_bluetooth_output = is_bt
            self._stream = stream
            self._dev_rate = rate
            self._dev_channels = ch
            self._use_float32 = use_f32
            if sys.platform.startswith("win"):
                try:
                    from win_volume import get_default_output_device_id
                    self._last_win_endpoint_id = get_default_output_device_id()
                    self._last_endpoint_check_time = time.monotonic()
                except Exception:
                    pass
            if _SOXR_AVAILABLE and self._dev_rate != SAMPLE_RATE:
                try:
                    self._resampler = soxr.ResampleStream(
                        SAMPLE_RATE, self._dev_rate, self._dev_channels, dtype="float32", quality="HQ"
                    )
                except Exception:
                    self._resampler = None
            else:
                self._resampler = None
            return True
        return False

    def get_stats(self) -> Dict[str, float]:
        buf_ms = float(len(self._pcm_queue) * self._frame_duration_ms)
        total_pkts = self._rx_packets + self._lost_packets
        loss_pct = (self._lost_packets * 100.0 / total_pkts) if total_pkts > 0 else 0.0
        return {
            "buffer_ms": buf_ms,
            "target_ms": self._effective_target_ms(),
            "codec": "Opus" if self._active_codec == CODEC_OPUS else "PCM16",
            "rx_pps": self._current_rx_pps,
            "underruns": self._underruns,
            "lost_packets": self._lost_packets,
            "packet_loss_pct": loss_pct,
            "late_packets": self._late_packets,
            "rx_packets": self._rx_packets,
        }

    def _close_audio_sink(self) -> None:
        self._resampler = None
        if self._pacat_proc:
            proc = self._pacat_proc
            self._pacat_proc = None
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    logger.warning("pacat did not exit after terminate(); sending SIGKILL")
                    proc.kill()
                    proc.wait(timeout=1.0)
            except Exception:
                pass
        if self._stream:
            try:
                self._stream.stop_stream()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def set_output_device(self, device_index: Optional[object]) -> None:
        if self._device_index == device_index:
            return
        self._device_index = device_index
        self._follow_default_output = (device_index is None)
        if self._running:
            with self._lock:
                self._close_audio_sink()
                if self._pa is not None:
                    try:
                        self._pa.terminate()
                    except Exception:
                        pass
                    self._pa = None
                if not self._open_audio_sink():
                    logger.warning("Failed to open output device %s, falling back to default", device_index)
                    self._device_index = None
                    self._follow_default_output = True
                    self._open_audio_sink()

    def start(self) -> bool:
        if self._running:
            return True
        try:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 524288)
            self._sock.bind(("", self._port))
            self._sock.settimeout(0.20)

            with self._lock:
                if not self._open_audio_sink():
                    logger.warning("AudioReceiver could not open audio output device")
                    self._close_audio_sink()
                    if self._sock:
                        try:
                            self._sock.close()
                        except Exception:
                            pass
                        self._sock = None
                    self._running = False
                    return False

            self._opus_decoder = OpusDecoder(SAMPLE_RATE, CHANNELS)
            self._rx_eq_dsp.reset()
            self._running = True
            self._is_prebuffering = True
            self._has_played_audio = False
            self._last_rx_time = 0.0
            self._last_seq = None
            self._expected_seq = None
            self._reorder_map.clear()
            self._last_valid_frame = b"\x00" * 960
            self._pcm_queue.clear()
            self._pps_count = 0
            self._current_rx_pps = 0
            self._rx_packets = 0
            self._lost_packets = 0
            self._late_packets = 0
            self._underruns = 0
            self._active_codec = CODEC_PCM16
            self._last_pps_time = time.monotonic()
            self._rx_thread = threading.Thread(target=self._rx_loop, name="PhoneAudioRxSocket", daemon=True)
            self._play_thread = threading.Thread(target=self._play_loop, name="PhoneAudioRxPlay", daemon=True)
            self._rx_thread.start()
            self._play_thread.start()
            logger.info("AudioReceiver listening on UDP port %d", self._port)
            return True
        except Exception as exc:
            logger.error("Failed to start AudioReceiver: %s", exc)
            self.stop()
            return False

    def stop(self) -> None:
        self._running = False
        self._queue_event.set()
        if self._rx_thread and self._rx_thread is not threading.current_thread():
            self._rx_thread.join(timeout=1.0)
            self._rx_thread = None
        if self._play_thread and self._play_thread is not threading.current_thread():
            self._play_thread.join(timeout=1.0)
            self._play_thread = None
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        with self._lock:
            self._close_audio_sink()
            if self._pa:
                try:
                    self._pa.terminate()
                except Exception:
                    pass
                self._pa = None
        if self._opus_decoder:
            self._opus_decoder.destroy()
            self._opus_decoder = None
        self._pcm_queue.clear()
        self._reorder_map.clear()
        self._expected_seq = None
        self._last_seq = None
        self.peak_level = 0.0
        if self._on_stats:
            try:
                self._on_stats(0)
            except Exception:
                pass
        logger.info("AudioReceiver stopped")

    def _rx_loop(self) -> None:
        """Dedicated non-blocking UDP socket receiver so zero audio packets are dropped."""
        while self._running:
            try:
                data, addr = self._sock.recvfrom(4096)
                allowed_ips = self._allowed_sender_ips
                if allowed_ips:
                    if addr[0] not in allowed_ips:
                        continue
                elif self._require_allowed_sender:
                    continue
                if self._on_packet:
                    try:
                        self._on_packet(data, addr)
                    except Exception:
                        pass
                header = parse_header(data)
                if header:
                    seq = header["seq"]
                    sender_ip = addr[0]
                    now_rx = time.monotonic()
                    if (
                        sender_ip != self._last_sender_ip
                        or (now_rx - self._last_rx_time) > 2.5
                        or (self._expected_seq is not None and 30 < self._expected_seq < 0xFFFE0000 and seq < 15)
                    ):
                        self._last_seq = None
                        self._expected_seq = seq
                        self._reorder_map.clear()
                        self._has_played_audio = False
                    self._last_sender_ip = sender_ip

                    if self._expected_seq is None:
                        self._expected_seq = seq

                    diff = (seq - self._expected_seq) & 0xFFFFFFFF
                    if diff >= 0x80000000:
                        diff -= 0x100000000
                    if diff < 0 or seq in self._reorder_map:
                        self._late_packets += 1
                        continue

                    payload = data[12:]
                    codec = header["codec"]
                    channels = header["channels"]
                    self._active_codec = codec

                    decoded_pcm = None
                    out_channels = CHANNELS
                    if codec == CODEC_OPUS and self._opus_decoder and self._opus_decoder.available:
                        decoded_pcm = self._opus_decoder.decode(payload, frame_size=960)
                        out_channels = CHANNELS  # OpusDecoder is configured for 2-channel stereo output
                    elif codec == CODEC_PCM16:
                        decoded_pcm = payload
                        out_channels = 1 if channels == 1 else 2

                    if decoded_pcm:
                        frame_stride = 2 * out_channels
                        usable = (len(decoded_pcm) // frame_stride) * frame_stride
                        if usable <= 0:
                            continue
                        decoded_pcm = decoded_pcm[:usable]
                        self._pps_count += 1
                        self._rx_packets += 1
                        self._last_rx_time = time.monotonic()
                        if not self._manual_mute:
                            self._muted = False

                        def _enqueue_frame(pcm_bytes: bytes, ch: int) -> None:
                            if not self._muted:
                                pcm_arr = np.frombuffer(pcm_bytes, dtype="<i2")
                                if len(pcm_arr) > 0:
                                    self.peak_level = float(np.max(np.abs(pcm_arr))) / 32768.0
                                self._update_frame_duration_ms(pcm_bytes, ch)
                                self._pcm_queue.append((pcm_bytes, ch))
                                _, max_packets = self._compute_buffer_packet_bounds()
                                while len(self._pcm_queue) > max_packets:
                                    try:
                                        self._pcm_queue.popleft()
                                    except IndexError:
                                        break
                                self._queue_event.set()

                        if diff == 0:
                            self._last_seq = seq
                            _enqueue_frame(decoded_pcm, out_channels)
                            self._expected_seq = (self._expected_seq + 1) & 0xFFFFFFFF
                            while self._expected_seq in self._reorder_map:
                                r_pcm, r_ch = self._reorder_map.pop(self._expected_seq)
                                self._last_seq = self._expected_seq
                                _enqueue_frame(r_pcm, r_ch)
                                self._expected_seq = (self._expected_seq + 1) & 0xFFFFFFFF
                        elif diff <= 4:
                            self._reorder_map[seq] = (decoded_pcm, out_channels)
                            if len(self._reorder_map) >= 4:
                                # Advance past missing packet(s) to the earliest buffered sequence
                                def _seq_key(s: int) -> int:
                                    return (s - self._expected_seq) & 0xFFFFFFFF
                                earliest = min(self._reorder_map.keys(), key=_seq_key)
                                skipped = _seq_key(earliest)
                                if 0 < skipped < 1000:
                                    self._lost_packets += skipped
                                self._expected_seq = earliest
                                while self._expected_seq in self._reorder_map:
                                    r_pcm, r_ch = self._reorder_map.pop(self._expected_seq)
                                    self._last_seq = self._expected_seq
                                    _enqueue_frame(r_pcm, r_ch)
                                    self._expected_seq = (self._expected_seq + 1) & 0xFFFFFFFF
                        else:
                            # Large forward jump (> 4 packets): flush any buffered packets, count loss, and resync
                            if self._reorder_map:
                                def _seq_key_jump(s: int) -> int:
                                    return (s - self._expected_seq) & 0xFFFFFFFF
                                for buffered_seq in sorted(self._reorder_map.keys(), key=_seq_key_jump):
                                    b_pcm, b_ch = self._reorder_map.pop(buffered_seq)
                                    gap = (buffered_seq - self._expected_seq) & 0xFFFFFFFF
                                    if 0 < gap < 1000:
                                        self._lost_packets += gap
                                    self._last_seq = buffered_seq
                                    _enqueue_frame(b_pcm, b_ch)
                                    self._expected_seq = (buffered_seq + 1) & 0xFFFFFFFF
                            fwd_gap = (seq - self._expected_seq) & 0xFFFFFFFF
                            if 0 < fwd_gap < 1000:
                                self._lost_packets += fwd_gap
                            self._last_seq = seq
                            _enqueue_frame(decoded_pcm, out_channels)
                            self._expected_seq = (seq + 1) & 0xFFFFFFFF
            except socket.timeout:
                self.peak_level = 0.0
            except Exception as exc:
                if self._running:
                    logger.debug("AudioReceiver rx error: %s", exc)

            now = time.monotonic()
            if (now - self._last_pps_time) >= 1.0:
                elapsed = now - self._last_pps_time
                pps = int(round(self._pps_count / elapsed))
                self._current_rx_pps = pps
                if self._on_stats:
                    try:
                        self._on_stats(pps)
                    except Exception:
                        pass
                self._pps_count = 0
                self._last_pps_time = now

    def _render_and_write(self, pcm_data: bytes, channels: int) -> None:
        try:
            in_ch = channels if channels in (1, 2) else 2
            usable = (len(pcm_data) // (2 * in_ch)) * (2 * in_ch)
            if usable == 0:
                return
            pcm_data = pcm_data[:usable]

            # Run EQ and volume gain outside self._lock so set_output_device() is never blocked by DSP
            pcm_data = self._rx_eq_dsp.process_pcm16(pcm_data, in_ch)
            gain = self._volume_gain
            if abs(gain - 1.0) > 0.01:
                norm = (np.frombuffer(pcm_data, dtype="<i2").astype(np.float32) * gain) / 32767.0
                if gain > 1.0:
                    knee = 0.85
                    norm = np.where(norm > knee, knee + (1.0 - knee) * np.tanh((norm - knee) / (1.0 - knee)), norm)
                    norm = np.where(norm < -knee, -knee - (1.0 - knee) * np.tanh((-norm - knee) / (1.0 - knee)), norm)
                else:
                    norm = np.clip(norm, -1.0, 1.0)
                pcm_data = np.rint(norm * 32767.0).astype("<i2").tobytes()

            with self._lock:
                out_pcm = pcm_data
                if self._dev_rate != SAMPLE_RATE or self._dev_channels != in_ch:
                    pcm_arr = np.frombuffer(pcm_data, dtype="<i2")
                    pcm_2d = pcm_arr.reshape(-1, in_ch)
                    if self._dev_channels == 1 and in_ch == 2:
                        pcm_2d = pcm_2d.mean(axis=1, keepdims=True).astype(np.int16)
                    elif self._dev_channels == 2 and in_ch == 1:
                        pcm_2d = np.repeat(pcm_2d, 2, axis=1)

                    if self._dev_rate != SAMPLE_RATE:
                        if _SOXR_AVAILABLE:
                            if self._resampler is not None:
                                try:
                                    resampled = self._resampler.resample_chunk(pcm_2d.astype(np.float32), last=False)
                                    out_pcm = np.clip(resampled, -32768, 32767).astype("<i2").tobytes()
                                except Exception:
                                    resampled = soxr.resample(
                                        pcm_2d.astype(np.float32), SAMPLE_RATE, self._dev_rate, quality="HQ"
                                    )
                                    out_pcm = np.clip(resampled, -32768, 32767).astype("<i2").tobytes()
                            else:
                                resampled = soxr.resample(
                                    pcm_2d.astype(np.float32), SAMPLE_RATE, self._dev_rate, quality="HQ"
                                )
                                out_pcm = np.clip(resampled, -32768, 32767).astype("<i2").tobytes()
                        else:
                            in_len = len(pcm_2d)
                            out_len = int(round(in_len * self._dev_rate / SAMPLE_RATE))
                            x_old = np.arange(in_len, dtype=np.float32) / max(1, in_len)
                            x_new = np.arange(out_len, dtype=np.float32) / max(1, out_len)
                            resampled = np.zeros((out_len, self._dev_channels), dtype=np.float32)
                            for c in range(self._dev_channels):
                                resampled[:, c] = np.interp(x_new, x_old, pcm_2d[:, c])
                            out_pcm = np.clip(resampled, -32768, 32767).astype("<i2").tobytes()
                    else:
                        out_pcm = pcm_2d.astype("<i2").tobytes()

                if self._use_float32:
                    out_write = (np.frombuffer(out_pcm, dtype="<i2").astype(np.float32) / 32768.0).tobytes()
                else:
                    out_write = out_pcm

                if self._pacat_proc and self._pacat_proc.stdin:
                    self._pacat_proc.stdin.write(out_pcm)
                elif self._stream:
                    self._stream.write(out_write)
        except Exception as exc:
            if self._running:
                logger.warning("AudioReceiver output write error (%s) — attempting stream reopen", exc)
                try:
                    with self._lock:
                        self._close_audio_sink()
                        if self._pa is not None:
                            try:
                                self._pa.terminate()
                            except Exception:
                                pass
                            self._pa = None
                        if not self._open_audio_sink():
                            self._device_index = None
                            self._follow_default_output = True
                            self._open_audio_sink()
                except Exception as reopen_exc:
                    logger.debug("AudioReceiver reopen failed: %s", reopen_exc)

    def _play_loop(self) -> None:
        """Dedicated audio playback thread consuming decoded audio frames smoothly."""
        while self._running:
            try:
                now_ep = time.monotonic()
                if (
                    sys.platform.startswith("win")
                    and self._follow_default_output
                    and (now_ep - self._last_endpoint_check_time) >= 1.5
                ):
                    self._last_endpoint_check_time = now_ep
                    try:
                        from win_volume import get_default_output_device_id
                        new_ep_id = get_default_output_device_id()
                        if (
                            new_ep_id is not None
                            and self._last_win_endpoint_id is not None
                            and new_ep_id != self._last_win_endpoint_id
                        ):
                            logger.info("Default Windows output endpoint changed — reopening AudioReceiver sink")
                            with self._lock:
                                self._close_audio_sink()
                                if self._pa is not None:
                                    try:
                                        self._pa.terminate()
                                    except Exception:
                                        pass
                                    self._pa = None
                                self._open_audio_sink()
                            while len(self._pcm_queue) > 4:
                                try:
                                    self._pcm_queue.popleft()
                                except IndexError:
                                    break
                            self._is_prebuffering = True
                            self._has_played_audio = False
                            continue
                    except Exception:
                        pass

                min_packets, max_packets = self._compute_buffer_packet_bounds()
                if self._is_prebuffering:
                    self._queue_event.clear()
                    if self._has_played_audio and (time.monotonic() - self._last_rx_time) <= 2.5:
                        resume_cap_pkts = max(2, int(round(60.0 / max(1.0, self._frame_duration_ms))))
                        needed_packets = min(min_packets, resume_cap_pkts)
                    else:
                        needed_packets = min_packets
                    if len(self._pcm_queue) < needed_packets:
                        self._queue_event.wait(timeout=0.02)
                        continue
                    self._is_prebuffering = False
                    self._has_played_audio = True

                if self._pcm_queue:
                    self._conceal_count = 0
                    while len(self._pcm_queue) > max_packets:
                        try:
                            self._pcm_queue.popleft()
                        except IndexError:
                            break

                    try:
                        decoded_pcm, channels = self._pcm_queue.popleft()
                    except IndexError:
                        continue

                    if self._muted or not decoded_pcm:
                        continue

                    self._update_frame_duration_ms(decoded_pcm, channels)
                    self._last_valid_frame = decoded_pcm
                    self._last_channels = channels

                    # Coalesce up to 4 frames (~20ms) of 5ms audio on Bluetooth for smoother BT driver writes
                    if self._is_bluetooth_output and self._frame_duration_ms <= 6.0 and self._pcm_queue:
                        chunks = [decoded_pcm]
                        while len(chunks) < 4 and self._pcm_queue:
                            next_pcm, next_ch = self._pcm_queue[0]
                            if next_ch != channels or not next_pcm:
                                break
                            self._pcm_queue.popleft()
                            chunks.append(next_pcm)
                            self._last_valid_frame = next_pcm
                        if len(chunks) > 1:
                            decoded_pcm = b"".join(chunks)

                    self._render_and_write(decoded_pcm, channels)
                else:
                    now = time.monotonic()
                    max_conceal = 6 if self._is_bluetooth_output else 4
                    if (now - self._last_rx_time) < 0.060 and self._conceal_count < max_conceal and not self._muted:
                        if self._conceal_count == 0:
                            self._underruns += 1
                        self._conceal_count += 1
                        ch_cnt = getattr(self, "_last_channels", CHANNELS)
                        src = np.frombuffer(self._last_valid_frame, dtype="<i2").reshape(-1, ch_cnt).astype(np.float32)
                        n_fr = src.shape[0]
                        if n_fr > 0:
                            start_g = 0.65 ** (self._conceal_count - 1)
                            end_g = 0.0 if self._conceal_count >= max_conceal else (0.65 ** self._conceal_count)
                            ramp = np.linspace(start_g, end_g, n_fr, dtype=np.float32)[:, None]
                            pass_src = src[::-1] if (self._conceal_count % 2 == 1) else src
                            concealed = np.clip(np.rint(pass_src * ramp), -32768, 32767).astype("<i2").tobytes()
                            self._render_and_write(concealed, ch_cnt)
                        if self._stream is None and self._pacat_proc is None:
                            time.sleep(0.005)
                    else:
                        self._is_prebuffering = True
                        self._queue_event.clear()
                        if not self._pcm_queue:
                            self._queue_event.wait(timeout=0.02)
            except Exception as exc:
                logger.debug("AudioReceiver play error: %s", exc)
