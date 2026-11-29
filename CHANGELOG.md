# Changelog

## [1.3.0] - 2026-11-30
### Added & Improved
- **Unified Settings Layout Across All 5 OSes**:
  - Moved **Updates & Version** to the top of Android Settings (matching Windows, macOS, Linux, and iOS).
- **Native macOS CoreAudio Virtual Speaker Routing**:
  - Added pure-`ctypes` `CoreAudio.framework` enumeration and default-output switching (`BlackHole 2ch`) + physical speaker restoration on Intel and Apple Silicon Macs with zero external CLI tools.
- **Linux PipeWire + PulseAudio Stream Migration & `wpctl` Fallback**:
  - `set_linux_default_sink()` now migrates active `sink-inputs` immediately via `pactl move-sink-input`, with `wpctl` fallback and reliable `AirSpeaker_Sink` cleanup across reboots.
- **OS-Tailored Settings**:
  - **iOS**: Added `AVRoutePickerView` output switcher, `Keep screen awake while open` toggle, real `preferredIOBufferDuration` switching (`AUDIOTRACK_STANDARD` vs `OBOE_LOW_LATENCY`), and `OPEN IOS PERMISSIONS` shortcut.
  - **macOS**: Added `Audio MIDI`, `Firewall (UDP 5004/5005)`, and OS volume-sync controls.
  - **Windows / Linux**: Added `App Volume` / `Sound Mixer` shortcuts and OS volume-sync toggle.

## [1.2.2] - 2026-11-30
### Fixed
- **Virtual Speaker Detection (Windows, Linux & macOS)**:
  - Strictly prefer stereo `CABLE Input` / `AirSpeaker Virtual Speaker` / `BlackHole 2ch` over `CABLE In 16ch` / `BlackHole 16ch` DAW endpoints, and show an actionable 1-line hint if `CABLE In 16ch` is selected as default.
  - Prevent duplicate `AirSpeaker_Sink` creation on Linux by checking `pactl list short sinks` before loading `module-null-sink`.
- **UI & Help**:
  - Renamed `? Help` button to `? How to Use` on PC.

## [1.1.2] - 2026-11-30
### Changed
- **Automated Virtual Speaker Provisioning**:
  - Windows installer (`AirSpeaker-Setup.exe`) and Linux installer (`install_linux.sh`) now automatically provision `AirSpeaker Virtual Speaker` on installation and cleanly restore/remove it on uninstall with no manual button presses.
  - Portable Windows and Linux launches automatically ensure the virtual speaker is ready on startup (and skip duplicate UAC prompts when already elevated).
- **Unified 4-Tab Layout & Rebuilt Settings Panel (All 5 OSes)**:
  - Removed the redundant desktop `VIRTUAL DEVICE` tab so Windows, macOS, Linux, Android, and iOS share the same 4-tab layout (`PLAY | SERVE | PARTY | SETTINGS`).
  - Moved **Updates & Version** to the top of the **Settings** tab across all platforms.
  - Streamlined Settings to keep only essential controls (updates, capture/virtual speaker routing, master EQ, audio focus/engine, tray/firewall, and active network IP).

## [1.1.1] - 2026-11-29
### Fixed
- **Bluetooth Earbuds Playback Stability (PC, Android & iOS)**:
  - Deprioritized Windows Bluetooth Hands-Free (`HFP` / `AG Audio`) endpoints so PLAY mode never hijacks Stereo A2DP audio.
  - Added Bluetooth-aware adaptive jitter buffer floor (60 ms baseline, 45–180 ms adaptive range) and clean `48 kHz -> 44.1 kHz` PCM resampling for Bluetooth endpoints.
  - Preserved Android `AudioTrack` / OpenSLES / `WifiLock` / `WakeLock` and iOS `AVAudioSession` `.allowBluetoothA2DP` route-change recovery.

### Added
- **Self-Contained `AirSpeaker Virtual Speaker` (PC)**:
  - 1-click WHQL-signed virtual audio driver provisioning (`AirSpeaker Virtual Speaker` / `AirSpeaker Virtual Mic`) with zero AudioRelay dependency.
  - Native `ctypes` CoreAudio `IPolicyConfig` automatic default-output switching and crash-safe physical speaker restoration.
