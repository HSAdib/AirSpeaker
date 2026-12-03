"""
main.py — Entry point for AirSpeaker PC.

Sets high process priority and 1ms timer resolution on Windows, then starts the UI.
Handles graceful shutdown on exit.
"""

import ctypes
import logging
import os
import sys

# Prevent NumPy/OpenBLAS from spawning 16-32 worker threads on startup (cuts RAM & launch latency)
for _env_var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ.setdefault(_env_var, "1")

# Ensure src/ is on the path when running directly
_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

if "--version" in sys.argv or "-V" in sys.argv:
    try:
        from version import APP_VERSION, BUILD_SHA
        sha_str = f" ({BUILD_SHA})" if BUILD_SHA and BUILD_SHA != "dev" else ""
        print(f"AirSpeaker v{APP_VERSION}{sha_str}")
    except Exception:
        print("AirSpeaker v1.5.4")
    sys.exit(0)

if "--check-audio" in sys.argv:
    import traceback
    try:
        try:
            import pyaudiowpatch as pa_mod
        except ImportError:
            import pyaudio as pa_mod
        pa = pa_mod.PyAudio()
        try:
            dev_count = pa.get_device_count()
        finally:
            pa.terminate()

        import opus_codec
        opus_path = opus_codec._locate_dll()
        if not opus_path:
            raise RuntimeError("libopus binary library not found or could not be loaded")

        print(f"Audio backend OK (PyAudio found {dev_count} devices, libopus: {opus_path})")
        sys.exit(0)
    except Exception as exc:
        print(f"Audio backend FAILED: {exc}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)

import config as cfg_module

# Set up logging first
cfg_module.setup_logging()
logger = logging.getLogger(__name__)


def _elevate_priority() -> None:
    """Set this process to HIGH_PRIORITY_CLASS on Windows."""
    if not sys.platform.startswith("win"):
        return
    try:
        import psutil
        p = psutil.Process()
        p.nice(psutil.HIGH_PRIORITY_CLASS)
        logger.info("Process priority set to HIGH_PRIORITY_CLASS")
    except Exception as exc:
        logger.warning("Could not set process priority: %s", exc)


class _PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_uint32),
        ("ControlMask", ctypes.c_uint32),
        ("StateMask", ctypes.c_uint32),
    ]


def _disable_windows_power_throttling() -> None:
    """Disable Windows 11 EcoQoS and background timer resolution throttling."""
    if not sys.platform.startswith("win"):
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.SetProcessInformation.restype = ctypes.c_int
        kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
        kernel32.SetThreadExecutionState.restype = ctypes.c_uint32

        h_proc = kernel32.GetCurrentProcess()
        state = _PROCESS_POWER_THROTTLING_STATE(Version=1, ControlMask=0x5, StateMask=0)
        ok = kernel32.SetProcessInformation(h_proc, 4, ctypes.byref(state), ctypes.sizeof(state))
        if not ok:
            state = _PROCESS_POWER_THROTTLING_STATE(Version=1, ControlMask=0x1, StateMask=0)
            ok = kernel32.SetProcessInformation(h_proc, 4, ctypes.byref(state), ctypes.sizeof(state))
        kernel32.SetThreadExecutionState(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        logger.info("Windows power throttling disabled (SetProcessInformation=%s)", bool(ok))
    except Exception as exc:
        logger.warning("Could not disable Windows power throttling: %s", exc)


def _clear_windows_execution_state() -> None:
    if not sys.platform.startswith("win"):
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
        kernel32.SetThreadExecutionState.restype = ctypes.c_uint32
        kernel32.SetThreadExecutionState(0x80000000)  # ES_CONTINUOUS
    except Exception:
        pass


def _set_timer_resolution(period_ms: int = 1) -> None:
    """Call timeBeginPeriod(1) for precise sleep intervals on Windows."""
    if not sys.platform.startswith("win"):
        return
    try:
        ctypes.windll.winmm.timeBeginPeriod(period_ms)
        logger.info("Windows timer resolution set to %dms", period_ms)
    except Exception as exc:
        logger.warning("Could not set timer resolution: %s", exc)


def _clear_timer_resolution(period_ms: int = 1) -> None:
    if not sys.platform.startswith("win"):
        return
    try:
        ctypes.windll.winmm.timeEndPeriod(period_ms)
    except Exception:
        pass


def main() -> None:
    if "--install-virtual-driver" in sys.argv:
        from virtual_device import create_airspeaker_virtual_device
        ok, msg, _ = create_airspeaker_virtual_device()
        print(msg)
        sys.exit(0 if ok else 1)

    if "--uninstall-virtual-driver" in sys.argv:
        from config import load
        from virtual_device import remove_airspeaker_virtual_device
        ok, msg = remove_airspeaker_virtual_device(load())
        print(msg)
        sys.exit(0 if ok else 1)

    logger.info("Air Speaker PC starting")

    _set_timer_resolution(1)
    _elevate_priority()
    _disable_windows_power_throttling()

    app_cfg = cfg_module.load()

    import atexit
    from virtual_device import VirtualOutputRouter

    if app_cfg.get("virtual_output_active"):
        logger.info("Recovering physical audio output after unclean prior exit")
        VirtualOutputRouter.restore_physical_output(app_cfg)

    def _restore_on_exit() -> None:
        if app_cfg.get("virtual_output_active"):
            VirtualOutputRouter.restore_physical_output(app_cfg)

    atexit.register(_restore_on_exit)

    try:
        from ui import run_ui
        run_ui(app_cfg)
    except Exception as exc:
        logger.critical("Fatal UI error: %s", exc, exc_info=True)
    finally:
        _clear_windows_execution_state()
        _clear_timer_resolution(1)
        logger.info("Air Speaker PC exiting")


if __name__ == "__main__":
    main()
