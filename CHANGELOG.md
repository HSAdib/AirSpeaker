# Changelog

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
