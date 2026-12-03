# Changelog

## [1.6.5] - 2026-12-04

### Fixed
- **Low-Delay (`< 30–40 ms`) Anti-Starvation & Ping-Pong Concealment (`jitter_buffer.h`, `jitter_buffer.cpp`, `audio_output.py`, `AudioStreamService.kt`, `test_native_pipeline.cpp`)**:
  - Restored `0.80` manual ring target scaling and `std::max(960, ...)` `routeFloor` at `>= 25 ms`, added repeated-underrun storm detection (`<= 350 ms` window) to fast re-prebuffer instead of 0 ms edge-surfing, added `gentleTimeExpand` (`240 -> 241` frames) when below `72%` target for `>= 120 ms`, and capped wired reorder waits by live ring headroom (`ringHeadroomMs - 2 ms`).
  - Replaced single-direction PLC with alternating C0-continuous ping-pong reversal across both `JitterBuffer::concealPcmGap()` and PC `AudioReceiver._play_loop()`, preserved `mLastValidFrame` / `_last_valid_frame` untouched across PCM16 loss runs, and added a `<= 64`-frame crossfade from `(mLastConcealedL, mLastConcealedR)` upon real packet recovery.
  - Increased wired `AudioTrack` buffer allocation to `framesPerBlock * 3` (`720` frames) and primed `1` silent block on startup.
- **Cross-Platform `CONFIG_REQUEST` Handshake & Sync Polish (`network.py`, `ui.py`, `ControlChannel.kt`, `AudioStreamService.kt`, `MainActivity.kt`, `activity_main.xml`, `AirSpeakerEngine.swift`, `verify_pc.py`)**:
  - Added UDP `5005` `CONFIG_REQUEST` + `force_sync` handshake across Desktop, Android, and iOS so reconnecting and initial handshakes synchronize state immediately even across stale session revisions while preserving `sync_id` deduplication.
  - Isolated `target_server_ip` between Play and Serve targets in `ui.py`, protected Virtual Speaker streaming from OS volume polling/writes in `ui.py`, synchronized `AudioStreamService` slider-drag guards, added spinner debounce protection (`suppressSpinnerUntilMs`), removed forced `PHONE_TO_PC` tab switching, and added persistent connection sync badges on Desktop and Android.

## [1.6.1] - 2026-12-04

### Fixed
- **Low-Delay Wired DSP & Underrun Concealment (`jitter_buffer.h`, `jitter_buffer.cpp`, `audio_output.py`, `test_native_pipeline.cpp`)**:
  - Added lock-free consumer-only exponential tail de-click decay (`0.90` per missing frame toward `0`) in `JitterBuffer::readAudio()` (preserving `PcmRingBuffer::readFrames()`'s zero-fill contract while eliminating hard step-to-zero buzz on micro-underruns below `30–40 ms`).
  - Replaced forward frame repetition in `JitterBuffer::concealPcmGap()` and PC `AudioReceiver._play_loop()` with mirrored backward waveform reversal plus smooth per-frame gain ramps (`0.65^loss` -> `0.65^(loss+1)` / `0.0`), removing 200 Hz boundary discontinuities during packet loss.
  - Updated `JitterBuffer::computeBufferingTargets()`, `processPackets()`, and `gentleTimeCompress` for manual targets below `40 ms`: kept a `0.65` ring fill ratio below `40 ms`, lowered `routeFloor` at `>= 25 ms` from `960` to `720`, scaled wired `maxReorderWaitMs` to `0.45 * target` clamped `6..15 ms` when `target > 15 ms`, and fixed `dropSamples = 1` below `20 ms`.
  - Added `testLowDelayConcealmentAndUnderrunDeclick()` in `test_native_pipeline.cpp`.

## [1.6.0] - 2026-12-04

### Fixed
- **Phone <-> PC / Phone <-> Phone Two-Way `CONFIG_SYNC` Reliability (`ui.py`, `ControlChannel.kt`, `AudioStreamService.kt`, `MainActivity.kt`, `InternalAudioStreamer.kt`, `AirSpeakerEngine.swift`, `ContentView.swift`)**:
  - Removed stale Party Host UI state checks (`_party_view_state == "HOST"` on Desktop, `partyModeScreen == "HOST"` on Android) from active `is_party_host` flags and allowed non-host full-duplex `sendConfigSync()` calls with `extraTargets` to send to both Play and Serve targets simultaneously.
  - Added multi-adapter local IP resolution (`ControlListener._get_local_ips()` + `socket.getaddrinfo`) and `min_gap = 0.0` forced adapter refresh in `ui.py`, plus `ControlChannel.matchesSelectedServer()` and iOS `atomicAllowedSenderIps` checks so secondary-adapter `CONFIG_SYNC` packets are accepted across Play and Serve modes (`InternalAudioStreamer.getTargetIp()`).
  - Updated outbound `CONFIG_SYNC` target routing across Desktop, Android, and iOS so both Play and Serve changes reach the active peer reliably, and mapped `LOW`/`MEDIUM`/`HIGH` `buffer_mode` updates to `20`/`40`/`80 ms` even when `custom_buffer_ms` is omitted.
- **Zero Tk/Android Gain Ping-Pong & Sync UI Polish (`ui.py`, `MainActivity.kt`, `activity_main.xml`, `AirSpeakerEngine.swift`, `ContentView.swift`)**:
  - Snapped Desktop `_apply_incoming_config()` and `_apply_os_volume_state()` slider updates to exact `2.5 ms` / `0.02` grids, matched Android `quantizeGain()` + `android:stepSize="0.02"` + rounded `%` formatting, cancelled pending runnables in `MainActivity.onDestroy()` and remote syncs, synced PC OS volume safely when virtual speaker is inactive, and lowered slider debounce to `50 ms`.
  - Added non-intrusive `"✓ Synced..."` status badges on Desktop, Android, and iOS buffer headers plus clearer Auto/Bluetooth delay readout labels.

## [1.5.8] - 2026-12-04

### Fixed
- **Lock-Free Double-Buffered IP Filter & Announce Throttling (`native_audio.h`, `native_audio.cpp`, `ControlChannel.kt`, `network.py`)**:
  - Replaced single-buffer `mAllowedSenderIpv4List`/`mAllowedSenderCount` with 2-slot double-buffered atomics and added a no-op short-circuit in `NativeAudioEngine::setAllowedSenderIp()` so `socketReceiverLoop()` never drops packets on transient `count == 0` swaps.
  - Guarded `ControlChannel.registerDiscoveredServer()` against redundant `safeSetAllowedSenderIp()` writes, and stopped `ControlListener._run()` from flooding `PC_ANNOUNCE` on `STATS` (throttling `BEACON`/`CONFIG_SYNC` replies to `0.5 s` per IP).
- **Wired 10 ms Oboe & `AudioTrack` Low-Latency Tuning (`native_audio.cpp`, `AudioStreamService.kt`)**:
  - Updated `openOboeStream()` wired targets (`burst * 2` / `720`) and external `onRouteChanged()` burst sizes (`240` wired / `480` BT), started wired `AudioTrack` at a `10 ms` FIFO with `0`-block silence priming and underrun-triggered growth, and primed full Bluetooth kernel FIFO across startup, rebuilds, and dead-track recovery.
- **Bluetooth 140 ms HAL Burst Floor & Wired 10 ms Burst Headroom (`jitter_buffer.cpp`)**:
  - Raised Bluetooth `JitterBuffer` minimum/auto floor to `140 ms` (`6,720` frames) even when wired `Manual 10 ms` is selected, widened `emergencyHeadroomMs` (`140 ms` BT / `28 ms` wired `<= 20 ms`), and raised `maxBurst` clamp on Bluetooth to `8,192` frames.

## [1.5.7] - 2026-12-03

### Fixed
- **EQ Disable Preamp Smooth Fade-Out (`native_audio.cpp`, `InternalAudioStreamer.kt`, `AirSpeakerEngine.swift`)**: Preserved headroom preamp attenuation across the 12 ms wet fade-out when toggling a boosted EQ OFF, preventing `+9 dB` limiter pops; also reset capture loop EQ state in `InternalAudioStreamer`.
- **Android Wired 40 ms Buffering, Underrun Recovery, Prefs & Oboe Fallback (`jitter_buffer.cpp`, `AudioStreamService.kt`, `MainActivity.kt`)**:
  - Added `mRecoveringFromUnderrun` (`applyZeroFadeIn`) to fade smoothly from zero after a real empty-ring underrun rather than blending stale `mLastValidFrame` samples, raised the wired `Auto / 40 ms` ring floor to `1440` frames (`30 ms`), and doubled initial `AudioTrack` FIFO priming (`20 ms` wired / `40 ms` Bluetooth).
  - Preserved `server.allIps` multi-adapter whitelisting in `renderDiscoveredServerButtons()`, persisted buffer preferences on Sound Mode preset changes, and retained Oboe-to-`AudioTrack` fallback across route changes.
- **PC Socket Lifecycle, Virtual Speaker Volume, Capture & Pacing (`network.py`, `audio_capture.py`, `audio_output.py`, `ui.py`)**:
  - Eliminated cross-thread `UDPSender` socket close races by moving target socket rebinds onto `UDPSender._run()` and preserved `/24` adapter binding on socket recovery; capped `q_depth >= 12` catch-up pacing to `0.40 * interval`.
  - Moved periodic diagnostic logging out of the real-time WASAPI audio callback into `AudioCapture._watchdog_loop()`.
  - Prevented OS volume pollers from blasting `100%` volume after virtual speaker initialization, kept `UDPSender` transmit gain at unity during `CONFIG_SYNC`, applied `sync_os_vol` RX flooring, and added comma-separated multi-IP whitelisting in `AudioReceiver`.
- **iOS Universal EQ Sheet, Clock Consistency & Peak Throttling (`ContentView.swift`, `AirSpeakerEngine.swift`)**: Exposed Universal EQ routing toggles via `isUniversal`, unified `runAudioRxLoop()` onto monotonic `systemUptime`, and throttled `servePeakLevel` main-thread dispatches to `60 ms`.

## [1.5.6] - 2026-12-03

### Fixed
- **Android `AudioTrack` & Route Resync Stability (`AudioStreamService.kt`, `pcm_ring_buffer.h`, `native_audio.cpp`, `jitter_buffer.cpp`)**:
  - Removed the false-triggering `AudioTimestamp` delay watchdog and `totalFramesWritten` counter in `startAudioTrackOutput()` while preserving live `audioTrackRebuildRequested` and idle zero-fill writes.
  - Fixed `PcmRingBuffer::trimOccupiedTo()` to compute true unread occupancy (`cur_write - cur_read`) instead of `cur_write - min_readable` and let `readFrames()` account overflow drops accurately.
  - Removed `mEqResetPending` from `NativeAudioEngine::setEqualizerBands()` so live EQ slider adjustments do not wipe filter delay lines.
  - Woke `JitterBuffer::decodeWorkerLoop()` immediately on `mRouteResyncPending`, allowed `observeCallbackFrames()` to jump upward immediately, guarded `mRouteResyncPending` behind `mHasStarted` with safety-floor `keepPkts`, and added 1-callback `highWaterFrames` decode-ahead.
- **iOS Buffer Headroom (`AirSpeakerEngine.swift`)**:
  - Tightened Bluetooth/wired buffer headroom and preserved `hasPlayedAudioInSession` across route resets.

## [1.5.5] - 2026-12-03

### Fixed
- **PC Capture & Smooth Phase-Locked UDP Pacing (`airspeaker-pc/src/audio_capture.py`, `network.py`)**:
  - Reverted `frames_per_buffer` open order in `AudioCapture._open_pyaudio_capture_locked()` back to `(chunk, 0)` so Windows WASAPI loopback opens at its minimum native period.
  - Removed the `> 20 -> 10` bulk-drop block in `UDPSender._run()`, added `waited_on_empty` phase re-anchoring when waking from idle, and replaced pacing slewing with bounded 3-tier slewing (`-18%` / `-10%` / `-4%`).
- **Android Oboe 10 ms FIFO & Bluetooth `AudioTrack` Playback (`native_audio.cpp`, `AudioStreamService.kt`)**:
  - Sized non-Bluetooth Oboe streams to `max(burst * 2, 240)` in `PerformanceMode::LowLatency` and `max(burst * 3, 720)` in `PerformanceMode::None`.
  - Raised Bluetooth `AudioTrack` kernel FIFO from `80 ms` to `120 ms` (keeping `40 ms` wired and `framesPerBlock = 480`) and replaced pre-`play()` `WRITE_NON_BLOCKING` priming with post-`play()` `WRITE_BLOCKING` `primePlayingTrackFifo` (`6` BT / `2` wired blocks) on initial startup and dead-track recovery.
- **Android `JitterBuffer` Unified Callback Floor & Deadlock-Free Drift Control (`jitter_buffer.cpp`)**:
  - Raised the Bluetooth Auto floor from `60.0f` to `80.0f`, triggered a clean stream reset on Bluetooth mode changes in `setBluetoothMode()`, and enabled `mCrossfadeNextFrame` on ring underrun recovery.
  - Separated physical `callbackFloor = obsFrames + packetFrames` from displayed `targetMs`, introduced `safetyMs` and `operationalTargetMs = max(effectiveTargetMs, safetyMs)` across prebuffering and two-tier drift control (`gentleSustainMs`, `dropSamples`), disabled reorder stall for Manual `<= 15 ms` without resetting missing-packet timers on consecutive losses, and gated `mPlayingAudio` until `getOccupiedFrames() >= lowWaterFrames`.

## [1.5.4] - 2026-12-03

### Fixed
- **Windows 11 Background Timer Throttling & PC Pacing (`airspeaker-pc/src/main.py`, `network.py`, `audio_capture.py`)**:
  - Disabled Windows 11 EcoQoS & `IGNORE_TIMER_RESOLUTION` throttling via `SetProcessInformation(ProcessPowerThrottling)` and `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` so background/minimized capture stays glitch-free.
  - Added high-resolution waitable timer `_HighResSleeper` (`CreateWaitableTimerExW` with `CREATE_WAITABLE_TIMER_HIGH_RESOLUTION`) in `UDPSender._run()` and fixed `next_tick` slewing math (`q_depth >= 8` / `>= 4`) so queue backlogs drain continuously with zero drops.
  - Preferred `paFramesPerBufferUnspecified` (`(0, chunk)`) for clean native 10 ms WASAPI loopback capture.
- **Android `AudioTrack` Startup FIFO Vacuum Fix (`AudioStreamService.kt`, `native_audio.cpp`)**:
  - Primed `AudioTrack`'s internal kernel FIFO with non-blocking silence (`WRITE_NON_BLOCKING`) before `track.play()` (on both startup and dead-track recovery) using 10 ms (`480`-frame) writes so `AudioTrack` runs 1.0x hardware-clocked without draining `JitterBuffer` dry at startup.
- **Android `JitterBuffer` Prebuffer Gate, Continuous Micro-Resampling & Continuity (`jitter_buffer.h`, `jitter_buffer.cpp`, `MainActivity.kt`)**:
  - Added atomic `mPlayingAudio` gate in `readAudio()` so idle/prebuffering callbacks output silence without inflating `underrunFrames()`, opening only after `PcmRingBuffer` fills cleanly (with 96-frame startup fade-in).
  - Replaced packet-deleting Tier 2 drift trim with inaudible continuous `0.4%` linear micro-resampling (`total_frames -> total_frames - 1`), widened recovery crossfades to `128` frames, relaxed timeline skip threshold from `gap > 4` to `gap > 20 || gap < -20` so short Wi-Fi dips use Opus FEC/PLC, and surfaced `drift` counts in UI stats.

## [1.5.3] - 2026-12-02

### Added
- **Cross-Platform Settings "Buffer Size" Card & Persistence**:
  - **Desktop (Windows/macOS/Linux)**: Added live-synced **Buffer Size** control card to **Settings** tab reusing `config.json` persistence and multi-tab sync.
  - **Android**: Added `BUFFER SIZE (STABILITY / DELAY)` controls (`rgSettingsBufferMode`, `sliderSettingsTargetBuffer`) in Settings with `"airspeaker_prefs"` persistence (`buffer_mode`, `custom_buffer_ms`) across Play, Serve, Party Host, Settings, and remote `CONFIG_SYNC`.
  - **iOS**: Added `TargetBufferControlSection` to `SettingsStudioTab` and persisted `bufferTargetMs` / `bufferMode` in `UserDefaults`.

### Fixed
- **PC Sender Smooth Isochronous Pacing (`airspeaker-pc/src/network.py`)**: Raised `QUEUE_MAX_FRAMES` from `16` to `24` (`~120 ms` cushion), removed normal WASAPI burst drops (`qsize() > 20 -> 10` stall guard only), and replaced aggressive sleep skips with smooth 3-tier proportional slewing (`0.0010` / `0.0004` / `0.0`).
- **Android Bluetooth Routing & `AudioTrack` Lock-Free Playback (`AudioStreamService.kt`)**: Restored automatic `AudioTrack` routing for Bluetooth (`btConnected || ...`) with `80 ms` BT / `40 ms` wired track buffers, kept a single initial prebuffer wait before `track.play()`, and removed per-frame `AudioNative.getAdvancedStats()` JNI lock contention and mid-stream sleeps/fade dips from `startAudioTrackOutput()`.
- **Android Native Jitter Buffer Ring Scaling & Reorder Hold (`jitter_buffer.cpp`, `native_audio.cpp`)**: Fixed manual `>= 25 ms` `lowWaterFrames` clamping (`960..6144`), scaled BT auto ring up to `128 ms` (`1920..6144`) and wired auto >42 ms up to `110 ms` (`960..5280`), updated `urgentDecodeFrames`, widened Tier 2 gentle trim hysteresis (`800 ms` / `250 ms`), scaled reorder-hold `maxAheadSpan` (`4..12`, `mapCountNow < 24`, `40 ms` BT / `25 ms` wired), and sized BT Oboe streams to `max(burst * 4, 2880)`.

## [1.5.2] - 2026-12-02

### Fixed
- **Android JitterBuffer Stutter/Hitching Regression (`jitter_buffer.h`, `jitter_buffer.cpp`, `native_audio.cpp`)**:
  - **Reorder Hold Starvation Cushion & Tighter Limits**: Raised `urgentDecodeFrames` safety floor (`>= 480` frames wired except manual `<= 15 ms`, `max(obsFrames + 480, 1440)` BT auto) and tightened reorder hold (`aheadSpan <= 3`, `waitMs < 20 ms` wired / `35 ms` BT) so single-packet losses trigger Opus In-Band FEC / PLC immediately without draining the PCM ring dry.
  - **Two-Tier Drift Trimming with Hysteresis**: Separated immediate Tier 1 stall-backlog protection (`emergencyHeadroomMs`) from gentle Tier 2 sustained clock-drift trimming (`gentleHeadroomMs` sustained `>= 400 ms`, `1` packet every `150 ms` only when `begin == mExpectedSeq`), eliminating audio chops on momentary 20–30 ms Wi-Fi bursts.
  - **Auto Buffer Ring Split, Real Underrun Adaptation & Prebuffer Dropout Fix**: Restored burst-safe `720–960` frame wired Auto ring split (`15–30 ms` ring in manual `>= 25 ms`, preserving exact `10 ms` manual precision), added real PCM ring underrun adaptation (`+10 ms` per `400 ms` up to `160 ms` in Auto mode), removed hair-trigger mid-stream prebuffer re-entry (requiring `sinceLastRxMs >= 80 ms` or `mConsecutiveLosses >= 8`), elevated Android worker/receiver thread priority (`setpriority(..., -16)`), lowered decode sleep from `2 ms` to `1 ms` when packets are queued, and sized wired Oboe streams to `max(burst * 3, 480)`.
- **PC `UDPSender` Queue-Aware Pacing (`airspeaker-pc/src/network.py`)**:
  - Raised `QUEUE_MAX_FRAMES` from `10` to `16` and made `UDPSender._run()` sleep queue-aware (`q_depth >= 5` skips sleep and re-anchors; `q_depth >= 3` caps sleep to `0.5 * interval`; re-anchors when behind by `> 2 * interval`) to drain WASAPI/EQ/Opus bursts without `AudioQueue` overflow drops.

## [1.5.1] - 2026-12-02

### Fixed
- **Android Bluetooth Playback & Low-Latency Routing**: Returned Bluetooth audio playback to native C++ Oboe (`"BT • Oboe"`) trying `AAudio` (`AudioApi::Unspecified`, `SharingMode::Shared`) before falling back to `OpenSLES` (`btActive ? max(burst * 2, 1920) : max(burst * 2, 480)`), consolidated duplicate route-change callbacks onto a single `250 ms` debounce without forced reopen storms, and tightened the optional `AudioTrack` fallback buffer without draining partial zero-fill bursts.
- **Unconditional Jitter Buffer Drift Trimming & `10 ms` Slider Precision**: Moved drift trimming outside the decode loop and trimmed excess packets when exiting prebuffering so Bluetooth/sink stalls never accumulate >2000 ms delay; fixed `observeCallbackFrames()` high-water latching and separated manual (`!autoMode`) vs adaptive (`autoMode`) buffering so a `10 ms` target stays at `10.0 ms` (never clamped to `50 ms`) while `AUTO` uses a smooth `60 ms` BT floor.
- **Desktop Bluetooth Output Switching & Queue Bounds (`airspeaker-pc`)**: Added `"Auto (System Default Output)"`, monitored Windows default render endpoint changes every `1.5 s` in `_play_loop()` for seamless headset switching, prevented selecting Bluetooth Hands-Free (`HFP`) endpoints over Stereo (`A2DP`), trimmed `_pcm_queue` inside `_rx_loop()`, and honored manual delay sliders down to `10 ms` (`auto_mode` flag).
- **iOS Bluetooth Buffer Coalescing & Slider Precision (`AirSpeakeriOS`)**: Coalesced `5 ms` PCM packets into `20 ms` (`960`-frame) blocks over Bluetooth, bounded `maxQueued` strictly, avoided hard-pausing on transient micro-underruns, and applied the `60 ms` BT floor only when `bufferMode == "AUTO"`.

## [1.5.0] - 2026-12-02

### Added
- **Zero-Friction Virtual Speaker Automation (`airspeaker-pc`)**: Starting **Serve** automatically checks for the OS virtual playback sink (`AirSpeaker Virtual Speaker` / `CABLE Input` on Windows, `AirSpeaker_Sink` on Linux, `BlackHole 2ch` on macOS), silently installs/provisions it if missing, activates virtual output routing automatically (`use_virtual_speaker` enabled by default), and reliably restores the physical output device on stop or exit.
- **Smart Network & Device Defaults (`airspeaker-pc`)**: Automatically ranks and selects active UP adapters (Wi-Fi / Hotspot / USB Tethering first, then UP Ethernet) and default playback/loopback devices.
- **Unified Dark Studio UI Redesign (Desktop, Android, iOS)**: Clean flat-card dark studio theme (`#0F131A` background, `#171C26` cards, `#262F3F` 1px borders, `#5B9CF6` accent, `#3DD68C` live state, `#F26D6D` alert/stop), streamlined pill tab bar and single-line status header, uncluttered Party Chooser / Host (side-by-side IP+QR & 1-click Kick) / Join (Active Hosts cards & collapsible Extend Party repeater), and a collapsible **Advanced** section in Settings.

### Changed
- **Codebase Cleanup & Dead Code Removal**: Removed leftover microphone-streaming UI/routing remnants, legacy `PhoneSpeaker` string references, unused helper methods/scripts, and stale build/dump artifacts while keeping UDP ports `5004` and `5005` wire-compatible.

## [1.4.0] - 2026-12-01
### Fixed
- **Android Native C++ Audio Restoration (`native_audio.h`, `native_audio.cpp`, `jitter_buffer.cpp`)**:
  - Removed `oboe::SharingMode::Exclusive` (fixes silent MMAP output on Android 14–17 Pixel/Xiaomi/custom ROM HALs and `MIX_WITH_OTHERS` conflicts); always uses `SharingMode::Shared` with allocated session ID and burst-safe stream buffer floors.
  - Added `SO_REUSEPORT` to UDP audio socket setup and moved `mJitterBuffer.start()` before `openOboeStream()` / `onRouteChanged()` so `reset()` never wipes `mObservedCallbackFrames`.
  - Replaced single-IP `mAllowedSenderIpv4` filter with a lock-free 8-IPv4 whitelist (`mAllowedSenderIpv4List`) supporting multi-adapter PCs.
  - Fixed `JitterBuffer::reset()` PPS/receive timestamp reset, updated `mCurrentRxPps` every 250 ms (with immediate non-zero initial rate), enforced `lowWaterFrames` floor (`1920` BT / `720` wired), fixed `mIsPrebuffering` ring double-counting, and clamped `mPacketDurationMs` to `[2.5, 60.0]` ms.
- **Android Kotlin Playback, Multi-IP & Local Pref Isolation (`AudioStreamService.kt`, `ControlChannel.kt`, `MainActivity.kt`)**:
  - Fixed `startAudioTrackOutput()` prebuffer deadlock (`minOf(framesPerBlock, 480)`) and removed per-frame `getAdvancedStats()` / `getStats()` JNI lock contention in the write loop.
  - Added automatic Oboe -> AudioTrack fallback + Toast notification on `nativeStart` failure, persisted phone-local audio prefs (`audio_output_engine`, `enable_audio_effects`, `exclusive_audio_mode`, `stop_on_headset_disconnect`) in `airspeaker_prefs`, and stopped remote `CONFIG_SYNC` from overwriting them.
  - Added `allIps` to `DiscoveredServer`, parsed `ips` from `PC_ANNOUNCE` / `BEACON`, and passed comma-separated IP whitelists to `AudioNative.safeSetAllowedSenderIp`.
- **iOS Multi-IP & Audio Session Stability (`AirSpeakerEngine.swift`)**:
  - Added `allIps` to `DiscoveredServer` and `atomicAllowedSenderIps` lock-protected set in `runAudioRxLoop`, stopped remote `CONFIG_SYNC` from overwriting iOS-local session/engine prefs (now persisted in `UserDefaults`), and re-asserted `playerNode.volume` on start/route/config changes.
- **PC Python Capture, Multi-Adapter Routing & Volume Isolation (`network.py`, `ui.py`, `audio_capture.py`)**:
  - Added `"ips"` to `ControlListener._build_announce_payload()` and `/24`-matching adapter socket binding in `UDPSender`.
  - Eliminated double volume attenuation (`UDPSender` transmits unity gain `1.0` while serving), prevented OS speaker mute/zero-volume from silencing the phone when serving without Virtual Speaker, removed phone-local hardware keys from PC `CONFIG_SYNC`, added 250 ms settle + 100% unmute + stereo capture selection when activating Virtual Speaker, and force-refreshed adapters in `_check_target_server_ownership()`.

## [1.3.3] - 2026-12-01
### Fixed
- **Windows CI Hang & Workflow Hardening**:
  - Mocked hardware audio sinks in UDP receiver tests and skipped real WASAPI loopback opens on headless CI in `verify_pc.py`, added a 60-second `faulthandler` watchdog and flushed output, fixed `opus_get_version_string` `restype = ctypes.c_char_p` in `get_opus.py`, and added job timeouts + `PYTHONUNBUFFERED=1` in `build_apple.yml`.
- **Android Bluetooth Audio & Reorder-Hold Jitter Buffer**:
  - Upgraded `JitterBuffer::processPackets()` with a reorder-hold check (preventing false packet loss and PLC glitches during 2.4 GHz Wi-Fi/BT coexistence delays), `40 ms` BT low-water / `85 ms` target floor, and crossfaded drift trims (`mCrossfadeNextFrame`), plus `testBluetoothReorderHoldNoFalseLoss()`.
  - Updated `AudioStreamService.kt` to filter media Bluetooth routes (`isBluetoothMediaDeviceType`, excluding call-only `TYPE_BLUETOOTH_SCO`), use `20 ms` (`960`-frame) BT `AudioTrack` blocks, wait for decoded PCM before `track.play()`, prevent overlapping `AudioTrack` threads via `audioTrackGeneration`, and guard all `AudioNative` JNI calls.
- **iOS Bluetooth `AVAudioSession` Fix**:
  - Removed invalid `.allowBluetoothA2DP` option from `.playback` category in `AirSpeakerEngine.setupAudioSession()` (preventing `OSStatus -50` from aborting sample rate, IO buffer duration, and `setActive(true)`).
- **PC Bluetooth Playback & Capture**:
  - Expanded Bluetooth endpoint keyword detection in `audio_output.py`, sized BT output sink buffers to `40 ms`, added a 4-packet wrap-safe sequence reorder map in `_rx_loop()`, coalesced `5 ms` frames into `20 ms` BT writes in `_play_loop()`, and added `frames_per_buffer=0` fallback in `audio_capture.py`.

## [1.3.2] - 2026-11-30
### Fixed
- **Android EQ & Service Thread Safety**:
  - Rewrote `loadSavedEqIntoNative()` to read flat `AirSpeakerEQ` keys (`${ctxKey}_enabled`, `${ctxKey}_band_0..4`, `universal_apply_rx/tx`), added outbound EQ loading in `startServingInternalAudio()`, guarded all `AudioNative.native*` calls with `AudioNative.isNativeLoaded`, and fixed `startAudioTrackOutput()` prebuffer wait + thread-owned `finally` cleanup.
  - Fixed `pushLiveEqFromSliders()` context gating in `MainActivity`, marked `ControlChannel` IP cache fields `@Volatile`, and cleaned up unused locals/imports in `InternalAudioStreamer`.
- **Android C++ & JNI Stability**:
  - Fixed `mEqUserEnabled` atomic race in `recomputeEqualizerForSampleRate()`, reset EQ/limiter state on `NativeAudioEngine::start()`, skipped biquad math when `wetMix <= 0.0`, and moved `engineToStop->stop()` outside `gEngineMutex` in `nativeStop()`.
- **iOS Route Change, TX EQ & Info.plist**:
  - Fixed `handleEngineConfigChange()` main-thread `isAudioPlaying` check and prebuffer reset, applied `applyAudioSessionMode()` on `CONFIG_SYNC`, aligned `effectiveTargetMs` BT floor to `100 ms`, upgraded `processInt16Samples()` to smooth ~12 ms crossfade + peak envelope limiter, and added `NSMicrophoneUsageDescription` + `AVKit.framework`.
- **PC COM Thread Safety, Volume Sync, Virtual Device Dedup & Updater**:
  - Added `_COM_LOCK` and paired `CoUninitialize()` in `win_volume.py`, eliminated double volume attenuation in `ui.py`, deduplicated `detect_virtual_devices()` by `(name_lower, max_out > 0)`, hardened `updater.py` against TarSlip symlinks/prefix bypasses with backup rollback, and aligned `install_linux.sh` with `virtual_device.py`.

## [1.3.1] - 2026-11-30
### Fixed
- **Android & iOS Equalizer DSP Overhaul**:
  - Removed hidden `+6 dB` `LoudnessEnhancer` distortion from Android `AudioStreamService`; renamed `switchAudioFx` to `"Allow System Audio Effects (Dolby / Wavelet)"` and switched to proper `ACTION_OPEN_AUDIO_EFFECT_CONTROL_SESSION` / `ACTION_CLOSE_AUDIO_EFFECT_CONTROL_SESSION` broadcasts.
  - Upgraded C++ `NativeAudioEngine`, Kotlin `InternalAudioStreamer`, and Swift `Swift5BandBiquadDSP` with sample-rate-aware biquads, automatic positive-boost headroom scaling, stereo-linked smooth peak envelope limiting (replacing raw `tanh` clipping), and click-free ~12 ms wet/dry EQ crossfades.
  - Eliminated thread data races on `mEqZ1`/`mEqZ2` (`mEqResetPending` atomic flag), debounced EQ slider SharedPreferences writes, and fixed `party_join` / `party_host` EQ context selection.
- **Bluetooth Earphone Hot-Plug & Playback Stability**:
  - Added automatic `AudioTrack` `ERROR_DEAD_OBJECT` / `ERROR_INVALID_OPERATION` recovery, `OnRoutingChangedListener`, `LE_AUDIO_CONNECTION_STATE_CHANGED` handling, and BT-safe `JitterBuffer` `80 ms` low-water / `110 ms` target floor.
  - Added `AVAudioEngineConfigurationChange` observer and `100 ms` BT buffer floor on iOS.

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
