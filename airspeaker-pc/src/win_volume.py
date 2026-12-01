"""
win_volume.py — Cached, zero-leak two-way synchronization with the Windows Taskbar Sound Bar
(via ctypes CoreAudio IAudioEndpointVolume COM interface) and Linux pactl/wpctl.
"""

import ctypes
from ctypes import POINTER, Structure, byref, c_float, c_int, c_uint, c_void_p

try:
    from ctypes import HRESULT
except ImportError:
    from ctypes import c_long as HRESULT
import logging
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional, Tuple

from config import clean_subprocess_env

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform.startswith("win")
_IS_LINUX = sys.platform.startswith("linux")
_IS_MAC = (sys.platform == "darwin")


class GUID(Structure):
    _fields_ = [
        ("Data1", c_uint),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    def __init__(self, l, w1, w2, b1, b2, b3, b4, b5, b6, b7, b8):
        super().__init__()
        self.Data1 = l
        self.Data2 = w1
        self.Data3 = w2
        self.Data4[:] = (b1, b2, b3, b4, b5, b6, b7, b8)


CLSID_MMDeviceEnumerator = GUID(
    0xBCDE0395, 0xE52F, 0x467C, 0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E
)
IID_IMMDeviceEnumerator = GUID(
    0xA95664D2, 0x9614, 0x4F35, 0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6
)
IID_IAudioEndpointVolume = GUID(
    0x5CDF2C82, 0x841E, 0x4546, 0x97, 0x22, 0x0C, 0xF7, 0x40, 0x78, 0x22, 0x9A
)

_COM_LOCK = threading.RLock()
_CACHED_ENUM: Optional[c_void_p] = None
_CACHED_DEV: Optional[c_void_p] = None
_CACHED_EP_VOL: Optional[c_void_p] = None
_LAST_ENDPOINT_CHECK: float = 0.0


def _release_com_ptrs(*ptrs: Optional[c_void_p]) -> None:
    for p in ptrs:
        if p and p.value:
            try:
                vt = ctypes.cast(p, POINTER(POINTER(c_void_p))).contents
                rel = ctypes.WINFUNCTYPE(c_uint, c_void_p)(vt[2])
                rel(p)
            except Exception:
                pass


def _reset_cached_endpoint_unlocked() -> None:
    global _CACHED_ENUM, _CACHED_DEV, _CACHED_EP_VOL
    _release_com_ptrs(_CACHED_EP_VOL, _CACHED_DEV, _CACHED_ENUM)
    _CACHED_EP_VOL = None
    _CACHED_DEV = None
    _CACHED_ENUM = None


def _reset_cached_endpoint() -> None:
    with _COM_LOCK:
        _reset_cached_endpoint_unlocked()


def _get_cached_endpoint_volume() -> Optional[c_void_p]:
    """Return cached IAudioEndpointVolume pointer, re-initializing every 3s in case user switched output device."""
    global _CACHED_ENUM, _CACHED_DEV, _CACHED_EP_VOL, _LAST_ENDPOINT_CHECK
    if not _IS_WIN:
        return None

    import time
    now = time.monotonic()
    if _CACHED_EP_VOL and _CACHED_EP_VOL.value and (now - _LAST_ENDPOINT_CHECK) < 3.0:
        return _CACHED_EP_VOL

    _reset_cached_endpoint_unlocked()
    _LAST_ENDPOINT_CHECK = now

    try:
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx.argtypes = [c_void_p, c_uint]
        ole32.CoInitializeEx.restype = HRESULT
        ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED

        ole32.CoCreateInstance.argtypes = [
            POINTER(GUID), c_void_p, c_uint, POINTER(GUID), POINTER(c_void_p)
        ]
        ole32.CoCreateInstance.restype = HRESULT

        enumerator = c_void_p()
        hr = ole32.CoCreateInstance(
            byref(CLSID_MMDeviceEnumerator),
            None,
            7,  # CLSCTX_ALL
            byref(IID_IMMDeviceEnumerator),
            byref(enumerator),
        )
        if hr != 0 or not enumerator.value:
            return None

        enum_vtable = ctypes.cast(enumerator, POINTER(POINTER(c_void_p))).contents
        get_default_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_int, c_int, POINTER(c_void_p))(enum_vtable[4])
        device = c_void_p()
        hr = get_default_fn(enumerator, 0, 0, byref(device))
        if hr != 0 or not device.value:
            _release_com_ptrs(enumerator)
            return None

        dev_vtable = ctypes.cast(device, POINTER(POINTER(c_void_p))).contents
        activate_fn = ctypes.WINFUNCTYPE(
            HRESULT, c_void_p, POINTER(GUID), c_uint, c_void_p, POINTER(c_void_p)
        )(dev_vtable[3])
        ep_vol = c_void_p()
        hr = activate_fn(device, byref(IID_IAudioEndpointVolume), 7, None, byref(ep_vol))
        if hr != 0 or not ep_vol.value:
            _release_com_ptrs(device, enumerator)
            return None

        _CACHED_ENUM = enumerator
        _CACHED_DEV = device
        _CACHED_EP_VOL = ep_vol
        return _CACHED_EP_VOL
    except Exception:
        _reset_cached_endpoint_unlocked()
        return None


def get_system_volume_and_mute() -> Optional[Tuple[float, bool]]:
    """
    Read the OS master volume scalar (0.0 to 1.0) and mute state (bool)
    from the Windows Sound Bar or Linux PipeWire/PulseAudio default sink.
    """
    if _IS_WIN:
        with _COM_LOCK:
            ep_p = _get_cached_endpoint_volume()
            if not ep_p:
                return None
            try:
                vt = ctypes.cast(ep_p, POINTER(POINTER(c_void_p))).contents
                get_vol_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(c_float))(vt[9])
                get_mute_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(c_int))(vt[15])

                vol = c_float(1.0)
                muted = c_int(0)
                hr1 = get_vol_fn(ep_p, byref(vol))
                hr2 = get_mute_fn(ep_p, byref(muted))
                if hr1 == 0 and hr2 == 0:
                    return float(vol.value), bool(muted.value)
                _reset_cached_endpoint_unlocked()
                return None
            except Exception:
                _reset_cached_endpoint_unlocked()
                return None

    if _IS_LINUX and shutil.which("pactl"):
        try:
            res_v = subprocess.run(
                ["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                capture_output=True, text=True, timeout=1, env=clean_subprocess_env()
            )
            res_m = subprocess.run(
                ["pactl", "get-sink-mute", "@DEFAULT_SINK@"],
                capture_output=True, text=True, timeout=1, env=clean_subprocess_env()
            )
            m = re.search(r"(\d+)%", res_v.stdout)
            vol = (int(m.group(1)) / 100.0) if m else 1.0
            muted = "yes" in res_m.stdout.lower()
            return min(2.0, max(0.0, vol)), muted
        except Exception:
            pass

    if _IS_LINUX and shutil.which("wpctl"):
        try:
            res = subprocess.run(
                ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"],
                capture_output=True, text=True, timeout=2, env=clean_subprocess_env()
            )
            if res.returncode == 0 and res.stdout:
                m = re.search(r"([0-9.]+)", res.stdout)
                vol = float(m.group(1)) if m else 1.0
                muted = "MUTED" in res.stdout.upper()
                return max(0.0, min(2.0, vol)), muted
        except Exception:
            return None

    if _IS_MAC and shutil.which("osascript"):
        try:
            res = subprocess.run(
                ["osascript", "-e", "get {output volume of (get volume settings), output muted of (get volume settings)}"],
                capture_output=True, text=True, timeout=1
            )
            if res.returncode == 0 and "," in res.stdout:
                parts = [p.strip() for p in res.stdout.strip().split(",")]
                vol = float(parts[0]) / 100.0 if parts[0].isdigit() else 1.0
                muted = (parts[1].lower() == "true")
                return min(2.0, max(0.0, vol)), muted
        except Exception:
            return None

    return None


def set_system_volume_and_mute(volume_scalar: float, muted: Optional[bool] = None) -> bool:
    """
    Set the OS master volume (0.0 to 1.0 on Windows, 0% to 200% on Linux) and mute state.
    """
    if _IS_WIN:
        with _COM_LOCK:
            ep_p = _get_cached_endpoint_volume()
            if not ep_p:
                return False
            try:
                vt = ctypes.cast(ep_p, POINTER(POINTER(c_void_p))).contents
                set_vol_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_float, c_void_p)(vt[7])
                set_mute_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_int, c_void_p)(vt[14])

                clamped = max(0.0, min(1.0, float(volume_scalar)))
                hr = set_vol_fn(ep_p, c_float(clamped), None)
                if muted is not None:
                    set_mute_fn(ep_p, c_int(1 if muted else 0), None)
                if hr != 0:
                    _reset_cached_endpoint_unlocked()
                    return False
                return True
            except Exception:
                _reset_cached_endpoint_unlocked()
                return False

    if _IS_LINUX and shutil.which("pactl"):
        try:
            pct = int(round(max(0.0, min(2.0, float(volume_scalar))) * 100))
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"], timeout=1, env=clean_subprocess_env())
            if muted is not None:
                subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0"], timeout=1, env=clean_subprocess_env())
            return True
        except Exception:
            pass

    if _IS_LINUX and shutil.which("wpctl"):
        try:
            if volume_scalar is not None:
                pct = f"{int(round(max(0.0, min(2.0, float(volume_scalar))) * 100))}%"
                subprocess.run(
                    ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", pct],
                    capture_output=True, timeout=2, env=clean_subprocess_env()
                )
            if muted is not None:
                subprocess.run(
                    ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0"],
                    capture_output=True, timeout=2, env=clean_subprocess_env()
                )
            return True
        except Exception:
            return False

    if _IS_MAC and shutil.which("osascript"):
        try:
            pct = int(round(max(0.0, min(1.0, float(volume_scalar))) * 100))
            script = f"set volume output volume {pct}"
            if muted is not None:
                mute_str = "true" if muted else "false"
                script += f" output muted {mute_str}"
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=1)
            return True
        except Exception:
            return False

    return False


def get_default_output_device_id() -> Optional[str]:
    """Return the Windows default render endpoint ID string without touching PortAudio (thread-safe)."""
    if not _IS_WIN:
        return None
    enumerator = c_void_p()
    device = c_void_p()
    pwsz_id = c_void_p()
    try:
        ole32 = ctypes.windll.ole32
        ole32.CoInitializeEx.argtypes = [c_void_p, c_uint]
        ole32.CoInitializeEx.restype = HRESULT
        ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED

        ole32.CoCreateInstance.argtypes = [
            POINTER(GUID), c_void_p, c_uint, POINTER(GUID), POINTER(c_void_p)
        ]
        ole32.CoCreateInstance.restype = HRESULT
        hr = ole32.CoCreateInstance(
            byref(CLSID_MMDeviceEnumerator),
            None,
            7,
            byref(IID_IMMDeviceEnumerator),
            byref(enumerator),
        )
        if hr != 0 or not enumerator.value:
            return None

        enum_vt = ctypes.cast(enumerator, POINTER(POINTER(c_void_p))).contents
        get_default_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_int, c_int, POINTER(c_void_p))(enum_vt[4])
        hr = get_default_fn(enumerator, 0, 0, byref(device))
        if hr != 0 or not device.value:
            return None

        dev_vt = ctypes.cast(device, POINTER(POINTER(c_void_p))).contents
        get_id_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(c_void_p))(dev_vt[5])
        hr = get_id_fn(device, byref(pwsz_id))
        if hr != 0 or not pwsz_id.value:
            return None

        return ctypes.wstring_at(pwsz_id.value)
    except Exception:
        return None
    finally:
        if pwsz_id and pwsz_id.value:
            try:
                ctypes.windll.ole32.CoTaskMemFree.argtypes = [c_void_p]
                ctypes.windll.ole32.CoTaskMemFree(pwsz_id)
            except Exception:
                pass
        _release_com_ptrs(device, enumerator)


class _PROPERTYKEY(Structure):
    _fields_ = [
        ("fmtid", GUID),
        ("pid", c_uint),
    ]


class _PROPVARIANT(Structure):
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("wReserved1", ctypes.c_ushort),
        ("wReserved2", ctypes.c_ushort),
        ("wReserved3", ctypes.c_ushort),
        ("pwszVal", c_void_p),
        ("pad", c_void_p),
    ]


PKEY_Device_FriendlyName = _PROPERTYKEY(
    GUID(0xA45C254E, 0xDF1C, 0x4EFD, 0x80, 0x20, 0x67, 0xD1, 0x46, 0xA8, 0x50, 0xE0),
    14,
)

CLSID_CPolicyConfigClient = GUID(
    0x870AF99C, 0x171D, 0x4F9E, 0xAF, 0x0D, 0xE6, 0x3D, 0xF4, 0x0C, 0x2B, 0xC9
)
IID_IPolicyConfig = GUID(
    0xF8679F50, 0x850A, 0x41CF, 0x9C, 0x72, 0x43, 0x0F, 0x29, 0x02, 0x90, 0xC8
)
IID_IPolicyConfigVista = GUID(
    0x568B9108, 0x44BF, 0x40B4, 0x90, 0x06, 0x86, 0xAF, 0xE5, 0xB5, 0xA6, 0x20
)


def list_windows_render_endpoints() -> List[Dict[str, Any]]:
    """
    Enumerate active Windows CoreAudio render endpoints via IMMDeviceEnumerator.
    Returns list of dicts: [{"id": str, "name": str, "is_default": bool}].
    """
    if not _IS_WIN:
        return []

    default_id = get_default_output_device_id() or ""
    ole32 = ctypes.windll.ole32
    enumerator = c_void_p()
    collection = c_void_p()
    results: List[Dict[str, Any]] = []
    co_inited = False

    try:
        ole32.CoInitializeEx.argtypes = [c_void_p, c_uint]
        ole32.CoInitializeEx.restype = HRESULT
        co_hr = ole32.CoInitializeEx(None, 2)
        co_inited = co_hr in (0, 1)

        ole32.CoCreateInstance.argtypes = [
            POINTER(GUID), c_void_p, c_uint, POINTER(GUID), POINTER(c_void_p)
        ]
        ole32.CoCreateInstance.restype = HRESULT

        hr = ole32.CoCreateInstance(
            byref(CLSID_MMDeviceEnumerator),
            None,
            1,
            byref(IID_IMMDeviceEnumerator),
            byref(enumerator),
        )
        if hr != 0 or not enumerator.value:
            return []

        enum_vt = ctypes.cast(enumerator, POINTER(POINTER(c_void_p))).contents
        enum_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_int, c_uint, POINTER(c_void_p))(enum_vt[3])
        hr = enum_fn(enumerator, 0, 1, byref(collection))  # eRender=0, DEVICE_STATE_ACTIVE=1
        if hr != 0 or not collection.value:
            return []

        coll_vt = ctypes.cast(collection, POINTER(POINTER(c_void_p))).contents
        get_count_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(c_uint))(coll_vt[3])
        item_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_uint, POINTER(c_void_p))(coll_vt[4])

        count = c_uint(0)
        if get_count_fn(collection, byref(count)) != 0:
            return []

        ole32.CoTaskMemFree.argtypes = [c_void_p]
        ole32.PropVariantClear.argtypes = [POINTER(_PROPVARIANT)]

        for idx in range(count.value):
            dev = c_void_p()
            prop_store = c_void_p()
            pwsz_id = c_void_p()
            pv = _PROPVARIANT()
            try:
                if item_fn(collection, idx, byref(dev)) != 0 or not dev.value:
                    continue
                dev_vt = ctypes.cast(dev, POINTER(POINTER(c_void_p))).contents
                get_id_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, POINTER(c_void_p))(dev_vt[5])
                if get_id_fn(dev, byref(pwsz_id)) != 0 or not pwsz_id.value:
                    continue
                ep_id = ctypes.wstring_at(pwsz_id.value)

                open_props_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, c_uint, POINTER(c_void_p))(dev_vt[4])
                ep_name = ep_id
                if open_props_fn(dev, 0, byref(prop_store)) == 0 and prop_store.value:
                    ps_vt = ctypes.cast(prop_store, POINTER(POINTER(c_void_p))).contents
                    get_val_fn = ctypes.WINFUNCTYPE(
                        HRESULT, c_void_p, POINTER(_PROPERTYKEY), POINTER(_PROPVARIANT)
                    )(ps_vt[5])
                    if get_val_fn(prop_store, byref(PKEY_Device_FriendlyName), byref(pv)) == 0:
                        if pv.vt == 31 and pv.pwszVal:  # VT_LPWSTR
                            ep_name = ctypes.wstring_at(pv.pwszVal)

                results.append({
                    "id": ep_id,
                    "name": ep_name,
                    "is_default": (ep_id == default_id),
                })
            except Exception:
                continue
            finally:
                try:
                    ole32.PropVariantClear(byref(pv))
                except Exception:
                    pass
                if pwsz_id and pwsz_id.value:
                    try:
                        ole32.CoTaskMemFree(pwsz_id)
                    except Exception:
                        pass
                _release_com_ptrs(prop_store, dev)
        return results
    except Exception as exc:
        logger.debug("list_windows_render_endpoints failed: %s", exc)
        return []
    finally:
        _release_com_ptrs(collection, enumerator)
        if co_inited:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def set_default_output_device(device_id: str) -> bool:
    """
    Switch Windows default playback device using COM IPolicyConfig::SetDefaultEndpoint
    for eConsole (0), eMultimedia (1), and eCommunications (2).
    """
    if not _IS_WIN or not device_id:
        return False

    ole32 = ctypes.windll.ole32
    policy_cfg = c_void_p()
    co_inited = False
    try:
        ole32.CoInitializeEx.argtypes = [c_void_p, c_uint]
        ole32.CoInitializeEx.restype = HRESULT
        co_hr = ole32.CoInitializeEx(None, 2)
        co_inited = co_hr in (0, 1)

        ole32.CoCreateInstance.argtypes = [
            POINTER(GUID), c_void_p, c_uint, POINTER(GUID), POINTER(c_void_p)
        ]
        ole32.CoCreateInstance.restype = HRESULT

        hr = ole32.CoCreateInstance(
            byref(CLSID_CPolicyConfigClient),
            None,
            1,
            byref(IID_IPolicyConfig),
            byref(policy_cfg),
        )
        if hr != 0 or not policy_cfg.value:
            hr = ole32.CoCreateInstance(
                byref(CLSID_CPolicyConfigClient),
                None,
                1,
                byref(IID_IPolicyConfigVista),
                byref(policy_cfg),
            )
        if hr != 0 or not policy_cfg.value:
            logger.warning("Could not instantiate IPolicyConfig (hr=0x%08X)", hr & 0xFFFFFFFF)
            return False

        vt = ctypes.cast(policy_cfg, POINTER(POINTER(c_void_p))).contents
        set_default_fn = ctypes.WINFUNCTYPE(HRESULT, c_void_p, ctypes.c_wchar_p, c_int)(vt[13])

        ok_any = False
        for role in (0, 1, 2):  # eConsole, eMultimedia, eCommunications
            if set_default_fn(policy_cfg, device_id, role) == 0:
                ok_any = True

        if ok_any:
            _reset_cached_endpoint()
        return ok_any
    except Exception as exc:
        logger.warning("set_default_output_device failed: %s", exc)
        return False
    finally:
        _release_com_ptrs(policy_cfg)
        if co_inited:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def _fourcc(code: str) -> int:
    return (ord(code[0]) << 24) | (ord(code[1]) << 16) | (ord(code[2]) << 8) | ord(code[3])


class _AudioObjectPropertyAddress(Structure):
    _fields_ = [
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    ]


_CA_LIB = None
_CF_LIB = None


def _load_macos_audio_libs():
    global _CA_LIB, _CF_LIB
    if not _IS_MAC:
        return None, None
    if _CA_LIB is not None and _CF_LIB is not None:
        return _CA_LIB, _CF_LIB
    try:
        ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

        addr_ptr = POINTER(_AudioObjectPropertyAddress)
        u32 = ctypes.c_uint32
        u32_ptr = POINTER(u32)

        ca.AudioObjectGetPropertyDataSize.argtypes = [u32, addr_ptr, u32, c_void_p, u32_ptr]
        ca.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32

        ca.AudioObjectGetPropertyData.argtypes = [u32, addr_ptr, u32, c_void_p, u32_ptr, c_void_p]
        ca.AudioObjectGetPropertyData.restype = ctypes.c_int32

        ca.AudioObjectSetPropertyData.argtypes = [u32, addr_ptr, u32, c_void_p, u32, c_void_p]
        ca.AudioObjectSetPropertyData.restype = ctypes.c_int32

        cf.CFStringGetCString.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_long, u32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [c_void_p]
        cf.CFRelease.restype = None

        _CA_LIB, _CF_LIB = ca, cf
        return ca, cf
    except Exception as exc:
        logger.debug("Could not load macOS CoreAudio/CoreFoundation frameworks: %s", exc)
        return None, None


def _cfstring_to_str(cf, cf_ref: c_void_p) -> str:
    if not cf_ref or not cf_ref.value:
        return ""
    try:
        buf = ctypes.create_string_buffer(512)
        ok = cf.CFStringGetCString(cf_ref, buf, 512, 0x08000100)  # kCFStringEncodingUTF8
        return buf.value.decode("utf-8", errors="replace") if ok else ""
    finally:
        try:
            cf.CFRelease(cf_ref)
        except Exception:
            pass


def _macos_get_device_cfstring(ca, cf, dev_id: int, selector: int) -> str:
    addr = _AudioObjectPropertyAddress(selector, _fourcc("glob"), 0)
    cf_ref = c_void_p()
    size = ctypes.c_uint32(ctypes.sizeof(c_void_p))
    if ca.AudioObjectGetPropertyData(dev_id, byref(addr), 0, None, byref(size), byref(cf_ref)) == 0:
        return _cfstring_to_str(cf, cf_ref)
    return ""


def _macos_get_default_output_device_id() -> Optional[int]:
    ca, _ = _load_macos_audio_libs()
    if not ca:
        return None
    addr = _AudioObjectPropertyAddress(_fourcc("dOut"), _fourcc("glob"), 0)
    dev_id = ctypes.c_uint32(0)
    size = ctypes.c_uint32(ctypes.sizeof(dev_id))
    if ca.AudioObjectGetPropertyData(1, byref(addr), 0, None, byref(size), byref(dev_id)) == 0 and dev_id.value:
        return int(dev_id.value)
    return None


def list_macos_output_devices() -> List[Dict[str, Any]]:
    """
    Enumerate active macOS CoreAudio output devices natively via CoreAudio.framework.
    Returns list of dicts: [{"id": int, "uid": str, "name": str, "is_default": bool}].
    """
    if not _IS_MAC:
        return []
    ca, cf = _load_macos_audio_libs()
    if not ca or not cf:
        return []

    default_id = _macos_get_default_output_device_id()
    addr_devs = _AudioObjectPropertyAddress(_fourcc("dev#"), _fourcc("glob"), 0)
    data_size = ctypes.c_uint32(0)
    if ca.AudioObjectGetPropertyDataSize(1, byref(addr_devs), 0, None, byref(data_size)) != 0 or data_size.value == 0:
        return []

    count = data_size.value // ctypes.sizeof(ctypes.c_uint32)
    dev_ids = (ctypes.c_uint32 * count)()
    if ca.AudioObjectGetPropertyData(1, byref(addr_devs), 0, None, byref(data_size), byref(dev_ids)) != 0:
        return []

    results: List[Dict[str, Any]] = []
    addr_streams = _AudioObjectPropertyAddress(_fourcc("stm#"), _fourcc("outp"), 0)
    for i in range(count):
        did = int(dev_ids[i])
        stream_size = ctypes.c_uint32(0)
        if ca.AudioObjectGetPropertyDataSize(did, byref(addr_streams), 0, None, byref(stream_size)) != 0 or stream_size.value == 0:
            continue
        name = _macos_get_device_cfstring(ca, cf, did, _fourcc("lnam"))
        uid = _macos_get_device_cfstring(ca, cf, did, _fourcc("uid "))
        if not name and not uid:
            continue
        results.append({
            "id": did,
            "uid": uid or str(did),
            "name": name or uid,
            "is_default": (did == default_id),
        })
    return results


def get_macos_default_output_uid() -> Optional[str]:
    """Return the stable CoreAudio UID of the current macOS default output device."""
    if not _IS_MAC:
        return None
    for dev in list_macos_output_devices():
        if dev.get("is_default"):
            return dev.get("uid")
    return None


def set_macos_default_output_device(uid_or_name: str) -> bool:
    """
    Switch macOS default output and system output device natively via CoreAudio.
    Accepts a CoreAudio UID, exact device name, or substring name.
    """
    if not _IS_MAC or not uid_or_name:
        return False
    ca, _ = _load_macos_audio_libs()
    if not ca:
        return False

    devices = list_macos_output_devices()
    target_id: Optional[int] = None
    needle = uid_or_name.strip().lower()

    for dev in devices:
        if (dev.get("uid") or "").lower() == needle:
            target_id = int(dev["id"])
            break
    if target_id is None:
        for dev in devices:
            if (dev.get("name") or "").lower() == needle:
                target_id = int(dev["id"])
                break
    if target_id is None:
        for dev in devices:
            if needle in (dev.get("name") or "").lower():
                target_id = int(dev["id"])
                break

    if target_id is None:
        return False

    val = ctypes.c_uint32(target_id)
    size = ctypes.c_uint32(ctypes.sizeof(val))
    ok_any = False
    for sel in (_fourcc("dOut"), _fourcc("sOut")):
        addr = _AudioObjectPropertyAddress(sel, _fourcc("glob"), 0)
        if ca.AudioObjectSetPropertyData(1, byref(addr), 0, None, size, byref(val)) == 0:
            ok_any = True
    return ok_any


def _parse_wpctl_sinks() -> List[Dict[str, Any]]:
    """Fallback parser for PipeWire/WirePlumber sinks when pactl is unavailable."""
    if not _IS_LINUX or not shutil.which("wpctl"):
        return []
    try:
        res = subprocess.run(["wpctl", "status"], capture_output=True, text=True, timeout=2, env=clean_subprocess_env())
        if res.returncode != 0:
            return []
        sinks: List[Dict[str, Any]] = []
        in_audio = False
        in_sinks = False
        for raw_line in res.stdout.splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("Audio"):
                in_audio = True
                continue
            if in_audio and stripped.startswith(("Video", "Settings")):
                break
            if not in_audio:
                continue
            if "Sinks:" in stripped:
                in_sinks = True
                continue
            if in_sinks:
                if any(h in stripped for h in ("Sources:", "Filters:", "Streams:", "Endpoints:")):
                    break
                m = re.search(r"(\*)?\s*(\d+)\.\s+([^\[]+)", stripped)
                if m:
                    sinks.append({
                        "wpctl_id": m.group(2),
                        "name": m.group(3).strip(),
                        "is_default": bool(m.group(1)),
                    })
        return sinks
    except Exception:
        return []


def list_linux_sinks() -> List[Dict[str, Any]]:
    """Return available PulseAudio/PipeWire sinks as [{"id": str, "name": str, "is_default": bool}]."""
    if not _IS_LINUX:
        return []
    if shutil.which("pactl"):
        def_sink = get_linux_default_sink() or ""
        try:
            res = subprocess.run(
                ["pactl", "list", "short", "sinks"],
                capture_output=True, text=True, timeout=2, env=clean_subprocess_env()
            )
            if res.returncode == 0:
                sinks = []
                for line in res.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 2:
                        name = parts[1].strip()
                        sinks.append({"id": name, "name": name, "is_default": (name == def_sink)})
                return sinks
        except Exception:
            pass
    wp_sinks = _parse_wpctl_sinks()
    return [{"id": s["wpctl_id"], "name": s["name"], "is_default": s["is_default"]} for s in wp_sinks]


def get_linux_default_sink() -> Optional[str]:
    """Return the current default PulseAudio/PipeWire sink name (or wpctl ID) on Linux."""
    if not _IS_LINUX:
        return None
    if shutil.which("pactl"):
        try:
            res = subprocess.run(
                ["pactl", "get-default-sink"],
                capture_output=True, text=True, timeout=2, env=clean_subprocess_env()
            )
            if res.returncode == 0:
                sink = res.stdout.strip()
                if sink:
                    return sink
        except Exception:
            pass
    for s in _parse_wpctl_sinks():
        if s.get("is_default"):
            return s.get("wpctl_id")
    return None


def _move_linux_sink_inputs(sink_name: str) -> None:
    """Move all active PulseAudio/PipeWire playback streams to sink_name immediately."""
    if not _IS_LINUX or not sink_name or not shutil.which("pactl"):
        return
    try:
        res = subprocess.run(
            ["pactl", "list", "short", "sink-inputs"],
            capture_output=True, text=True, timeout=2, env=clean_subprocess_env()
        )
        if res.returncode != 0:
            return
        for line in res.stdout.splitlines():
            parts = line.split("\t")
            if parts and parts[0].strip().isdigit():
                subprocess.run(
                    ["pactl", "move-sink-input", parts[0].strip(), sink_name],
                    capture_output=True, timeout=2, env=clean_subprocess_env()
                )
    except Exception:
        pass


def set_linux_default_sink(sink_name: str) -> bool:
    """Switch the default PulseAudio/PipeWire sink on Linux and migrate active streams."""
    if not _IS_LINUX or not sink_name:
        return False
    if shutil.which("pactl"):
        try:
            res = subprocess.run(
                ["pactl", "set-default-sink", sink_name],
                capture_output=True, text=True, timeout=2, env=clean_subprocess_env()
            )
            if res.returncode == 0:
                _move_linux_sink_inputs(sink_name)
                return True
        except Exception:
            pass
    if shutil.which("wpctl"):
        target_id = sink_name if sink_name.isdigit() else None
        if target_id is None:
            low = sink_name.lower()
            for s in _parse_wpctl_sinks():
                if low in s["name"].lower():
                    target_id = s["wpctl_id"]
                    break
        if target_id:
            try:
                res = subprocess.run(
                    ["wpctl", "set-default", target_id],
                    capture_output=True, text=True, timeout=2, env=clean_subprocess_env()
                )
                return res.returncode == 0
            except Exception:
                pass
    return False
