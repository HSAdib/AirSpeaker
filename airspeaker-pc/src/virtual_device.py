"""
virtual_device.py — Cross-platform virtual audio device detection,
OS sound settings launchers, fast registry friendly-name tool, and
VB-CABLE / PipeWire virtual driver installer for AirSpeaker.
"""

import ctypes
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import clean_subprocess_env, save as save_config

logger = logging.getLogger(__name__)

_IS_WIN = sys.platform.startswith("win")
_IS_LINUX = sys.platform.startswith("linux")
_IS_MAC = (sys.platform == "darwin")

AIRSPEAKER_VIRTUAL_SPEAKER_NAME = "AirSpeaker Virtual Speaker"
AIRSPEAKER_VIRTUAL_MIC_NAME = "AirSpeaker Virtual Mic"
AIRSPEAKER_LINUX_SINK_NAME = "AirSpeaker_Sink"

VBCABLE_PAGE_URL = "https://vb-audio.com/Cable/"
VBCABLE_URLS = [
    "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip",
    "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack43.zip",
    "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip",
]
VBCABLE_URL = VBCABLE_URLS[0]

_VIRTUAL_KEYWORDS = [
    "airspeaker",
    "air speaker",
    "virtual speaker",
    "virtual audio",
    "cable input",
    "cable output",
    "vb-audio",
    "virtual cable",
    "phonespeaker",
    "voicemeeter",
    "blackhole",
    "soundflower",
    "loopback",
]


def is_airspeaker_virtual_name(name: str) -> bool:
    """
    Return True if the device name belongs to AirSpeaker's own virtual output device
    or a valid stereo virtual speaker (CABLE Input, AirSpeaker_Sink, BlackHole 2ch).
    Excludes 16ch DAW endpoints like 'CABLE In 16ch' or 'BlackHole 16ch'.
    """
    low = (name or "").lower()
    if "16ch" in low or "cable in 16" in low:
        return False
    return (
        AIRSPEAKER_VIRTUAL_SPEAKER_NAME.lower() in low
        or AIRSPEAKER_LINUX_SINK_NAME.lower() in low
        or "airspeaker virtual" in low
        or "cable input" in low
        or "blackhole 2ch" in low
        or ("multi-output" in low and "blackhole" in low)
    )


def is_process_elevated() -> bool:
    """Return True if running with Administrator privileges on Windows."""
    if not _IS_WIN:
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def has_airspeaker_virtual_speaker() -> bool:
    """Return True if AirSpeaker Virtual Speaker is already registered."""
    return any(d.get("is_airspeaker_virtual") for d in detect_virtual_devices())


def _run_elevated_ps1(script_path: Path, timeout: int = 180) -> subprocess.CompletedProcess:
    """Run PowerShell script directly if already elevated, otherwise elevate once via RunAs."""
    import base64
    if is_process_elevated():
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script_path)],
            capture_output=True, text=True, timeout=timeout,
        )
    safe_script = str(script_path).replace("'", "''")
    inner_cmd = f"& '{safe_script}'"
    inner_b64 = base64.b64encode(inner_cmd.encode("utf-16le")).decode("ascii")
    outer_cmd = (
        "Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait "
        f"-ArgumentList '-NoProfile -ExecutionPolicy Bypass -EncodedCommand {inner_b64}'"
    )
    outer_b64 = base64.b64encode(outer_cmd.encode("utf-16le")).decode("ascii")
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", outer_b64],
        capture_output=True, text=True, timeout=timeout,
    )


def _find_brew() -> Optional[str]:
    for cand in (shutil.which("brew"), "/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
        if cand and os.path.exists(cand):
            return cand
    return None


def setup_macos_virtual_audio() -> Tuple[bool, str]:
    """
    Install BlackHole 2ch on macOS via Homebrew (Apple Silicon & Intel)
    or download and open the official BlackHole 2ch pkg installer.
    """
    brew_bin = _find_brew()
    if brew_bin:
        try:
            res = subprocess.run([brew_bin, "install", "--cask", "blackhole-2ch"], capture_output=True, text=True, timeout=180)
            if res.returncode == 0:
                return True, "Installed BlackHole 2ch virtual audio driver via Homebrew!\nClick ↻ Refresh in AirSpeaker Settings."
        except Exception:
            pass

    pkg_url = "https://existential.audio/downloads/BlackHole2ch-0.6.0.pkg"
    pkg_path = Path("/tmp/BlackHole2ch.pkg")
    try:
        req = urllib.request.Request(pkg_url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AirSpeaker/1.4.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            pkg_path.write_bytes(resp.read())
        subprocess.Popen(["open", str(pkg_path)])
        return True, "Downloaded BlackHole 2ch installer!\nComplete the installer window, then click ↻ Refresh in AirSpeaker."
    except Exception as exc:
        try:
            webbrowser.open("https://existential.audio/blackhole/")
        except Exception:
            pass
        return False, (
            f"Could not download BlackHole 2ch automatically: {exc}\n\n"
            "Opened the BlackHole download page in your browser.\n"
            "Download and run the installer, then click ↻ Refresh in AirSpeaker."
        )


def _linux_module_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "AirSpeaker" / "linux_sink_module_id"


def setup_linux_virtual_audio() -> Tuple[bool, str]:
    """
    Create PipeWire / PulseAudio virtual speaker on Linux via pactl:
      • AirSpeaker_Sink (48 kHz Stereo Virtual Speaker for isolated PC -> Phone streaming)
    """
    if not shutil.which("pactl"):
        return False, "pactl not found. Install 'pipewire-pulse' or 'pulseaudio-utils' (e.g., sudo apt install pulseaudio-utils or sudo pacman -S pipewire-pulse)."

    try:
        existing_sinks = subprocess.run(
            ["pactl", "list", "short", "sinks"], capture_output=True, text=True, timeout=3, env=clean_subprocess_env()
        ).stdout
        existing_mods = subprocess.run(
            ["pactl", "list", "short", "modules"], capture_output=True, text=True, timeout=3, env=clean_subprocess_env()
        ).stdout

        if AIRSPEAKER_LINUX_SINK_NAME.lower() not in existing_sinks.lower() and f"sink_name={AIRSPEAKER_LINUX_SINK_NAME}" not in existing_mods:
            res = subprocess.run([
                "pactl", "load-module", "module-null-sink",
                f"sink_name={AIRSPEAKER_LINUX_SINK_NAME}",
                "rate=48000",
                "channels=2",
                f"sink_properties=device.description=\"{AIRSPEAKER_VIRTUAL_SPEAKER_NAME}\""
            ], check=True, capture_output=True, text=True, timeout=3, env=clean_subprocess_env())
            mod_id = (res.stdout or "").strip()
            if mod_id.isdigit():
                mod_file = _linux_module_file()
                mod_file.parent.mkdir(parents=True, exist_ok=True)
                mod_file.write_text(mod_id, encoding="utf-8")

        msg = (
            "Linux PipeWire/PulseAudio virtual speaker is active!\n\n"
            f"• Virtual Speaker: '{AIRSPEAKER_VIRTUAL_SPEAKER_NAME}' ({AIRSPEAKER_LINUX_SINK_NAME})\n"
            "• Active playback streams will route automatically when 'Mute Linux speakers while serving' is enabled."
        )
        return True, msg
    except Exception as exc:
        return False, f"Failed to create PipeWire/PulseAudio virtual device: {exc}"


def detect_virtual_devices() -> List[Dict[str, Any]]:
    """
    Scan audio devices for virtual playback and recording endpoints.
    Returns list of dicts:
      {index, name, is_virtual, is_airspeaker_virtual, is_default, is_input, is_output, endpoint_id}
    """
    results: List[Dict[str, Any]] = []
    seen_names = set()

    if _IS_LINUX:
        try:
            from win_volume import list_linux_sinks
            for s in list_linux_sinks():
                name = s.get("name", "")
                sid = s.get("id", name)
                is_virt = any(k in name.lower() for k in ("airspeaker", "phonespeaker", "null", "virtual", "cable"))
                is_as = (sid == AIRSPEAKER_LINUX_SINK_NAME) or is_airspeaker_virtual_name(name)
                results.append({
                    "index": f"pulse:{sid}",
                    "name": f"[PipeWire/Pulse] {name}",
                    "is_virtual": is_virt,
                    "is_airspeaker_virtual": is_as,
                    "is_default": bool(s.get("is_default")),
                    "is_output": True,
                    "is_input": False,
                    "endpoint_id": sid,
                })
                seen_names.add(name.lower())
        except Exception:
            pass
        if results:
            return results

    if _IS_MAC:
        try:
            from win_volume import list_macos_output_devices
            mac_devs = list_macos_output_devices()
            for d in mac_devs:
                name = d.get("name", "")
                uid = d.get("uid", "")
                name_lower = name.lower()
                is_virt = any(kw in name_lower for kw in _VIRTUAL_KEYWORDS)
                is_as = is_airspeaker_virtual_name(name)
                results.append({
                    "index": d["id"],
                    "name": name,
                    "is_virtual": is_virt,
                    "is_airspeaker_virtual": is_as,
                    "is_default": bool(d.get("is_default")),
                    "is_output": True,
                    "is_input": False,
                    "endpoint_id": uid,
                })
                seen_names.add(name_lower)
            if results:
                return results
        except Exception:
            pass

    win_endpoints: List[Dict[str, Any]] = []
    if _IS_WIN:
        try:
            from win_volume import list_windows_render_endpoints
            win_endpoints = list_windows_render_endpoints()
        except Exception:
            win_endpoints = []

    def _match_endpoint_id(dev_name: str, is_out: bool) -> str:
        if not is_out or not win_endpoints:
            return ""
        low = dev_name.lower()
        for ep in win_endpoints:
            ep_low = (ep.get("name") or "").lower()
            if ep_low == low or (low in ep_low) or (ep_low in low):
                return ep.get("id", "")
        return ""

    try:
        try:
            import pyaudiowpatch as pyaudio
        except ImportError:
            import pyaudio

        pa = pyaudio.PyAudio()
        try:
            default_out_idx = None
            try:
                def_info = pa.get_default_output_device_info()
                default_out_idx = def_info.get("index")
            except Exception:
                pass

            for i in range(pa.get_device_count()):
                try:
                    info = pa.get_device_info_by_index(i)
                    if info.get("isLoopbackDevice", False):
                        continue
                    max_out = int(info.get("maxOutputChannels", 0))
                    max_in = int(info.get("maxInputChannels", 0))
                    if max_out <= 0 and max_in <= 0:
                        continue
                    name = info.get("name", "").strip()
                    name_lower = name.lower()
                    dedup_key = (name_lower, max_out > 0)
                    if not name or dedup_key in seen_names:
                        continue
                    is_virt = any(kw in name_lower for kw in _VIRTUAL_KEYWORDS)
                    is_as = is_airspeaker_virtual_name(name) and max_out > 0
                    if is_virt:
                        seen_names.add(dedup_key)
                    results.append({
                        "index": i,
                        "name": name,
                        "is_virtual": is_virt,
                        "is_airspeaker_virtual": is_as,
                        "is_default": (i == default_out_idx),
                        "is_output": max_out > 0,
                        "is_input": max_in > 0,
                        "endpoint_id": _match_endpoint_id(name, max_out > 0),
                    })
                except Exception:
                    continue
        finally:
            pa.terminate()
    except Exception as exc:
        logger.error("Error detecting virtual devices: %s", exc)

    return results


def open_windows_sound_settings() -> bool:
    """Open OS Sound Settings cleanly without flashing a console window."""
    if _IS_MAC:
        try:
            subprocess.Popen(["open", "x-apple.systempreferences:com.apple.Sound-Settings.extension"])
            return True
        except Exception:
            try:
                subprocess.Popen(["open", "-a", "System Settings"])
                return True
            except Exception:
                return False

    if _IS_LINUX:
        for cmd in [["pavucontrol"], ["gnome-control-center", "sound"], ["kcmshell6", "kcm_pulseaudio"]]:
            if shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=clean_subprocess_env())
                    return True
                except Exception:
                    continue
        return False

    try:
        os.startfile("ms-settings:sound")
        return True
    except Exception as exc:
        logger.error("Could not open ms-settings:sound: %s", exc)
        return False


def open_app_volume_settings() -> bool:
    """Open Windows Per-App Volume & Device Preferences (ms-settings:apps-volume) or pavucontrol."""
    if _IS_MAC or _IS_LINUX:
        return open_windows_sound_settings()
    try:
        os.startfile("ms-settings:apps-volume")
        return True
    except Exception as exc:
        logger.error("Could not open ms-settings:apps-volume: %s", exc)
        return False


def open_classic_sound_control_panel() -> bool:
    """Open classic sound control panel (Audio MIDI Setup on Mac, mmsys.cpl on Windows)."""
    if _IS_MAC:
        try:
            subprocess.Popen(["open", "-a", "Audio MIDI Setup"])
            return True
        except Exception:
            return False

    if _IS_LINUX:
        return open_windows_sound_settings()
    try:
        subprocess.Popen(
            ["control.exe", "mmsys.cpl,,0"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception as exc:
        logger.error("Could not open mmsys.cpl: %s", exc)
        return False


def set_virtual_device_friendly_name(friendly_name: str = AIRSPEAKER_VIRTUAL_SPEAKER_NAME) -> Tuple[bool, str]:
    """
    Fast (<1s) elevated PowerShell script that renames VB-CABLE virtual endpoints
    in MMDevices & SWD\\MMDEVAPI to 'AirSpeaker Virtual Speaker' and restarts Audiosrv.
    """
    if _IS_MAC:
        return True, "macOS CoreAudio uses device name 'BlackHole 2ch' / 'Multi-Output Device'."

    if _IS_LINUX:
        return setup_linux_virtual_audio()

    ps_content = f'''$ErrorActionPreference = "SilentlyContinue"
$targetName = "{friendly_name}"
$shortName = "AirSpeaker"

# 1. Fast targeted scan of SWD\\MMDEVAPI and ROOT\\MEDIA only (completes in <0.5s)
$enumRoots = @(
    "HKLM:\\SYSTEM\\CurrentControlSet\\Enum\\SWD\\MMDEVAPI",
    "HKLM:\\SYSTEM\\CurrentControlSet\\Enum\\ROOT\\MEDIA"
)
foreach ($er in $enumRoots) {{
    if (Test-Path $er) {{
        Get-ChildItem -Path $er -Recurse | ForEach-Object {{
            $p = $_.PSPath
            $props = Get-ItemProperty -Path $p
            if ($props.FriendlyName -match "VB-Audio|CABLE|AirSpeaker|Air Speaker" -or $props.DeviceDesc -match "VB-Audio|CABLE|AirSpeaker|Air Speaker") {{
                Set-ItemProperty -Path $p -Name "FriendlyName" -Value $targetName -Force
                Set-ItemProperty -Path $p -Name "DeviceDesc" -Value $targetName -Force
            }}
        }}
    }}
}}

# 2. Update MMDevices Render & Capture Properties
$mmPaths = @(
    "HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\Render",
    "HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\Capture"
)

foreach ($base in $mmPaths) {{
    if (-not (Test-Path $base)) {{ continue }}
    Get-ChildItem -Path $base | ForEach-Object {{
        $propPath = Join-Path $_.PSPath "Properties"
        if (Test-Path $propPath) {{
            $vals = Get-ItemProperty -Path $propPath
            $allText = ($vals.PSObject.Properties | ForEach-Object {{ $_.Value }}) -join " "
            if ($allText -match "CABLE|VB-Audio|AirSpeaker|Air Speaker|PhoneSpeaker") {{
                $regKeyPath = $propPath -replace "^Microsoft\\.PowerShell\\.Core\\\\Registry::HKEY_LOCAL_MACHINE\\\\", ""
                $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($regKeyPath, [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree, [System.Security.AccessControl.RegistryRights]::TakeOwnership)
                if ($key) {{
                    $acl = $key.GetAccessControl()
                    $adminSid = New-Object System.Security.Principal.SecurityIdentifier("S-1-5-32-544")
                    $acl.SetOwner($adminSid)
                    $key.SetAccessControl($acl)
                    $key.Close()
                }}
                $key2 = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($regKeyPath, [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree, [System.Security.AccessControl.RegistryRights]::ChangePermissions)
                if ($key2) {{
                    $acl2 = $key2.GetAccessControl()
                    $rule = New-Object System.Security.AccessControl.RegistryAccessRule("Administrators", "FullControl", "ContainerInherit,ObjectInherit", "None", "Allow")
                    $acl2.SetAccessRule($rule)
                    $key2.SetAccessControl($acl2)
                    $key2.Close()
                }}
                Set-ItemProperty -Path $propPath -Name "{{a45c254e-df1c-4efd-8020-67d146a850e0}},2" -Value $targetName -Force
                Set-ItemProperty -Path $propPath -Name "{{b3f8fa53-0004-438e-9003-51a46e139b6c}},2" -Value $targetName -Force
                Set-ItemProperty -Path $propPath -Name "{{b3f8fa53-0004-438e-9003-51a46e139b6c}},6" -Value $shortName -Force
            }}
        }}
    }}
}}

Restart-Service -Name "Audiosrv" -Force
'''
    try:
        import base64
        app_dir = Path(os.environ.get("APPDATA", tempfile.gettempdir())) / "AirSpeaker"
        app_dir.mkdir(parents=True, exist_ok=True)
        script_path = app_dir / "airspeaker_rename_device.ps1"
        script_path.write_text(ps_content, encoding="utf-8")
        safe_script = str(script_path).replace("'", "''")
        inner_cmd = f"& '{safe_script}'"
        inner_b64 = base64.b64encode(inner_cmd.encode("utf-16le")).decode("ascii")
        outer_cmd = f"Start-Process powershell.exe -Verb RunAs -WindowStyle Hidden -Wait -ArgumentList '-NoProfile -ExecutionPolicy Bypass -EncodedCommand {inner_b64}'"
        outer_b64 = base64.b64encode(outer_cmd.encode("utf-16le")).decode("ascii")
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-WindowStyle", "Hidden",
            "-EncodedCommand",
            outer_b64,
        ]
        ret = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        if ret.returncode == 0:
            return True, f"Renamed virtual audio device to '{friendly_name}' and restarted Windows Audio service!"
        return False, "Administrator prompt was cancelled or failed."
    except Exception as exc:
        logger.error("Error renaming virtual device: %s", exc)
        return False, f"Failed to rename virtual device: {exc}"


def _virtual_driver_dir() -> Path:
    return Path(os.environ.get("APPDATA", tempfile.gettempdir())) / "AirSpeaker" / "virtual_driver"


def _pick_vbcable_installer(target_dir: Path, arch: Optional[str] = None) -> Optional[Path]:
    """Select the architecture-appropriate VB-CABLE installer executable if present and non-empty."""
    machine = (arch or platform.machine() or "").lower()
    if "arm64" in machine or "aarch64" in machine:
        order = ("VBCABLE_Setup_arm64.exe", "VBCABLE_Setup_x64.exe", "VBCABLE_Setup.exe")
    elif "64" in machine or "amd64" in machine or "x86_64" in machine:
        order = ("VBCABLE_Setup_x64.exe", "VBCABLE_Setup.exe")
    else:
        order = ("VBCABLE_Setup.exe", "VBCABLE_Setup_x64.exe")

    for exe_name in order:
        p = target_dir / exe_name
        if p.exists() and p.stat().st_size > 0:
            return p
    return None


def _parse_vbcable_urls_from_html(html: str, base_url: str = VBCABLE_PAGE_URL) -> List[str]:
    """Extract and sort VBCABLE_Driver_Pack<N>.zip URLs from HTML by pack number descending."""
    raw_matches: List[str] = []
    raw_matches.extend(re.findall(r'https?://[^"\'\s<>]+VBCABLE_Driver_Pack\d+\.zip', html, flags=re.IGNORECASE))
    for href in re.findall(r'href=["\']([^"\']*VBCABLE_Driver_Pack\d+\.zip)["\']', html, flags=re.IGNORECASE):
        raw_matches.append(urllib.parse.urljoin(base_url, href))

    def _pack_num(u: str) -> int:
        m = re.search(r'VBCABLE_Driver_Pack(\d+)\.zip', u, flags=re.IGNORECASE)
        return int(m.group(1)) if m else 0

    dedup: List[str] = []
    seen = set()
    for u in sorted(raw_matches, key=_pack_num, reverse=True):
        if u not in seen:
            seen.add(u)
            dedup.append(u)
    return dedup


def _discover_vbcable_download_urls() -> List[str]:
    """
    Dynamically discover the latest official VB-CABLE Windows driver pack URLs
    from vb-audio.com/Cable/ and append deduplicated static fallback URLs.
    """
    discovered: List[str] = []
    try:
        req = urllib.request.Request(
            VBCABLE_PAGE_URL,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 AirSpeaker/1.4.0",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        discovered = _parse_vbcable_urls_from_html(html, VBCABLE_PAGE_URL)
    except Exception as exc:
        logger.warning("Could not fetch %s for dynamic URL discovery: %s", VBCABLE_PAGE_URL, exc)

    combined: List[str] = []
    seen = set()
    for u in discovered + list(VBCABLE_URLS):
        if u not in seen:
            seen.add(u)
            combined.append(u)
    return combined


def _download_vbcable_driver(target_dir: Path) -> Optional[Path]:
    """Download, validate, and extract official WHQL-signed VB-CABLE driver package."""
    target_dir.mkdir(parents=True, exist_ok=True)
    cached = _pick_vbcable_installer(target_dir)
    if cached is not None:
        return cached

    zip_dest = target_dir / "vbcable.zip"
    attempts: List[str] = []
    for url in _discover_vbcable_download_urls():
        try:
            logger.info("Downloading WHQL virtual audio driver from %s...", url)
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 AirSpeaker/1.4.0",
                    "Referer": VBCABLE_PAGE_URL,
                },
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    attempts.append(f"{url} -> HTTP {status}")
                    continue
                zip_dest.write_bytes(resp.read())

            if not zipfile.is_zipfile(zip_dest):
                attempts.append(f"{url} -> invalid ZIP archive")
                zip_dest.unlink(missing_ok=True)
                continue

            with zipfile.ZipFile(zip_dest, "r") as z:
                names = z.namelist()
                if not any(n.lower().endswith(("vbcable_setup_x64.exe", "vbcable_setup_arm64.exe", "vbcable_setup.exe")) for n in names):
                    attempts.append(f"{url} -> ZIP missing setup executable")
                    zip_dest.unlink(missing_ok=True)
                    continue
                z.extractall(target_dir)

            zip_dest.unlink(missing_ok=True)
            installer = _pick_vbcable_installer(target_dir)
            if installer is not None:
                return installer
            attempts.append(f"{url} -> setup executable not found after extract")
        except Exception as exc:
            attempts.append(f"{url} -> {exc}")
            logger.warning("Download from %s failed: %s", url, exc)
            try:
                zip_dest.unlink(missing_ok=True)
            except Exception:
                pass

    raise RuntimeError(
        "Could not download VB-CABLE driver automatically.\n"
        f"Attempted URLs:\n  - " + "\n  - ".join(attempts) + "\n\n"
        f"Please download it manually from {VBCABLE_PAGE_URL} and extract into:\n{target_dir}"
    )


def create_airspeaker_virtual_device(target_dir: Optional[Path] = None, force: bool = False) -> Tuple[bool, str, bool]:
    """
    Provision and brand 'AirSpeaker Virtual Speaker' with a single UAC prompt on Windows,
    pactl module-null-sink on Linux, or BlackHole 2ch on macOS.
    Returns (ok, message, reboot_required).
    """
    if not force and has_airspeaker_virtual_speaker():
        return True, f"'{AIRSPEAKER_VIRTUAL_SPEAKER_NAME}' is already installed and ready!", False

    if _IS_MAC:
        ok, msg = setup_macos_virtual_audio()
        return ok, msg, False

    if _IS_LINUX:
        ok, msg = setup_linux_virtual_audio()
        return ok, msg, False

    if target_dir is None:
        target_dir = _virtual_driver_dir()

    try:
        installer_exe = _download_vbcable_driver(target_dir)
        if not installer_exe or not installer_exe.exists():
            return False, "Could not find VBCABLE_Setup_x64.exe after extraction.", False

        ps_content = f'''$ErrorActionPreference = "SilentlyContinue"
$exe = "{installer_exe}"
$workDir = "{target_dir}"
$speakerName = "{AIRSPEAKER_VIRTUAL_SPEAKER_NAME}"
$micName = "{AIRSPEAKER_VIRTUAL_MIC_NAME}"
$shortName = "AirSpeaker"

# 1. Silent install (-i -h), fallback to GUI if silent install fails
$proc = Start-Process -FilePath $exe -ArgumentList "-i","-h" -WorkingDirectory $workDir -Wait -PassThru
if (-not $proc -or $proc.ExitCode -ne 0) {{
    Start-Process -FilePath $exe -WorkingDirectory $workDir -Wait | Out-Null
}}

# 2. Wait up to 5 seconds for VB-Audio endpoints to register in MMDevices
$mmRender = "HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\Render"
$mmCapture = "HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\MMDevices\\Audio\\Capture"
$found = $false
for ($t = 0; $t -lt 10; $t++) {{
    foreach ($base in @($mmRender, $mmCapture)) {{
        if (Test-Path $base) {{
            Get-ChildItem -Path $base | ForEach-Object {{
                $propPath = Join-Path $_.PSPath "Properties"
                if (Test-Path $propPath) {{
                    $vals = Get-ItemProperty -Path $propPath
                    $allText = ($vals.PSObject.Properties | ForEach-Object {{ $_.Value }}) -join " "
                    if ($allText -match "VB-Audio|CABLE|AirSpeaker") {{
                        $found = $true
                    }}
                }}
            }}
        }}
    }}
    if ($found) {{ break }}
    Start-Sleep -Milliseconds 500
}}

# 3. Take ownership and brand ONLY VB-Audio / CABLE endpoints
function Set-EndpointBranding($basePath, $targetName, $short) {{
    if (-not (Test-Path $basePath)) {{ return }}
    Get-ChildItem -Path $basePath | ForEach-Object {{
        $propPath = Join-Path $_.PSPath "Properties"
        if (Test-Path $propPath) {{
            $vals = Get-ItemProperty -Path $propPath
            $allText = ($vals.PSObject.Properties | ForEach-Object {{ $_.Value }}) -join " "
            if ($allText -match "VB-Audio|CABLE|AirSpeaker") {{
                $regKeyPath = $propPath -replace "^Microsoft\\.PowerShell\\.Core\\\\Registry::HKEY_LOCAL_MACHINE\\\\", ""
                $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($regKeyPath, [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree, [System.Security.AccessControl.RegistryRights]::TakeOwnership)
                if ($key) {{
                    $acl = $key.GetAccessControl()
                    $adminSid = New-Object System.Security.Principal.SecurityIdentifier("S-1-5-32-544")
                    $acl.SetOwner($adminSid)
                    $key.SetAccessControl($acl)
                    $key.Close()
                }}
                $key2 = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($regKeyPath, [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree, [System.Security.AccessControl.RegistryRights]::ChangePermissions)
                if ($key2) {{
                    $acl2 = $key2.GetAccessControl()
                    $rule = New-Object System.Security.AccessControl.RegistryAccessRule("Administrators", "FullControl", "ContainerInherit,ObjectInherit", "None", "Allow")
                    $acl2.SetAccessRule($rule)
                    $key2.SetAccessControl($acl2)
                    $key2.Close()
                }}
                Set-ItemProperty -Path $propPath -Name "{{a45c254e-df1c-4efd-8020-67d146a850e0}},2" -Value $targetName -Force
                Set-ItemProperty -Path $propPath -Name "{{b3f8fa53-0004-438e-9003-51a46e139b6c}},2" -Value $targetName -Force
                Set-ItemProperty -Path $propPath -Name "{{b3f8fa53-0004-438e-9003-51a46e139b6c}},6" -Value $short -Force
            }}
        }}
    }}
}}

Set-EndpointBranding $mmRender $speakerName $shortName
Set-EndpointBranding $mmCapture $micName $shortName

foreach ($er in @("HKLM:\\SYSTEM\\CurrentControlSet\\Enum\\SWD\\MMDEVAPI", "HKLM:\\SYSTEM\\CurrentControlSet\\Enum\\ROOT\\MEDIA")) {{
    if (Test-Path $er) {{
        Get-ChildItem -Path $er -Recurse | ForEach-Object {{
            $p = $_.PSPath
            $props = Get-ItemProperty -Path $p
            if ($props.FriendlyName -match "VB-Audio|CABLE|AirSpeaker" -or $props.DeviceDesc -match "VB-Audio|CABLE|AirSpeaker") {{
                $isCap = ($props.FriendlyName -match "Output|Mic") -or ($props.DeviceDesc -match "Output|Mic")
                $nameToSet = if ($isCap) {{ $micName }} else {{ $speakerName }}
                Set-ItemProperty -Path $p -Name "FriendlyName" -Value $nameToSet -Force
                Set-ItemProperty -Path $p -Name "DeviceDesc" -Value $nameToSet -Force
            }}
        }}
    }}
}}

# 4. Restart Audiosrv cleanly
Restart-Service -Name "Audiosrv" -Force
'''
        app_dir = Path(os.environ.get("APPDATA", tempfile.gettempdir())) / "AirSpeaker"
        app_dir.mkdir(parents=True, exist_ok=True)
        script_path = app_dir / "airspeaker_provision_driver.ps1"
        script_path.write_text(ps_content, encoding="utf-8")

        ret = _run_elevated_ps1(script_path, timeout=180)
        if ret.returncode != 0:
            return False, "Administrator prompt was cancelled or installation failed.", False

        # Verify endpoint enumeration
        devices = detect_virtual_devices()
        if any(d.get("is_airspeaker_virtual") for d in devices):
            return True, f"'{AIRSPEAKER_VIRTUAL_SPEAKER_NAME}' is installed and ready!", False

        return (
            True,
            f"Driver installed, but Windows requires a reboot before '{AIRSPEAKER_VIRTUAL_SPEAKER_NAME}' appears in WASAPI.",
            True,
        )
    except Exception as exc:
        logger.error("Failed to provision AirSpeaker Virtual Speaker: %s", exc)
        return False, f"Virtual driver installation failed: {exc}", False


def remove_airspeaker_virtual_device(cfg: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """
    Restore physical output if AirSpeaker Virtual Speaker is currently default,
    then cleanly uninstall the virtual audio driver.
    """
    if cfg is not None:
        VirtualOutputRouter.restore_physical_output(cfg)

    if _IS_LINUX:
        if not shutil.which("pactl"):
            return False, "pactl not found."
        try:
            unloaded_any = False
            res = subprocess.run(
                ["pactl", "list", "short", "modules"],
                capture_output=True, text=True, timeout=3, env=clean_subprocess_env()
            )
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    if AIRSPEAKER_LINUX_SINK_NAME in line:
                        mid = line.split("\t")[0].strip()
                        if mid.isdigit():
                            subprocess.run(["pactl", "unload-module", mid], check=False, timeout=3, env=clean_subprocess_env())
                            unloaded_any = True
            mod_file = _linux_module_file()
            if mod_file.exists():
                mod_id = mod_file.read_text(encoding="utf-8").strip()
                if not unloaded_any and mod_id.isdigit():
                    subprocess.run(["pactl", "unload-module", mod_id], check=False, timeout=3, env=clean_subprocess_env())
                mod_file.unlink(missing_ok=True)
            return True, f"Removed '{AIRSPEAKER_VIRTUAL_SPEAKER_NAME}' and restored Linux speakers."
        except Exception as exc:
            return False, f"Failed to remove Linux virtual sink: {exc}"

    if _IS_MAC:
        brew_bin = _find_brew()
        if brew_bin:
            try:
                res = subprocess.run([brew_bin, "uninstall", "--cask", "blackhole-2ch"], capture_output=True, text=True, timeout=120)
                if res.returncode == 0:
                    return True, "Uninstalled BlackHole 2ch via Homebrew and restored Mac speakers."
            except Exception:
                pass
        try:
            subprocess.Popen(["open", "/Library/Audio/Plug-Ins/HAL"])
        except Exception:
            pass
        return True, "Opened /Library/Audio/Plug-Ins/HAL in Finder.\nDelete BlackHole2ch.driver (or run 'brew uninstall --cask blackhole-2ch') and restart CoreAudio."

    target_dir = _virtual_driver_dir()
    installer_exe = _pick_vbcable_installer(target_dir)
    if installer_exe is None:
        return False, "Virtual driver uninstaller not found in %APPDATA%\\AirSpeaker\\virtual_driver."

    try:
        ps_content = f'''$ErrorActionPreference = "SilentlyContinue"
Start-Process -FilePath "{installer_exe}" -ArgumentList "-u","-h" -WorkingDirectory "{target_dir}" -Wait
Restart-Service -Name "Audiosrv" -Force
'''
        app_dir = Path(os.environ.get("APPDATA", tempfile.gettempdir())) / "AirSpeaker"
        app_dir.mkdir(parents=True, exist_ok=True)
        script_path = app_dir / "airspeaker_remove_driver.ps1"
        script_path.write_text(ps_content, encoding="utf-8")

        ret = _run_elevated_ps1(script_path, timeout=120)
        if ret.returncode == 0:
            return True, f"Uninstalled '{AIRSPEAKER_VIRTUAL_SPEAKER_NAME}' and restored PC speakers."
        return False, "Administrator prompt was cancelled or uninstall failed."
    except Exception as exc:
        return False, f"Failed to uninstall virtual driver: {exc}"


def download_and_install_vbcable(target_dir: Optional[Path] = None) -> Tuple[bool, str]:
    """Compatibility wrapper around create_airspeaker_virtual_device()."""
    ok, msg, _ = create_airspeaker_virtual_device(target_dir=target_dir)
    return ok, msg


class VirtualOutputRouter:
    """Safely switches OS default playback to the virtual speaker and restores physical speakers on Windows, macOS, and Linux."""

    @staticmethod
    def find_virtual_endpoint_id() -> Optional[str]:
        if _IS_LINUX:
            for d in detect_virtual_devices():
                if d.get("is_airspeaker_virtual"):
                    return d.get("endpoint_id") or AIRSPEAKER_LINUX_SINK_NAME
            return None
        if _IS_MAC:
            from win_volume import list_macos_output_devices
            for dev in list_macos_output_devices():
                if is_airspeaker_virtual_name(dev.get("name", "")):
                    return dev.get("uid")
            return None
        if _IS_WIN:
            from win_volume import list_windows_render_endpoints
            for ep in list_windows_render_endpoints():
                if is_airspeaker_virtual_name(ep.get("name", "")):
                    return ep.get("id")
        return None

    @staticmethod
    def activate_virtual_output(cfg: Dict[str, Any]) -> bool:
        virt_id = VirtualOutputRouter.find_virtual_endpoint_id()
        if not virt_id:
            return False

        if _IS_LINUX:
            from win_volume import get_linux_default_sink, set_linux_default_sink
            cur = get_linux_default_sink() or ""
            if cur and not is_airspeaker_virtual_name(cur):
                cfg["previous_default_output_id"] = cur
            cfg["virtual_output_active"] = True
            save_config(cfg)
            return set_linux_default_sink(virt_id)

        if _IS_MAC:
            from win_volume import get_macos_default_output_uid, list_macos_output_devices, set_macos_default_output_device
            cur_uid = get_macos_default_output_uid() or ""
            cur_name = ""
            for dev in list_macos_output_devices():
                if dev.get("uid") == cur_uid:
                    cur_name = dev.get("name", "")
                    break
            if cur_uid and not is_airspeaker_virtual_name(cur_name):
                cfg["previous_default_output_id"] = cur_uid
            cfg["virtual_output_active"] = True
            save_config(cfg)
            return set_macos_default_output_device(virt_id)

        if _IS_WIN:
            from win_volume import get_default_output_device_id, list_windows_render_endpoints, set_default_output_device
            cur_id = get_default_output_device_id() or ""
            cur_name = ""
            for ep in list_windows_render_endpoints():
                if ep.get("id") == cur_id:
                    cur_name = ep.get("name", "")
                    break
            if cur_id and not is_airspeaker_virtual_name(cur_name):
                cfg["previous_default_output_id"] = cur_id
            cfg["virtual_output_active"] = True
            save_config(cfg)
            return set_default_output_device(virt_id)

        return False

    @staticmethod
    def restore_physical_output(cfg: Dict[str, Any]) -> bool:
        prev_id = cfg.get("previous_default_output_id", "")
        restored = False

        if _IS_LINUX:
            from win_volume import set_linux_default_sink
            if prev_id and not is_airspeaker_virtual_name(prev_id):
                restored = set_linux_default_sink(prev_id)
            if not restored:
                for d in detect_virtual_devices():
                    if d.get("is_output") and not d.get("is_virtual"):
                        ep = d.get("endpoint_id") or ""
                        if ep:
                            restored = set_linux_default_sink(ep)
                            break
        elif _IS_MAC:
            from win_volume import list_macos_output_devices, set_macos_default_output_device
            mac_devs = list_macos_output_devices()
            if prev_id and any(d.get("uid") == prev_id for d in mac_devs):
                restored = set_macos_default_output_device(prev_id)
            if not restored:
                for d in mac_devs:
                    if not is_airspeaker_virtual_name(d.get("name", "")) and not any(k in (d.get("name") or "").lower() for k in _VIRTUAL_KEYWORDS):
                        restored = set_macos_default_output_device(d["uid"])
                        if restored:
                            break
        elif _IS_WIN:
            from win_volume import list_windows_render_endpoints, set_default_output_device
            endpoints = list_windows_render_endpoints()
            if prev_id and any(ep.get("id") == prev_id for ep in endpoints):
                restored = set_default_output_device(prev_id)
            if not restored:
                for ep in endpoints:
                    if not is_airspeaker_virtual_name(ep.get("name", "")):
                        restored = set_default_output_device(ep["id"])
                        if restored:
                            break

        cfg["virtual_output_active"] = False
        save_config(cfg)
        return restored
