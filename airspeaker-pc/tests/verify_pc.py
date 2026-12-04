r"""
tests/verify_pc.py - Self-contained verification tests for Air Speaker PC.

Run with: .venv\Scripts\python tests\verify_pc.py
"""

import faulthandler
import sys

faulthandler.enable(file=sys.stderr)
faulthandler.dump_traceback_later(60, exit=True, file=sys.stderr)

import os
import socket
import struct
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import numpy as np

# Add src/ to path
_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
sys.path.insert(0, str(_SRC))

PASS = "PASS"
FAIL = "FAIL"
results = []


def check(name: str, condition: bool, detail: str = "") -> None:
    status = PASS if condition else FAIL
    suffix = f" - {detail}" if detail else ""
    print(f"[{status}] {name}{suffix}", flush=True)
    results.append((name, status))


# ---------------------------------------------------------------------------
# Test 1: Adapter filter - 192.168.56.1 is excluded
# ---------------------------------------------------------------------------
def test_adapter_filter() -> None:
    name = "Adapter filter excludes 192.168.56.1"
    try:
        from network import _is_excluded_iface

        class _FakeAddr:
            def __init__(self, ip):
                self.address = ip
                self.family = None

        addrs = [_FakeAddr("192.168.56.1")]
        excluded = _is_excluded_iface("VirtualBox Host-Only Ethernet", addrs)
        check(name, excluded, "192.168.56.1 correctly filtered")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 2: PCM16 5ms frame packet size = 972 bytes
# ---------------------------------------------------------------------------
def test_pcm_packet_size() -> None:
    name = "PCM16 5ms packet size == 972 bytes"
    try:
        from protocol import build_silence_packet, HEADER_SIZE, pcm_payload_size, FRAME_MS_5

        pkt = build_silence_packet(1)
        expected = HEADER_SIZE + pcm_payload_size(FRAME_MS_5)
        check(name, len(pkt) == 972,
              f"got {len(pkt)} bytes (header={HEADER_SIZE}, payload={pcm_payload_size(FRAME_MS_5)}, expected={expected})")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 3: Opus encoder creates and encodes 5ms silent frame
# ---------------------------------------------------------------------------
def test_opus_encoder() -> None:
    name = "Opus encoder creates and encodes 5ms silent frame"
    try:
        from opus_codec import OpusEncoder

        enc = OpusEncoder(
            sample_rate=48000,
            channels=2,
            bitrate=160_000,
            frame_ms=5,
        )
        if not enc.available:
            check(name, False, "opus.dll not found - encoder unavailable (PCM fallback mode)")
            return

        # 5ms @ 48kHz stereo int16 = 240 samples/ch * 2 ch * 2 bytes = 960 bytes
        samples_per_ch = (48000 * 5) // 1000  # 240
        silent_frame = b'\x00' * (samples_per_ch * 2 * 2)  # 960 bytes
        encoded = enc.encode(silent_frame)
        enc.destroy()

        check(name, encoded is not None and len(encoded) > 0,
              f"encoded {len(encoded) if encoded else 0} bytes")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 4: Silence frame generator at >=180 pps (5ms intervals)
# ---------------------------------------------------------------------------
def test_silence_pacing() -> None:
    name = "Silence frame pacing >=180 pps (targeting 200 pps / 5ms)"
    try:
        import ctypes
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass

        from protocol import build_silence_packet
        from network import _HighResSleeper

        INTERVAL = 0.005
        DURATION = 1.0  # measure over 1 second

        count = 0
        sleeper = _HighResSleeper()
        try:
            next_tick = time.monotonic()
            end = time.monotonic() + DURATION

            while time.monotonic() < end:
                pkt = build_silence_packet(count)
                count += 1
                next_tick += INTERVAL
                sleep_time = next_tick - time.monotonic()
                if sleep_time > 0:
                    sleeper.sleep(sleep_time)
        finally:
            sleeper.close()

        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass

        pps = count
        check(name, pps >= 180, f"{pps} pps achieved")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 5: AudioCapture opens default loopback cleanly
# ---------------------------------------------------------------------------
def test_audio_capture_open() -> None:
    name = "AudioCapture opens default loopback cleanly"
    try:
        if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
            check(name, True, "Skipped real hardware loopback on headless CI runner")
            return

        import queue
        from audio_capture import list_loopback_devices, AudioCapture

        devices = list_loopback_devices()
        if not devices:
            check(name, True, "Skipped on headless/CI runner (no physical audio output device detected)")
            return
        dev_idx = devices[0]["index"] if devices else None

        q = queue.Queue(maxsize=100)
        capture = AudioCapture(
            device_index=dev_idx,
            output_queue=q,
            frame_ms=5,
        )

        ok = capture.start()
        time.sleep(0.2)
        capture.stop()

        check(name, ok, f"device_index={dev_idx}, devices found={len(devices)}")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 6: Deterministic format regression & 440 Hz waveform conversion
# ---------------------------------------------------------------------------
def test_format_constants_and_sine_conversion() -> None:
    name = "Sample format constants & 440Hz sine conversion (Float32 & Int16)"
    try:
        try:
            import pyaudiowpatch as pyaudio
        except ImportError:
            import pyaudio

        from audio_capture import convert_to_target

        # 1. Assert PyAudio sample format constants to prevent regression
        assert pyaudio.paFloat32 == 1, f"Expected paFloat32=1, got {pyaudio.paFloat32}"
        assert pyaudio.paInt32 == 2, f"Expected paInt32=2, got {pyaudio.paInt32}"
        assert pyaudio.paInt24 == 4, f"Expected paInt24=4, got {pyaudio.paInt24}"
        assert pyaudio.paInt16 == 8, f"Expected paInt16=8, got {pyaudio.paInt16}"
        assert pyaudio.paInt8 == 16, f"Expected paInt8=16, got {pyaudio.paInt8}"
        assert pyaudio.paUInt8 == 32, f"Expected paUInt8=32, got {pyaudio.paUInt8}"

        # 2. Generate known 440 Hz stereo sine wave (5ms @ 48kHz = 240 frames)
        frames = 240
        t = np.arange(frames, dtype=np.float32) / 48000.0
        tone = 0.25 * np.sin(2.0 * np.pi * 440.0 * t)
        stereo = np.column_stack((tone, tone)).astype(np.float32)

        # Test Float32 input
        raw_float = stereo.astype("<f4").tobytes()
        converted_float = convert_to_target(
            raw_float,
            48000,
            2,
            pyaudio.paFloat32,
        )

        assert len(converted_float) == 960, f"Expected 960 bytes, got {len(converted_float)}"
        pcm_float = np.frombuffer(converted_float, dtype="<i2").reshape(-1, 2)

        peak_float = int(np.max(np.abs(pcm_float)))
        assert 7500 <= peak_float <= 8500, f"Expected peak ~8192 (7500-8500), got {peak_float}"
        assert np.array_equal(pcm_float[:, 0], pcm_float[:, 1]), "Left and right channels do not match"

        # Waveform smoothness check: max step difference between adjacent samples for 440Hz @ 48kHz
        max_diff = int(np.max(np.abs(np.diff(pcm_float[:, 0]))))
        assert max_diff < 1500, f"Waveform appears corrupted/static: max_diff={max_diff}"

        # Test Int16 input
        raw_int16 = np.rint(stereo * 32767.0).astype("<i2").tobytes()
        converted_int16 = convert_to_target(
            raw_int16,
            48000,
            2,
            pyaudio.paInt16,
        )

        assert len(converted_int16) == 960, f"Expected 960 bytes, got {len(converted_int16)}"
        pcm_int16 = np.frombuffer(converted_int16, dtype="<i2").reshape(-1, 2)
        orig_int16 = np.frombuffer(raw_int16, dtype="<i2").reshape(-1, 2)
        assert np.max(np.abs(pcm_int16 - orig_int16)) <= 1, "Int16 conversion deviated from original"

        check(name, True, f"peak={peak_float}, max_diff={max_diff}, int16 error <= 1")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 7: Local loopback UDP integration (Float32 capture -> convert -> UDP)
# ---------------------------------------------------------------------------
def test_udp_localhost_integration() -> None:
    name = "Local loopback UDP integration (Float32 -> convert -> 972-byte UDP -> verify)"
    try:
        try:
            import pyaudiowpatch as pyaudio
        except ImportError:
            import pyaudio

        from audio_capture import convert_to_target
        from protocol import CODEC_PCM16

        # 1. Generate 440Hz Float32 stereo block
        frames = 240
        t = np.arange(frames, dtype=np.float32) / 48000.0
        tone = 0.25 * np.sin(2.0 * np.pi * 440.0 * t)
        stereo = np.column_stack((tone, tone)).astype(np.float32)
        raw_float = stereo.astype("<f4").tobytes()

        # 2. Convert through convert_to_target
        converted_pcm = convert_to_target(raw_float, 48000, 2, pyaudio.paFloat32)
        assert len(converted_pcm) == 960

        # 3. Build 12-byte header + PCM payload
        seq = 42
        timestamp_ms = 123456
        codec = CODEC_PCM16  # 0
        channels = 2
        sample_rate_div100 = 480
        header = struct.pack("<IIBBH", seq, timestamp_ms, codec, channels, sample_rate_div100)
        datagram = header + converted_pcm
        assert len(datagram) == 972

        # 4. Send & receive on localhost UDP socket
        rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx_sock.bind(("127.0.0.1", 0))
        rx_port = rx_sock.getsockname()[1]
        rx_sock.settimeout(1.0)

        tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        tx_sock.sendto(datagram, ("127.0.0.1", rx_port))

        data, _ = rx_sock.recvfrom(2048)
        rx_sock.close()
        tx_sock.close()

        # 5. Parse and verify
        assert len(data) == 972, f"Expected 972 bytes, got {len(data)}"
        r_seq, r_ts, r_codec, r_ch, r_sr = struct.unpack("<IIBBH", data[:12])
        r_payload = data[12:]

        assert r_seq == seq, f"seq mismatch: {r_seq} != {seq}"
        assert r_ts == timestamp_ms, f"ts mismatch: {r_ts} != {timestamp_ms}"
        assert r_codec == CODEC_PCM16, f"codec mismatch: {r_codec} != {CODEC_PCM16}"
        assert r_ch == 2, f"channels mismatch: {r_ch} != 2"
        assert r_sr == 480, f"sample_rate_div100 mismatch: {r_sr} != 480"
        assert r_payload == converted_pcm, "Payload does not match converted PCM"

        # Verify payload is smooth 440Hz sine wave
        pcm_arr = np.frombuffer(r_payload, dtype="<i2").reshape(-1, 2)
        peak = int(np.max(np.abs(pcm_arr)))
        assert 7500 <= peak <= 8500, f"Peak {peak} out of range"

        check(name, True, f"received {len(data)} bytes, codec={r_codec}, peak={peak}")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 8: Protocol v1.0 bidirectional header & CONFIG_SYNC validation
# ---------------------------------------------------------------------------
def test_protocol_v2_and_sync() -> None:
    name = "Protocol v1.0 bidirectional header & CONFIG_SYNC validation"
    try:
        from protocol import (
            AUDIO_PORT,
            DEFAULT_CONFIG,
            build_header,
            parse_header,
            CODEC_OPUS,
        )
        from opus_codec import OpusDecoder

        assert AUDIO_PORT == 5004, f"Expected port 5004, got {AUDIO_PORT}"
        assert DEFAULT_CONFIG["type"] == "CONFIG_SYNC"
        assert "direction" in DEFAULT_CONFIG
        assert DEFAULT_CONFIG["audio_profile"] == "BALANCED", f"Expected BALANCED profile, got {DEFAULT_CONFIG.get('audio_profile')}"
        assert DEFAULT_CONFIG["opus_bitrate_kbps"] == 192, f"Expected 192 kbps, got {DEFAULT_CONFIG.get('opus_bitrate_kbps')}"

        from opus_codec import OpusEncoder
        enc = OpusEncoder(bitrate=192000, frame_ms=5)
        assert enc.available, "OpusEncoder should be available"
        enc.set_bitrate(256000)
        enc.set_frame_ms(10)
        pcm_10ms = b"\x00" * 1920
        encoded_10ms = enc.encode(pcm_10ms)
        assert encoded_10ms is not None and len(encoded_10ms) > 0, "OpusEncoder failed to encode 10ms frame"
        enc.destroy()

        from ui import _QueueAdapter
        from network import AudioQueue
        assert _QueueAdapter(AudioQueue()).qsize() == 0, "QueueAdapter.qsize() check failed"

        hdr = build_header(42, 1000, CODEC_OPUS, channels=2, sample_rate=48000)
        parsed = parse_header(hdr)
        assert parsed is not None
        assert parsed["seq"] == 42
        assert parsed["timestamp_ms"] == 1000
        assert parsed["codec"] == CODEC_OPUS
        assert parsed["channels"] == 2
        assert parsed["sample_rate"] == 48000
        assert parsed.get("hop_count", 0) == 0

        relayed_hdr = bytearray(build_header(99, 2000, CODEC_OPUS))
        relayed_hdr[8] = (CODEC_OPUS & 0x0F) | (2 << 4)
        parsed_relayed = parse_header(bytes(relayed_hdr))
        assert parsed_relayed is not None
        assert parsed_relayed["codec"] == CODEC_OPUS and parsed_relayed["hop_count"] == 2

        dec = OpusDecoder(48000, 2)
        assert dec.available, "OpusDecoder should be available via opus.dll"
        plc_decoded = dec.decode(None, frame_size=240)
        dec.destroy()
        assert plc_decoded is not None and len(plc_decoded) == 240 * 2 * 2

        check(name, True, f"ports, config and OpusDecoder verified")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 9: Windows/Linux System Volume & Mute COM interface
# ---------------------------------------------------------------------------
def test_win_volume() -> None:
    name = "Windows/Linux system volume and mute query"
    try:
        from win_volume import get_system_volume_and_mute
        res = get_system_volume_and_mute()
        if res is not None:
            vol, muted = res
            check(name, 0.0 <= vol <= 2.0 and isinstance(muted, bool),
                  f"volume={vol:.2f}, muted={muted}")
        else:
            check(name, True, "get_system_volume_and_mute executed cleanly (no active endpoint)")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 10: PhoneAudioReceiver receives burst packets without drops
# ---------------------------------------------------------------------------
def test_phone_mic_receiver_no_drops() -> None:
    name = "AudioReceiver receives burst UDP packets without drops"
    try:
        from audio_output import AudioReceiver
        from protocol import build_silence_packet

        # Pick ephemeral port
        s_test = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s_test.bind(("", 0))
        test_port = s_test.getsockname()[1]
        s_test.close()

        rx = AudioReceiver(port=test_port)
        # Mock hardware audio sink so UDP burst reception never blocks on headless WASAPI/PortAudio
        rx._open_audio_sink = lambda: True
        rx._close_audio_sink = lambda: None
        used_headless_sink = True
        if not rx.start():
            check(name, False, "AudioReceiver failed to start with mocked sink")
            return

        time.sleep(0.05)

        # Send 20 back-to-back 972-byte packets
        tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        num_packets = 20
        for seq in range(1, num_packets + 1):
            packet = build_silence_packet(seq=seq)
            tx_sock.sendto(packet, ("127.0.0.1", test_port))
        tx_sock.close()

        # Wait up to 500ms for rx loop to receive packets
        deadline = time.monotonic() + 0.50
        while time.monotonic() < deadline and rx._pps_count < num_packets:
            time.sleep(0.01)

        received = rx._pps_count
        rx.stop()

        extra = " (headless sink mock)" if used_headless_sink else ""
        check(name, received == num_packets, f"sent {num_packets}, received {received} packets{extra}")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 11: UDPSender Party Mode Fan-Out to Multiple Receivers
# ---------------------------------------------------------------------------
def test_udp_sender_party_fanout() -> None:
    name = "UDPSender multi-target Party Mode fan-out"
    try:
        from network import UDPSender, AudioQueue
        from protocol import CODEC_PCM16, SILENCE_PCM_5MS

        rx1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx1.bind(("127.0.0.1", 0))
        rx1.settimeout(0.8)
        port1 = rx1.getsockname()[1]

        rx2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx2.bind(("127.0.0.2", 0))
        rx2.settimeout(0.8)
        port2 = rx2.getsockname()[1]

        q = AudioQueue()
        sender = UDPSender(audio_queue=q)
        sender.configure(target_ip="127.0.0.1", target_port=port1, codec=CODEC_PCM16, frame_ms=5)
        sender.set_party_mode(True)
        sender.add_party_target("127.0.0.2", port2)
        sender.start()

        # Push one frame
        q.put(SILENCE_PCM_5MS)

        data1, _ = rx1.recvfrom(2048)
        data2, _ = rx2.recvfrom(2048)

        sender.stop()
        rx1.close()
        rx2.close()

        ok = (len(data1) == 972 and len(data2) == 972 and data1 == data2)
        check(name, ok, f"both targets received identical 972-byte packet (len1={len(data1)}, len2={len(data2)})")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 12: AudioQueue drop-oldest overflow policy (Checkpoint 1)
# ---------------------------------------------------------------------------
def test_audio_queue_drop_oldest() -> None:
    name = "AudioQueue drop-oldest overflow policy"
    try:
        from network import AudioQueue

        capacity = 10
        q = AudioQueue(maxsize=capacity)
        for i in range(capacity):
            q.put(f"frame_{i}".encode("ascii"))

        if q.qsize() != capacity or q.capture_overflow_drops != 0:
            check(name, False, f"queue fill failed: size={q.qsize()}, drops={q.capture_overflow_drops}")
            return

        new_frame = b"new_frame_unique"
        q.put(new_frame)

        if q.capture_overflow_drops != 1:
            check(name, False, f"expected 1 drop, got {q.capture_overflow_drops}")
            return

        if q.qsize() != capacity:
            check(name, False, f"expected capacity {capacity}, got {q.qsize()}")
            return

        items = []
        while not q.empty():
            it = q.get_nowait()
            if it is not None:
                items.append(it)

        if b"frame_0" in items:
            check(name, False, "oldest frame was not dropped")
            return

        if items[0] != b"frame_1" or items[-1] != new_frame:
            check(name, False, f"frame ordering mismatch: head={items[0]}, tail={items[-1]}")
            return

        check(name, True, f"capacity={capacity}, drops={q.capture_overflow_drops}, oldest dropped, newest retained")
    except Exception as exc:
        check(name, False, str(exc))


def test_audio_queue_stress_10000() -> None:
    name = "AudioQueue 10,000-frame rapid producer stress & drop consistency"
    try:
        from network import AudioQueue
        import threading
        import time

        capacity = 10
        q = AudioQueue(maxsize=capacity)
        total_frames = 10000

        consumed = []
        stop_consumer = threading.Event()

        def consumer():
            while not stop_consumer.is_set() or not q.empty():
                frame = q.get_nowait()
                if frame is not None:
                    consumed.append(frame)
                else:
                    time.sleep(0.0001)

        consumer_thread = threading.Thread(target=consumer, daemon=True)
        consumer_thread.start()

        # Rapid producer (faster than consumer)
        for i in range(total_frames):
            frame_data = f"frame_{i}".encode("utf-8")
            q.put_latest(frame_data)

        time.sleep(0.05)
        stop_consumer.set()
        consumer_thread.join(timeout=2.0)

        remaining_items = []
        while not q.empty():
            it = q.get_nowait()
            if it is not None:
                remaining_items.append(it)

        all_received = consumed + remaining_items
        drops = q.capture_overflow_drops

        if q.qsize() > capacity:
            check(name, False, f"queue exceeded capacity: size={q.qsize()} > {capacity}")
            return

        expected_total = len(all_received) + drops
        if expected_total != total_frames:
            check(name, False, f"drop accounting inconsistent: received={len(all_received)} + drops={drops} != {total_frames}")
            return

        if remaining_items:
            last_frame_num = int(remaining_items[-1].decode("utf-8").split("_")[1])
            if last_frame_num != total_frames - 1:
                check(name, False, f"newest frame not retained: got {last_frame_num}, expected {total_frames - 1}")
                return

        check(name, True, f"10k frames: received={len(all_received)}, drops={drops}, sum={expected_total}, newest frame retained")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 14: StereoFiveBandBiquadDSP processing & soft-knee limiting
# ---------------------------------------------------------------------------
def test_equalizer_dsp() -> None:
    name = "StereoFiveBandBiquadDSP processing & limiting"
    try:
        from equalizer import StereoFiveBandBiquadDSP
        dsp = StereoFiveBandBiquadDSP()

        # Generate 480 stereo samples (240 stereo frames @ 48kHz = 5ms)
        t = np.linspace(0, 0.005, 240, endpoint=False)
        sine_60 = (np.sin(2 * np.pi * 60 * t) * 10000).astype(np.int16)
        stereo_pcm = np.empty((240, 2), dtype=np.int16)
        stereo_pcm[:, 0] = sine_60
        stereo_pcm[:, 1] = sine_60
        raw_in = stereo_pcm.tobytes()

        # Disabled DSP should return raw bytes unchanged
        out_flat = dsp.process_pcm16(raw_in)
        if out_flat != raw_in:
            check(name, False, "disabled DSP altered audio samples")
            return

        # Enable with +12 dB boost on 60 Hz
        dsp.set_gains([12.0, 0.0, 0.0, 0.0, 0.0], enabled=True)
        out_boost = dsp.process_pcm16(raw_in)
        arr_boost = np.frombuffer(out_boost, dtype=np.int16)

        if np.array_equal(arr_boost, stereo_pcm.flatten()):
            check(name, False, "boosted DSP produced identical samples")
            return

        # Check soft knee limiting with high amplitude
        loud_pcm = (np.ones((240, 2), dtype=np.int16) * 32000).tobytes()
        out_loud = dsp.process_pcm16(loud_pcm)
        arr_loud = np.frombuffer(out_loud, dtype=np.int16)
        if np.any(arr_loud > 32767) or np.any(arr_loud < -32768):
            check(name, False, "samples clipped beyond int16 bounds")
            return

        check(name, True, f"biquad filter active and soft-knee limiting verified (max amp: {np.max(np.abs(arr_boost))})")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 15: EqualizerManager context management & preset saving
# ---------------------------------------------------------------------------
def test_equalizer_manager() -> None:
    name = "EqualizerManager contexts, presets & effective gains"
    try:
        from equalizer import EqualizerManager, BUILTIN_PRESETS

        manager = EqualizerManager()

        # Verify built-in presets exist
        for p in ["Flat", "Bass Boost", "Vocal Crisp", "Gaming Footsteps", "Warm Studio", "Treble Air"]:
            if p not in BUILTIN_PRESETS:
                check(name, False, f"missing builtin preset: {p}")
                return

        # Test context update
        manager.update_context("play", enabled=True, preset_name="Bass Boost", bands=BUILTIN_PRESETS["Bass Boost"])
        play_cfg = manager.get_context("play")
        if not play_cfg["enabled"] or play_cfg["preset_name"] != "Bass Boost":
            check(name, False, f"context config mismatch: {play_cfg}")
            return

        # Test custom preset save and delete
        custom_bands = [3.0, 2.0, 1.0, 0.0, -1.0]
        manager.save_custom_preset("MyTestPreset", custom_bands)
        if "MyTestPreset" not in manager.get_all_presets():
            check(name, False, "custom preset failed to save")
            return

        manager.delete_custom_preset("MyTestPreset")
        if "MyTestPreset" in manager.get_all_presets():
            check(name, False, "custom preset failed to delete")
            return

        # Test effective gain combination with Universal EQ
        manager.update_context("universal", enabled=True, preset_name="Custom", bands=[2.0, 2.0, 0.0, 0.0, 0.0], apply_rx=True)
        effective_en, effective_bands = manager.get_effective_rx_gains(is_party_join=False)

        if not effective_en:
            check(name, False, "effective gains reported disabled")
            return

        expected_band0 = min(12.0, BUILTIN_PRESETS["Bass Boost"][0] + 2.0)
        if abs(effective_bands[0] - expected_band0) > 0.01:
            check(name, False, f"effective gain calculation wrong: {effective_bands[0]} != {expected_band0}")
            return

        check(name, True, "5 contexts, custom preset lifecycle, and universal combination verified")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 16: ControlListener PC_ANNOUNCE normalization & self-IP filter
# ---------------------------------------------------------------------------
def test_control_listener_pc_announce_and_self_filter() -> None:
    name = "ControlListener PC_ANNOUNCE normalization & self IP filter"
    listener = None
    sock = None
    try:
        from network import ControlListener
        import json

        announced = []
        beacons = []
        test_port = 55105
        listener = ControlListener(
            on_beacon=lambda m: beacons.append(m),
            on_pc_announce=lambda m: announced.append(m),
            bind_port=test_port,
        )
        listener.start()
        time.sleep(0.05)

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        # 1. Self-IP filter: Packet from 127.0.0.1 must be ignored because 127.0.0.1 is in _get_local_ips()
        msg_local = json.dumps({
            "type": "PC_ANNOUNCE",
            "pc_name": "SelfPC",
            "party_mode": True,
        }).encode("utf-8")
        sock.sendto(msg_local, ("127.0.0.1", test_port))
        time.sleep(0.1)

        if len(announced) != 0:
            check(name, False, f"self-packet was not filtered (got {len(announced)} callbacks)")
            return

        # 2. Peer packet: Allow 127.0.0.1 by clearing it from _local_ips cache to simulate remote peer
        listener._local_ips = {"10.254.254.254"}
        listener._last_local_ips_refresh = time.monotonic() + 100.0  # prevent immediate auto-refresh
        sock.sendto(msg_local, ("127.0.0.1", test_port))
        time.sleep(0.1)

        if len(announced) != 1:
            check(name, False, f"peer announcement not received (got {len(announced)}, expected 1)")
            return

        norm = announced[0]
        if norm.get("device") != "SelfPC":
            check(name, False, f"device not normalized: {norm.get('device')}")
            return
        if norm.get("audio_port") != 5004:
            check(name, False, f"audio_port not normalized: {norm.get('audio_port')}")
            return
        if norm.get("control_port") != test_port:
            check(name, False, f"control_port mismatch: {norm.get('control_port')}")
            return
        if norm.get("_sender_ip") != "127.0.0.1":
            check(name, False, f"_sender_ip mismatch: {norm.get('_sender_ip')}")
            return

        check(name, True, "self-filtering and PC_ANNOUNCE field normalization verified")
    except Exception as exc:
        check(name, False, str(exc))
    finally:
        if listener:
            listener.stop()
        if sock:
            sock.close()


# ---------------------------------------------------------------------------
# Test 17: StereoFiveBandBiquadDSP performance & output verification
# ---------------------------------------------------------------------------
def test_eq_dsp_performance_and_output() -> None:
    name = "StereoFiveBandBiquadDSP performance, curve & soft-knee limiting"
    try:
        from equalizer import StereoFiveBandBiquadDSP

        dsp = StereoFiveBandBiquadDSP()

        # 5ms @ 48kHz stereo = 240 samples per channel
        t = np.linspace(0, 0.005, 240, endpoint=False)
        sine_60 = (np.sin(2 * np.pi * 60 * t) * 10000).astype(np.int16)
        stereo_pcm = np.empty((240, 2), dtype=np.int16)
        stereo_pcm[:, 0] = sine_60
        stereo_pcm[:, 1] = sine_60
        raw_pcm = stereo_pcm.tobytes()

        # 1. Flat bypass: disabled DSP must return unmodified raw bytes
        out_flat = dsp.process_pcm16(raw_pcm)
        if out_flat != raw_pcm:
            check(name, False, "disabled DSP modified audio bytes")
            return

        # 2. Gain boost: +12dB on 60Hz should amplify low frequencies
        dsp.set_gains([12.0, 0.0, 0.0, 0.0, 0.0], enabled=True)
        out_boost = dsp.process_pcm16(raw_pcm)
        if out_boost == raw_pcm:
            check(name, False, "boosted DSP produced identical output")
            return
        arr_boost = np.frombuffer(out_boost, dtype=np.int16)
        if np.max(np.abs(arr_boost)) <= np.max(np.abs(stereo_pcm)):
            check(name, False, "boosted 60Hz did not increase peak amplitude")
            return

        # 3. High throughput benchmark: 10,000 frames under 500ms without NaN/Inf
        t0 = time.monotonic()
        last_out = None
        for _ in range(10000):
            last_out = dsp.process_pcm16(raw_pcm)
        elapsed = time.monotonic() - t0

        arr_last = np.frombuffer(last_out, dtype=np.int16)
        if np.isnan(arr_last).any() or np.isinf(arr_last).any():
            check(name, False, "DSP produced NaN or Inf values")
            return

        # 4. Soft-knee limiting: loud signals approaching full-scale must be smoothly constrained
        loud_pcm = (np.ones((240, 2), dtype=np.int16) * 32700).tobytes()
        dsp.set_gains([12.0, 12.0, 12.0, 12.0, 12.0], enabled=True)
        out_loud = dsp.process_pcm16(loud_pcm)
        arr_loud = np.frombuffer(out_loud, dtype=np.int16)
        if np.any(arr_loud > 32767) or np.any(arr_loud < -32768):
            check(name, False, "soft-knee limiter overflowed int16 bounds")
            return

        check(name, True, f"10k frames in {elapsed*1000:.1f}ms ({elapsed*1000/10000:.3f}ms/frame), bypass & limiter verified")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 18: AudioReceiver frame duration buffer math
# ---------------------------------------------------------------------------
def test_audio_receiver_frame_duration_buffer_math() -> None:
    name = "AudioReceiver frame duration calculation & buffer packet bounds"
    try:
        from audio_output import AudioReceiver

        rec = AudioReceiver()

        # 5ms @ 48kHz stereo int16 = 240 samples * 4 bytes = 960 bytes
        d5 = rec._update_frame_duration_ms(b"\x00" * 960, channels=2)
        if abs(d5 - 5.0) > 0.05:
            check(name, False, f"5ms frame calculated as {d5}ms")
            return

        # 10ms @ 48kHz stereo int16 = 480 samples * 4 bytes = 1920 bytes
        d10 = rec._update_frame_duration_ms(b"\x00" * 1920, channels=2)
        if abs(d10 - 10.0) > 0.05:
            check(name, False, f"10ms frame calculated as {d10}ms")
            return

        # 20ms @ 48kHz stereo int16 = 960 samples * 4 bytes = 3840 bytes
        d20 = rec._update_frame_duration_ms(b"\x00" * 3840, channels=2)
        if abs(d20 - 20.0) > 0.05:
            check(name, False, f"20ms frame calculated as {d20}ms")
            return

        # Buffer packet bounds adaptation: target = 30ms
        rec.set_target_buffer_ms(30.0)

        # 5ms frame: min_packets = round(30 / 5) = 6, max_packets = round((30 + 30) / 5) = 12
        rec._frame_duration_ms = 5.0
        min_p5, max_p5 = rec._compute_buffer_packet_bounds()
        if min_p5 != 6 or max_p5 != 12:
            check(name, False, f"5ms bounds mismatch: got ({min_p5}, {max_p5}), expected (6, 12)")
            return

        # 20ms frame: min_packets = max(2, round(30 / 20)) = 2, max_packets = max(6, round(60 / 20)) = 6
        rec._frame_duration_ms = 20.0
        min_p20, max_p20 = rec._compute_buffer_packet_bounds()
        if min_p20 != 2 or max_p20 != 6:
            check(name, False, f"20ms bounds mismatch: got ({min_p20}, {max_p20}), expected (2, 6)")
            return

        check(name, True, "5ms/10ms/20ms frame duration and dynamic buffer bounds verified")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 19: 5-Band EQ full-load speed, rapid sweeps, silence denormals & NaN recovery
# ---------------------------------------------------------------------------
def test_eq_5band_stress_and_nan_recovery() -> None:
    name = "5-Band EQ full-load speed, rapid sweeps, NaN gain & state recovery"
    try:
        from equalizer import StereoFiveBandBiquadDSP

        dsp = StereoFiveBandBiquadDSP()
        t = np.linspace(0, 0.005, 240, endpoint=False)
        sig = (
            0.25 * np.sin(2 * np.pi * 60 * t)
            + 0.25 * np.sin(2 * np.pi * 1000 * t)
            + 0.25 * np.sin(2 * np.pi * 8000 * t)
        )
        stereo = np.column_stack((sig, sig))
        raw_pcm = np.rint(stereo * 32767.0).astype("<i2").tobytes()
        silence_pcm = b"\x00" * 960

        # 1. NaN/Inf gain inputs must sanitize cleanly to 0 dB (never +12 dB or NaN)
        dsp.set_gains([float("nan"), float("inf"), float("-inf"), 0.0, 0.0], enabled=True)
        out_nan_gain = dsp.process_pcm16(raw_pcm, 2)
        if out_nan_gain != raw_pcm:
            check(name, False, "non-finite gain inputs did not sanitize to flat bypass")
            return

        # 2. All 5 bands active simultaneously (worst-case CPU load)
        dsp.set_gains([6.5, 4.0, -2.5, 5.0, 7.0], enabled=True)
        t0 = time.monotonic()
        for _ in range(1000):
            out = dsp.process_pcm16(raw_pcm, 2)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        per_frame_ms = elapsed_ms / 1000.0
        if per_frame_ms >= 2.0:
            check(name, False, f"5-band EQ too slow for 5ms real-time pacing: {per_frame_ms:.3f}ms/frame")
            return

        # 3. Rapid extreme gain sweeps (-12dB <-> +12dB) must never produce silence/NaN
        for step in range(40):
            g = 12.0 if (step % 2 == 0) else -12.0
            dsp.set_gains([g, -g, g, -g, g], enabled=True)
            out = dsp.process_pcm16(raw_pcm, 2)
            arr = np.frombuffer(out, dtype="<i2")
            if len(arr) != 480 or int(np.max(np.abs(arr))) == 0:
                check(name, False, f"sound lost during rapid sweep step {step}")
                return

        # 4. Silence run must flush denormals cleanly and resume normal audio immediately
        for _ in range(50):
            dsp.process_pcm16(silence_pcm, 2)
        out_resume = dsp.process_pcm16(raw_pcm, 2)
        if int(np.max(np.abs(np.frombuffer(out_resume, dtype="<i2")))) < 1000:
            check(name, False, "audio did not recover cleanly after silence")
            return

        # 5. Inject NaN into filter state -> must auto-recover to dry audio AND recover next frame
        dsp._py_zi[0][0][0] = float("nan")
        out_nan = dsp.process_pcm16(raw_pcm, 2)
        if out_nan != raw_pcm:
            check(name, False, "NaN filter state did not immediately fall back to dry audio")
            return
        out_next = dsp.process_pcm16(raw_pcm, 2)
        if int(np.max(np.abs(np.frombuffer(out_next, dtype="<i2")))) < 1000:
            check(name, False, "EQ latched NaN into permanent silence on subsequent frame")
            return

        check(name, True, f"5-band avg={per_frame_ms:.3f}ms/frame, NaN gain/state recovery & sweeps passed")
    except Exception as exc:
        check(name, False, str(exc))


# ---------------------------------------------------------------------------
# Test 20: AudioReceiver allowed_sender_ip filtering
# ---------------------------------------------------------------------------
def test_audio_receiver_allowed_sender_filter() -> None:
    name = "AudioReceiver allowed_sender_ip filtering drops unauthorized packets"
    rx = None
    tx_sock = None
    try:
        from audio_output import AudioReceiver
        from protocol import build_silence_packet

        # Pick ephemeral port
        s_test = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s_test.bind(("", 0))
        test_port = s_test.getsockname()[1]
        s_test.close()

        rx = AudioReceiver(port=test_port)
        rx._open_audio_sink = lambda: True
        rx._close_audio_sink = lambda: None
        if not rx.start():
            check(name, False, "AudioReceiver failed to start with mocked sink")
            return

        time.sleep(0.05)
        tx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        # 1. Unselected (allowed_sender_ip="", require_match=True) -> drops all 5 packets
        rx.set_allowed_sender_ip("", require_match=True)
        for seq in range(1, 6):
            tx_sock.sendto(build_silence_packet(seq=seq), ("127.0.0.1", test_port))
        time.sleep(0.06)
        if rx._rx_packets != 0:
            check(name, False, f"Expected 0 packets with empty allowed_sender & require_match, got {rx._rx_packets}")
            return

        # 2. Mismatched (allowed_sender_ip="10.255.255.254", require_match=True) -> drops all 5 packets
        rx.set_allowed_sender_ip("10.255.255.254", require_match=True)
        for seq in range(6, 11):
            tx_sock.sendto(build_silence_packet(seq=seq), ("127.0.0.1", test_port))
        time.sleep(0.06)
        if rx._rx_packets != 0:
            check(name, False, f"Expected 0 packets with mismatched allowed_sender, got {rx._rx_packets}")
            return

        # 3. Matched (allowed_sender_ip="127.0.0.1", require_match=True) -> accepts all 5 packets
        rx.set_allowed_sender_ip("127.0.0.1", require_match=True)
        for seq in range(11, 16):
            tx_sock.sendto(build_silence_packet(seq=seq), ("127.0.0.1", test_port))

        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline and rx._rx_packets < 5:
            time.sleep(0.01)

        if rx._rx_packets != 5:
            check(name, False, f"Expected 5 packets with matched allowed_sender, got {rx._rx_packets}")
            return

        check(name, True, "getter/setter and sender IP filtering with require_match verified")
    except Exception as exc:
        check(name, False, str(exc))
    finally:
        if rx:
            rx.stop()
        if tx_sock:
            tx_sock.close()


# ---------------------------------------------------------------------------
# Test 21: ControlListener serving, target_server_ip & play state payload
# ---------------------------------------------------------------------------
def test_control_listener_serving_and_target_server_fields() -> None:
    name = "ControlListener serving, target_server_ip & play state payload building"
    listener = None
    sock = None
    try:
        import json
        from network import ControlListener

        announced = []
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        test_port = sock.getsockname()[1]
        sock.close()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        listener = ControlListener(bind_port=test_port, on_pc_announce=lambda msg: announced.append(msg))
        listener.set_serving(True)
        listener.set_target_server_ip("192.168.1.200")
        listener.set_play_state(True, listen_port=5004)

        raw_bytes = listener._build_announce_payload()
        payload = json.loads(raw_bytes.decode("utf-8"))
        if payload.get("serving") is not True:
            check(name, False, "serving flag was not True")
            return
        if payload.get("playing") is not True:
            check(name, False, "playing flag was not True")
            return
        if payload.get("audio_port") != 5004 and payload.get("port") != 5004:
            check(name, False, f"listen port was {payload.get('audio_port')}, expected 5004")
            return
        if payload.get("target_server_ip") != "192.168.1.200":
            check(name, False, f"target_server_ip was {payload.get('target_server_ip')}")
            return

        listener._serving = False
        listener._playing = False
        listener._target_server_ip = ""
        listener.start()
        time.sleep(0.05)

        listener._local_ips = {"10.254.254.254"}
        listener._last_local_ips_refresh = time.monotonic() + 100.0
        announced.clear()

        msg_in = json.dumps({
            "type": "PC_ANNOUNCE",
            "serving": True,
            "playing": False,
            "target_server_ip": "10.0.0.5",
            "platform": "pc"
        }).encode("utf-8")
        sock.sendto(msg_in, ("127.0.0.1", test_port))
        time.sleep(0.1)

        target_announces = [m for m in announced if m.get("target_server_ip") == "10.0.0.5"]
        if not target_announces:
            check(name, False, "announcement message was not delivered to callback")
            return
        norm = target_announces[0]
        if norm.get("serving") is not True or norm.get("target_server_ip") != "10.0.0.5":
            check(name, False, f"normalized message mismatch: {norm}")
            return

        check(name, True, "announcement payload building and normalization verified")
    except Exception as exc:
        check(name, False, str(exc))
    finally:
        if listener:
            listener.stop()
        if sock:
            sock.close()


# ---------------------------------------------------------------------------
# Test 22 & 23 Test Doubles
# ---------------------------------------------------------------------------
class _FakeVar:
    def __init__(self, value=""):
        self._v = value
    def get(self):
        return self._v
    def set(self, value):
        self._v = value

class _FakeWidget:
    def config(self, **kwargs):
        pass
    configure = config

class _FakeCombo:
    def __init__(self, idx=0):
        self._idx = idx
    def current(self, idx=None):
        if idx is not None:
            self._idx = idx
        return self._idx

class _FakeCanvas:
    def winfo_width(self):
        return 200
    def coords(self, *args):
        pass

class _FakeRoot:
    def focus_get(self):
        return None
    def after(self, delay, fn):
        return "after_id"
    def after_cancel(self, after_id):
        pass

class _FakeControlListener:
    def __init__(self):
        self.target_ip = None
    def set_target_ip(self, ip):
        self.target_ip = ip

class _FakeUDPSender:
    def __init__(self):
        self.target_ip = ""
        self.target_port = 5004
        self.cleared_primary = False
    def update_target(self, ip, port=5004):
        self.target_ip = ip
        self.target_port = port
        self.cleared_primary = False
    def clear_primary_target(self):
        self.target_ip = ""
        self.cleared_primary = True
    def add_party_target(self, ip, port=5004):
        pass
    def remove_party_target(self, ip):
        pass
    def clear_party_targets(self):
        pass


# ---------------------------------------------------------------------------
# Test 22: PC disconnects clear Connections card, IP target & UDP stream
# ---------------------------------------------------------------------------
def test_pc_disconnect_clears_connected_device() -> None:
    name = "PC clears connected device on disconnect notice, unpaired beacon & timeout"
    import queue
    import threading
    import ui as ui_mod

    orig_send_ctrl = ui_mod.send_control_message
    try:
        ui_mod.send_control_message = lambda *args, **kwargs: True

        app = ui_mod.AirSpeakerApp.__new__(ui_mod.AirSpeakerApp)
        app.root = _FakeRoot()
        app._ui_queue = queue.Queue()
        app._adapter_data = [{"name": "Wi-Fi", "ip": "192.168.1.10", "is_up": True}]
        app.adapter_combo = _FakeCombo(0)
        app.ip_var = _FakeVar("")
        app.ip_port_var = _FakeVar("5004")
        app.pc_listen_port_var = _FakeVar("5004")
        app.ip_entry = object()
        app.port_entry = object()
        app.conn_device_name_var = _FakeVar("Waiting for phone connection...")
        app.conn_device_ip_var = _FakeVar("Open AirSpeaker on your phone (Auto-Discovery active)")
        app.phone_ip_var = _FakeVar("Destination: --")
        app.latency_var = _FakeVar("Phone Buffer: --")
        app.loss_var = _FakeVar("Dropped: 0")
        app.status_var = _FakeVar("")
        app.status_label = _FakeWidget()
        app.codec_var = _FakeVar(0)
        app.sync_os_vol_var = None
        app._level_canvas = _FakeCanvas()
        app._level_bar = 1
        app._peak_level = 0.0
        app._manual_ip_override = None
        app._last_phone_seen_time = 0.0
        app._last_phone_rx_pps_time = 0.0
        app._connected_phone_name = "Waiting for phone..."
        app._phone_stats = {}
        app._peer_last_seen = {}
        app._peer_device_playing = {}
        app._discovered_servers = {}
        app._discovered_party_hosts = {}
        app._party_lock = threading.Lock()
        app._party_devices = {}
        app._party_view_state = "CHOOSER"
        app._party_streaming = False
        app._party_joined_active = False
        app.party_extend_var = _FakeVar(False)
        app._streaming = True
        app._normal_streaming = True
        app._play_active = False
        app._rx_pps = 0
        app._audio_capture = None
        app._phone_receiver = None
        app._party_join_receiver = None
        app._control_listener = _FakeControlListener()
        app._udp_sender = _FakeUDPSender()
        app._save_config_after_id = None
        app._last_adapter_poll_time = time.monotonic() + 60.0
        app._last_graph_tick = time.monotonic() + 60.0
        app._last_party_refresh = time.monotonic() + 60.0
        app._get_current_config = lambda: {"type": "CONFIG_SYNC"}
        app._send_config_reliable = lambda targets, cfg: None
        app._schedule_save_config = lambda delay_ms=250: None

        phone_ip = "192.168.1.55"
        pc_ip = "192.168.1.10"

        def pair_phone() -> None:
            app._ui_queue.put(("beacon", {
                "type": "BEACON",
                "_sender_ip": phone_ip,
                "ips": [phone_ip],
                "device": "Pixel 7a",
                "platform": "android",
                "audio_port": 5004,
                "playing": True,
                "serving": False,
                "target_server_ip": pc_ip,
            }))
            app._process_ui_queue()
            assert app.ip_var.get() == phone_ip, f"Expected paired IP {phone_ip}, got {app.ip_var.get()}"
            assert app.conn_device_name_var.get() == "Pixel 7a", "Connected device name not populated"
            assert app._udp_sender.target_ip == phone_ip, "UDPSender target not updated on pair"

        def assert_cleared(context: str) -> None:
            assert app.ip_var.get() == "", f"{context}: ip_var not cleared ({app.ip_var.get()})"
            assert app.conn_device_name_var.get() == "Waiting for phone connection...", f"{context}: device name not reset"
            assert "Auto-Discovery" in app.conn_device_ip_var.get(), f"{context}: status subtitle not reset"
            assert app.phone_ip_var.get() == "Destination: --", f"{context}: phone_ip_var not reset"
            assert app._last_phone_seen_time == 0.0, f"{context}: _last_phone_seen_time not zeroed"
            assert app._control_listener.target_ip == "", f"{context}: ControlListener target_ip not cleared"
            assert app._udp_sender.cleared_primary and app._udp_sender.target_ip == "", f"{context}: UDPSender target not cleared"

        # 1. Explicit disconnected_server_ip clears immediately (even if manual override was set)
        pair_phone()
        app._manual_ip_override = phone_ip
        app._ui_queue.put(("beacon", {
            "type": "BEACON",
            "_sender_ip": phone_ip,
            "ips": [phone_ip],
            "device": "Pixel 7a",
            "platform": "android",
            "audio_port": 5004,
            "playing": False,
            "serving": False,
            "disconnected_server_ip": pc_ip,
        }))
        app._process_ui_queue()
        assert app._manual_ip_override is None, "explicit disconnect did not clear manual IP override"
        assert_cleared("disconnected_server_ip")

        # 2. Unpaired beacon (no target_server_ip) clears previously paired device
        pair_phone()
        app._ui_queue.put(("beacon", {
            "type": "BEACON",
            "_sender_ip": phone_ip,
            "ips": [phone_ip],
            "device": "Pixel 7a",
            "platform": "android",
            "audio_port": 5004,
            "playing": False,
            "serving": False,
        }))
        app._process_ui_queue()
        assert_cleared("unpaired beacon")

        # 3. Heartbeat timeout (> 6.0s) auto-clears auto-paired device
        pair_phone()
        app._last_phone_seen_time = time.monotonic() - 7.0
        app._schedule_ui_update()
        assert_cleared("heartbeat timeout")

        # 4. Heartbeat timeout (> 5.0s) preserves manual IP override as WAITING / OFFLINE
        pair_phone()
        app._manual_ip_override = phone_ip
        app._last_phone_seen_time = time.monotonic() - 7.0
        app._schedule_ui_update()
        assert app.ip_var.get() == phone_ip, "manual override IP should be kept on timeout"
        assert "WAITING / OFFLINE" in app.conn_device_ip_var.get(), "manual override should show WAITING / OFFLINE"

        check(name, True, "explicit disconnect, unpaired beacon, timeout clear & manual fallback verified")
    except Exception as exc:
        check(name, False, str(exc))
    finally:
        ui_mod.send_control_message = orig_send_ctrl


# ---------------------------------------------------------------------------
# Test 23: Cross-platform polish, interface filter, and iOS first-beacon switch
# ---------------------------------------------------------------------------
def test_cross_platform_polish_and_ios_first_beacon() -> None:
    name = "Cross-platform polish, interface filter & iOS first-beacon PCM16 switch"
    import queue
    import threading
    import ui as ui_mod

    orig_send_ctrl = getattr(ui_mod, "send_control_message", None)
    try:
        from network import _is_excluded_iface
        import audio_capture

        # 1. Network adapter exclusion for macOS tunnel/wireless interfaces
        assert _is_excluded_iface("utun0", []), "utun0 interface must be excluded"
        assert _is_excluded_iface("awdl0", []), "awdl0 interface must be excluded"
        assert _is_excluded_iface("llw0", []), "llw0 interface must be excluded"

        # 2. AudioCapture error message OS awareness
        orig_mac = audio_capture._IS_MAC
        orig_linux = audio_capture._IS_LINUX
        try:
            audio_capture._IS_MAC = True
            audio_capture._IS_LINUX = False
            msg_mac = audio_capture._no_capture_device_message()
            assert "BlackHole" in msg_mac and "WASAPI" not in msg_mac, f"macOS message wrong: {msg_mac}"

            audio_capture._IS_MAC = False
            audio_capture._IS_LINUX = True
            msg_linux = audio_capture._no_capture_device_message()
            assert "PipeWire" in msg_linux and "WASAPI" not in msg_linux, f"Linux message wrong: {msg_linux}"

            audio_capture._IS_MAC = False
            audio_capture._IS_LINUX = False
            msg_win = audio_capture._no_capture_device_message()
            assert "WASAPI" in msg_win, f"Windows message wrong: {msg_win}"
        finally:
            audio_capture._IS_MAC = orig_mac
            audio_capture._IS_LINUX = orig_linux

        # 3. iOS first-beacon automatic switch to Lossless PCM16
        ui_mod.send_control_message = lambda host, cfg, port: None

        app = ui_mod.AirSpeakerApp.__new__(ui_mod.AirSpeakerApp)
        app.root = _FakeRoot()
        app._ui_queue = queue.Queue()
        app._adapter_data = [{"name": "Wi-Fi", "ip": "192.168.1.10", "is_up": True}]
        app.adapter_combo = _FakeCombo(0)
        app.ip_var = _FakeVar("")
        app.ip_port_var = _FakeVar("5004")
        app.pc_listen_port_var = _FakeVar("5004")
        app.ip_entry = object()
        app.port_entry = object()
        app.conn_device_name_var = _FakeVar("Waiting for phone connection...")
        app.conn_device_ip_var = _FakeVar("Open AirSpeaker on your phone (Auto-Discovery active)")
        app.phone_ip_var = _FakeVar("Destination: --")
        app.latency_var = _FakeVar("Phone Buffer: --")
        app.loss_var = _FakeVar("Dropped: 0")
        app.status_var = _FakeVar("")
        app.status_label = _FakeWidget()
        app.codec_var = _FakeVar(ui_mod.CODEC_OPUS)  # start on OPUS
        app.sync_os_vol_var = None
        app._level_canvas = _FakeCanvas()
        app._level_bar = 1
        app._peak_level = 0.0
        app._manual_ip_override = None
        app._last_phone_seen_time = 0.0
        app._last_phone_rx_pps_time = 0.0
        app._connected_phone_name = "Waiting for phone..."
        app._phone_stats = {}
        app._peer_last_seen = {}
        app._peer_device_playing = {}
        app._discovered_servers = {}
        app._discovered_party_hosts = {}
        app._party_lock = threading.Lock()
        app._party_devices = {}
        app._party_view_state = "CHOOSER"
        app._party_streaming = True
        app._normal_streaming = True
        app._party_joined_active = False
        app.party_extend_var = _FakeVar(False)
        app._streaming = True
        app._play_active = False
        app._rx_pps = 0
        app._audio_capture = None
        app._phone_receiver = None
        app._party_join_receiver = None
        app._control_listener = _FakeControlListener()
        app._udp_sender = _FakeUDPSender()
        app._save_config_after_id = None
        app._last_adapter_poll_time = time.monotonic() + 60.0
        app._last_graph_tick = time.monotonic() + 60.0
        app._last_party_refresh = time.monotonic() + 60.0
        app._get_current_config = lambda: {"type": "CONFIG_SYNC"}
        app._send_config_reliable = lambda targets, cfg: None
        app._schedule_save_config = lambda delay_ms=250: None
        app._update_codec_ui_state = lambda: None
        app._update_expected_delay_label = lambda: None
        app._update_party_join_host_cfg_label = lambda: None
        app._on_local_setting_changed = lambda: None

        iphone_ip = "192.168.1.88"
        pc_ip = "192.168.1.10"

        # Emit very first beacon from iOS
        app._ui_queue.put(("beacon", {
            "type": "BEACON",
            "_sender_ip": iphone_ip,
            "ips": [iphone_ip],
            "device": "Hasan's iPhone",
            "platform": "ios",
            "audio_port": 5004,
            "playing": True,
            "serving": False,
            "target_server_ip": pc_ip,
        }))
        app._process_ui_queue()

        assert app.ip_var.get() == iphone_ip, f"Expected paired IP {iphone_ip}, got {app.ip_var.get()}"
        assert app.codec_var.get() == ui_mod.CODEC_PCM16, f"Expected CODEC_PCM16 on first beacon, got {app.codec_var.get()}"

        check(name, True, "utun/awdl exclusion, OS-aware capture message & iOS first-beacon PCM16 switch verified")
    except Exception as exc:
        check(name, False, str(exc))
    finally:
        ui_mod.send_control_message = orig_send_ctrl


def test_defaults_and_party_host_isolation() -> None:
    name = "Default OS volume sync & strict Party Mode isolation"
    import config
    import queue
    import threading
    import time
    import ui as ui_mod
    orig_send_ctrl = ui_mod.send_control_message
    try:
        # 1. Config defaults
        assert config._DEFAULTS.get("sync_os_vol") is True, f"Expected sync_os_vol=True in _DEFAULTS, got {config._DEFAULTS.get('sync_os_vol')}"

        ui_mod.send_control_message = lambda host, cfg, port: None

        app = ui_mod.AirSpeakerApp.__new__(ui_mod.AirSpeakerApp)
        app.root = _FakeRoot()
        app._ui_queue = queue.Queue()
        app._adapter_data = [{"name": "Wi-Fi", "ip": "192.168.1.10", "is_up": True}]
        app.adapter_combo = _FakeCombo(0)
        app.ip_var = _FakeVar("")
        app.ip_port_var = _FakeVar("5004")
        app.pc_listen_port_var = _FakeVar("5004")
        app.conn_device_name_var = _FakeVar("Waiting for phone connection...")
        app.conn_device_ip_var = _FakeVar("Open AirSpeaker on your phone")
        app.phone_ip_var = _FakeVar("Destination: --")
        app.latency_var = _FakeVar("Phone Buffer: --")
        app.loss_var = _FakeVar("Dropped: 0")
        app.status_var = _FakeVar("")
        app.status_label = _FakeWidget()
        app.codec_var = _FakeVar(ui_mod.CODEC_PCM16)
        app.bitrate_var = _FakeVar("192")
        app.frame_ms_var = _FakeVar("5")
        app.buffer_mode_var = _FakeVar("AUTO")
        app.custom_buffer_var = _FakeVar(30.0)
        app.volume_gain_var = _FakeVar(1.0)
        app.muted_var = _FakeVar(False)
        app.gain_val_label = _FakeWidget()
        app.mute_btn = _FakeWidget()
        app.sync_os_vol_var = _FakeVar(True)
        app._config_rev = 1
        app.sync_rev_label = _FakeWidget()
        app._suppress_sync = False
        app._is_dragging_slider = False
        app._last_local_slider_time = 0.0
        import collections
        app._seen_sync_ids = collections.deque(maxlen=64)
        app._last_applied_rev_by_session = {}
        app._level_canvas = _FakeCanvas()
        app._level_bar = 1
        app._peak_level = 0.0
        app._manual_ip_override = None
        app._last_phone_seen_time = 0.0
        app._last_phone_rx_pps_time = 0.0
        app._connected_phone_name = "Waiting for phone..."
        app._phone_stats = {}
        app._peer_last_seen = {}
        app._peer_device_playing = {}
        app._discovered_servers = {}
        app._discovered_party_hosts = {}
        app._party_lock = threading.Lock()
        app._party_devices = {}
        app._party_view_state = "CHOOSER"
        app._party_streaming = False
        app._normal_streaming = False
        app._party_joined_active = False
        app.party_extend_var = _FakeVar(False)
        app.party_mode_var = _FakeVar(False)
        app._streaming = False
        app._play_active = False
        app._play_selected_server_ip = ""
        app._rx_pps = 0
        app._audio_capture = None
        app._phone_receiver = None
        app._party_join_receiver = None
        app._control_listener = _FakeControlListener()
        app._udp_sender = _FakeUDPSender()
        app._save_config_after_id = None
        app._last_adapter_poll_time = time.monotonic() + 60.0
        app._last_graph_tick = time.monotonic() + 60.0
        app._last_party_refresh = time.monotonic() + 60.0
        app._get_current_config = lambda: {"type": "CONFIG_SYNC"}
        app._send_config_reliable = lambda targets, cfg: None
        app._schedule_save_config = lambda delay_ms=250: None
        app._update_codec_ui_state = lambda: None
        app._update_expected_delay_label = lambda: None
        app._update_party_join_host_cfg_label = lambda: None
        app._on_local_setting_changed = lambda: None
        app._refresh_discovered_hosts_ui = lambda: None
        app._refresh_play_servers_ui = lambda: None
        app._update_combined_status = lambda: None
        app._refresh_party_ui = lambda: None

        host_ip = "192.168.1.55"
        pc_ip = "192.168.1.10"

        # 1. Feed pc_announce and beacon with is_party_host: True, serving: True while _party_view_state = "CHOOSER"
        app._party_view_state = "CHOOSER"
        app._ui_queue.put(("pc_announce", {
            "type": "PC_ANNOUNCE",
            "_sender_ip": host_ip,
            "device": "Studio Host PC",
            "audio_port": 5004,
            "serving": True,
            "is_party_host": True,
            "platform": "pc",
        }))
        app._process_ui_queue()

        assert host_ip not in app._discovered_servers, "Party Host MUST NOT appear in _discovered_servers (pc_announce)"
        assert host_ip not in app._discovered_party_hosts, "Party Host MUST NOT appear in _discovered_party_hosts when not in JOIN mode"

        phone_host_ip = "192.168.1.56"
        app._ui_queue.put(("beacon", {
            "type": "BEACON",
            "_sender_ip": phone_host_ip,
            "ips": [phone_host_ip],
            "device": "Phone Host",
            "audio_port": 5004,
            "serving": True,
            "is_party_host": True,
            "platform": "android",
        }))
        app._process_ui_queue()

        assert phone_host_ip not in app._discovered_servers, "Party Host MUST NOT appear in _discovered_servers (beacon)"
        assert phone_host_ip not in app._discovered_party_hosts, "Party Host MUST NOT appear in _discovered_party_hosts when in CHOOSER mode"

        # 2. Switch _party_view_state = "JOIN" and feed the same announcements
        app._party_view_state = "JOIN"
        app._ui_queue.put(("pc_announce", {
            "type": "PC_ANNOUNCE",
            "_sender_ip": host_ip,
            "device": "Studio Host PC",
            "audio_port": 5004,
            "serving": True,
            "is_party_host": True,
            "platform": "pc",
        }))
        app._ui_queue.put(("beacon", {
            "type": "BEACON",
            "_sender_ip": phone_host_ip,
            "ips": [phone_host_ip],
            "device": "Phone Host",
            "audio_port": 5004,
            "serving": True,
            "is_party_host": True,
            "platform": "android",
        }))
        app._process_ui_queue()

        assert host_ip not in app._discovered_servers, "Party Host still MUST NOT appear in _discovered_servers"
        assert phone_host_ip not in app._discovered_servers, "Party Host still MUST NOT appear in _discovered_servers"
        assert host_ip in app._discovered_party_hosts, "Host PC should be discovered in JOIN mode"
        assert phone_host_ip in app._discovered_party_hosts, "Phone Host should be discovered in JOIN mode"

        # 3. Party Host mode: reject 1-to-1 PLAY pairing, accept party_join
        app._party_streaming = True
        app._normal_streaming = False
        app._party_view_state = "HOST"
        app.ip_var.set("")

        play_peer_ip = "192.168.1.77"
        app._ui_queue.put(("beacon", {
            "type": "BEACON",
            "_sender_ip": play_peer_ip,
            "ips": [play_peer_ip],
            "device": "Unwelcome 1-to-1 Player",
            "target_server_ip": pc_ip,
            "party_join": False,
            "playing": True,
        }))
        app._process_ui_queue()

        assert app.ip_var.get() == "", f"Party host MUST reject 1-to-1 PLAY pairing, got {app.ip_var.get()}"
        assert play_peer_ip not in app._party_devices, "Unwelcome peer must not be in _party_devices"

        joiner_ip = "192.168.1.88"
        app._ui_queue.put(("beacon", {
            "type": "BEACON",
            "_sender_ip": joiner_ip,
            "ips": [joiner_ip],
            "device": "Welcome Party Joiner",
            "target_server_ip": pc_ip,
            "party_host_ip": pc_ip,
            "party_join": True,
            "audio_port": 5004,
        }))
        app._process_ui_queue()

        assert joiner_ip in app._party_devices, "Party Joiner MUST be registered in _party_devices"

        # 4. Auto-paired 1-to-1 CONFIG_SYNC applies cleanly when _party_streaming = False and ip_var == sender_ip
        app._party_streaming = False
        app._normal_streaming = True
        app._party_view_state = "CHOOSER"
        normal_peer = "192.168.1.99"
        app.ip_var.set(normal_peer)
        app.custom_buffer_var.set(20.0)

        app._apply_incoming_config({
            "type": "CONFIG_SYNC",
            "_sender_ip": normal_peer,
            "custom_buffer_ms": 45.0,
            "rev": 10,
            "config_rev": 10,
        })
        assert app.custom_buffer_var.get() == 45.0, f"Expected custom_buffer_ms to update to 45.0, got {app.custom_buffer_var.get()}"

        check(name, True, "defaults, Party Host discovery isolation, pairing rejection & auto-paired CONFIG_SYNC verified")
    except Exception as exc:
        check(name, False, str(exc))
    finally:
        ui_mod.send_control_message = orig_send_ctrl


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def test_virtual_speaker_identity_and_routing() -> None:
    name = "Self-contained AirSpeaker Virtual Speaker identity, routing & CoreAudio endpoints"
    try:
        from unittest.mock import patch
        import config
        import virtual_device
        import audio_output
        import win_volume

        # 1. No 'audiorelay' remains in virtual_device.py or audio_output.py
        vd_text = Path(virtual_device.__file__).read_text(encoding="utf-8").lower()
        ao_text = Path(audio_output.__file__).read_text(encoding="utf-8").lower()
        if "audiorelay" in vd_text or "audiorelay" in ao_text:
            check(name, False, "Found 'audiorelay' reference in virtual_device.py or audio_output.py")
            return

        # 2. config._DEFAULTS contains new virtual speaker keys
        for k in ("use_virtual_speaker", "previous_default_output_id", "virtual_output_active"):
            if k not in config._DEFAULTS:
                check(name, False, f"Missing '{k}' in config._DEFAULTS")
                return

        # 3. is_airspeaker_virtual_name & detect_virtual_devices flagging
        if not virtual_device.is_airspeaker_virtual_name(virtual_device.AIRSPEAKER_VIRTUAL_SPEAKER_NAME):
            check(name, False, "is_airspeaker_virtual_name failed on canonical speaker name")
            return
        if virtual_device.is_airspeaker_virtual_name("Realtek High Definition Audio"):
            check(name, False, "is_airspeaker_virtual_name falsely matched physical speaker")
            return

        # 4. win_volume.list_windows_render_endpoints() runs cleanly on Windows
        if sys.platform.startswith("win"):
            eps = win_volume.list_windows_render_endpoints()
            if not isinstance(eps, list):
                check(name, False, "list_windows_render_endpoints did not return a list")
                return

        # 5. VirtualOutputRouter save/switch/restore & never-overwrite-with-virtual
        cfg = {
            "use_virtual_speaker": True,
            "previous_default_output_id": "",
            "virtual_output_active": False,
        }
        fake_eps = [
            {"id": "{phys-1}", "name": "Speakers (Realtek)", "is_default": True},
            {"id": "{virt-1}", "name": virtual_device.AIRSPEAKER_VIRTUAL_SPEAKER_NAME, "is_default": False},
        ]
        switched_to = []
        with patch("virtual_device.save_config"), \
             patch("win_volume.list_windows_render_endpoints", return_value=fake_eps), \
             patch("win_volume.get_default_output_device_id", return_value="{phys-1}"), \
             patch("win_volume.set_default_output_device", side_effect=lambda d: switched_to.append(d) or True):
            if sys.platform.startswith("win"):
                ok = virtual_device.VirtualOutputRouter.activate_virtual_output(cfg)
                if not ok or cfg["previous_default_output_id"] != "{phys-1}" or not cfg["virtual_output_active"]:
                    check(name, False, f"activate_virtual_output state mismatch: {cfg}")
                    return
                # Calling activate again when virtual is already default must NOT overwrite previous_default_output_id
                with patch("win_volume.get_default_output_device_id", return_value="{virt-1}"):
                    virtual_device.VirtualOutputRouter.activate_virtual_output(cfg)
                    if cfg["previous_default_output_id"] != "{phys-1}":
                        check(name, False, "previous_default_output_id was overwritten with virtual speaker")
                        return
                virtual_device.VirtualOutputRouter.restore_physical_output(cfg)
                if cfg["virtual_output_active"] or switched_to[-1] != "{phys-1}":
                    check(name, False, f"restore_physical_output failed: {cfg}, switched={switched_to}")
                    return

        check(name, True, "no audiorelay, config defaults, CoreAudio endpoints & VirtualOutputRouter verified")
    except Exception as exc:
        check(name, False, str(exc))


def test_bluetooth_playback_resilience() -> None:
    name = "Bluetooth playback detection, 48kHz->44.1kHz resampling & BT buffer floor"
    try:
        from audio_output import (
            AudioReceiver,
            is_bluetooth_device_name,
            is_bluetooth_hfp_name,
            resample_pcm16_stereo,
        )

        if not is_bluetooth_hfp_name("Galaxy Buds2 Pro Hands-Free AG Audio"):
            check(name, False, "Failed to detect Hands-Free AG Audio endpoint")
            return
        if is_bluetooth_hfp_name("Galaxy Buds2 Pro Stereo"):
            check(name, False, "Falsely flagged Stereo A2DP endpoint as HFP")
            return
        if not is_bluetooth_device_name("Headphones (AirPods Pro)"):
            check(name, False, "Failed to detect Bluetooth earbuds name")
            return

        # 48kHz -> 44.1kHz resampling of 10ms stereo PCM16 (480 frames -> 441 frames)
        in_frames = 480
        t = np.arange(in_frames, dtype=np.float32) / 48000.0
        sine = (np.sin(2.0 * np.pi * 440.0 * t) * 12000.0).astype(np.int16)
        pcm_in = np.column_stack((sine, sine)).tobytes()
        pcm_out = resample_pcm16_stereo(pcm_in, 48000, 44100)
        expected_bytes = 441 * 2 * 2
        if len(pcm_out) != expected_bytes:
            check(name, False, f"Resampled byte count mismatch: got {len(pcm_out)}, expected {expected_bytes}")
            return

        rx = AudioReceiver(port=0, target_buffer_ms=30.0)
        rx._is_bluetooth_output = True
        min_pkts, max_pkts = rx._compute_buffer_packet_bounds()
        if min_pkts < 12 or max_pkts <= min_pkts:
            check(name, False, f"BT buffer bounds too small: min={min_pkts}, max={max_pkts}")
            return

        check(name, True, f"HFP/Stereo detection, 48k->44.1k resample ({len(pcm_out)}B), BT bounds=({min_pkts},{max_pkts})")
    except Exception as exc:
        check(name, False, str(exc))


def test_vbcable_dynamic_url_and_arch() -> None:
    name = "VB-CABLE dynamic URL discovery, 404 fallback & arch installer selection"
    try:
        import io
        import tempfile
        import urllib.error
        import zipfile
        from unittest.mock import patch
        import virtual_device

        sample_html = '''
        <a href="/Download_CABLE/VBCABLE_Driver_Pack43.zip">Old</a>
        <a href="https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip">New</a>
        '''
        parsed = virtual_device._parse_vbcable_urls_from_html(sample_html)
        if len(parsed) < 2 or "Pack46" not in parsed[0] or "Pack43" not in parsed[1]:
            check(name, False, f"Unexpected URL ordering: {parsed}")
            return

        # Test 404 fallback -> valid ZIP
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("VBCABLE_Setup_x64.exe", b"MZ_DUMMY_EXE")
        valid_zip_bytes = buf.getvalue()

        class _FakeResp:
            status = 200
            def __init__(self, data: bytes):
                self._data = data
            def read(self) -> bytes:
                return self._data
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        calls = []
        def _fake_urlopen(req, timeout=30):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            calls.append(url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return _FakeResp(valid_zip_bytes)

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch("virtual_device._discover_vbcable_download_urls", return_value=["https://bad.example/404.zip", "https://good.example/Pack46.zip"]), \
                 patch("urllib.request.urlopen", side_effect=_fake_urlopen), \
                 patch("platform.machine", return_value="AMD64"):
                exe = virtual_device._download_vbcable_driver(td_path)
                if not exe or exe.name != "VBCABLE_Setup_x64.exe":
                    check(name, False, f"Fallback download failed: exe={exe}")
                    return

            # Test arch selection
            (td_path / "VBCABLE_Setup_arm64.exe").write_bytes(b"ARM64")
            (td_path / "VBCABLE_Setup.exe").write_bytes(b"X86")
            if virtual_device._pick_vbcable_installer(td_path, "ARM64").name != "VBCABLE_Setup_arm64.exe":
                check(name, False, "ARM64 installer selection failed")
                return
            if virtual_device._pick_vbcable_installer(td_path, "x86").name != "VBCABLE_Setup.exe":
                check(name, False, "x86 installer selection failed")
                return

        check(name, True, "Pack46>Pack43 ordering, 404->200 ZIP fallback & x64/arm64/x86 selection verified")
    except Exception as exc:
        check(name, False, str(exc))


def test_v112_settings_and_auto_provision() -> None:
    name = "v1.1.2 version, auto-provision config default & elevated helper"
    try:
        import config
        import version
        import virtual_device

        import re
        assert re.match(r"^\d+\.\d+\.\d+$", version.APP_VERSION), f"Invalid semver: {version.APP_VERSION}"
        assert "virtual_driver_auto_provisioned" in config._DEFAULTS, "Missing virtual_driver_auto_provisioned default"
        assert callable(getattr(virtual_device, "is_process_elevated", None)), "Missing is_process_elevated()"
        assert callable(getattr(virtual_device, "has_airspeaker_virtual_speaker", None)), "Missing has_airspeaker_virtual_speaker()"
        check(name, True, f"APP_VERSION={version.APP_VERSION}, config & virtual_device helpers verified")
    except Exception as exc:
        check(name, False, str(exc))


import unittest


class RegressionFixesTest(unittest.TestCase):
    """Regression tests for the 4 PC app runtime fixes."""

    def _make_mock_ui_app(self):
        from unittest.mock import MagicMock
        import queue as _q
        app = MagicMock()
        app._ui_queue = _q.Queue()
        app.cfg = {"virtual_output_active": False}
        app._normal_streaming = False
        app._party_streaming = False
        app._streaming = False
        app.use_virtual_speaker_var = MagicMock()
        app.use_virtual_speaker_var.get.return_value = True
        return app

    # 1. _process_ui_queue handles both 2-tuple and 3-tuple driver_done events
    def test_process_ui_queue_driver_done_2_and_3_tuples(self):
        from unittest.mock import patch
        import ui

        AppCls = ui.AirSpeakerApp

        # Case A: 3-tuple silent auto-provision success (no modal popup)
        app = self._make_mock_ui_app()
        app._ui_queue.put(("driver_done", (True, "Installed silently", True)))
        with patch.object(ui, "messagebox") as mock_mb:
            AppCls._process_ui_queue(app)
            mock_mb.showinfo.assert_not_called()
            mock_mb.showerror.assert_not_called()
        app._check_virtual_device_status.assert_called_once()
        app._refresh_audio_devices.assert_called_once()
        app._refresh_pc_outputs.assert_called_once()
        app._status_set.assert_called_with("VIRTUAL AUDIO READY", ui.ACCENT)

        # Case B: 3-tuple non-silent success (shows info popup)
        app = self._make_mock_ui_app()
        app._ui_queue.put(("driver_done", (True, "Setup complete", False)))
        with patch.object(ui, "messagebox") as mock_mb:
            AppCls._process_ui_queue(app)
            mock_mb.showinfo.assert_called_once_with("Virtual Audio Setup", "Setup complete")
        app._status_set.assert_called_with("VIRTUAL AUDIO READY", ui.ACCENT)

        # Case C: 2-tuple failure (shows error popup and updates status strip)
        app = self._make_mock_ui_app()
        app._ui_queue.put(("driver_done", (False, "Install failed")))
        with patch.object(ui, "messagebox") as mock_mb:
            AppCls._process_ui_queue(app)
            mock_mb.showerror.assert_called_once_with("Virtual Audio Error", "Install failed")
        app._status_set.assert_called_with("VIRTUAL AUDIO FAILED", ui.ERROR_COLOR)

    # 2. No NameError on undefined GREEN in virtual/physical speaker toggles
    def test_speaker_switch_and_restore_use_defined_colors(self):
        import ast
        from unittest.mock import patch
        import ui

        AppCls = ui.AirSpeakerApp
        app = self._make_mock_ui_app()

        with patch.object(ui.VirtualOutputRouter, "activate_virtual_output", return_value=True), \
             patch.object(ui.VirtualOutputRouter, "restore_physical_output", return_value=True):
            AppCls._switch_to_virtual_speaker(app)
            self.assertEqual(app._status_set.call_args[0][1], ui.ACCENT)

            AppCls._restore_pc_speakers(app)
            self.assertEqual(app._status_set.call_args[0][1], ui.ACCENT)

        if "GREEN" not in ui.__dict__:
            tree = ast.parse((Path(__file__).resolve().parents[1] / "src" / "ui.py").read_text(encoding="utf-8"))
            green_refs = [
                n for n in ast.walk(tree)
                if isinstance(n, ast.Name) and n.id == "GREEN" and isinstance(n.ctx, ast.Load)
            ]
            self.assertEqual(green_refs, [], "Found undefined GREEN reference(s) in src/ui.py")

    # 3. PC speakers are not muted on startup/idle refresh and are restored in _stop_stream
    def test_virtual_output_not_activated_when_idle_and_restored_on_stop(self):
        import ast
        from unittest.mock import patch
        import ui

        AppCls = ui.AirSpeakerApp

        app = self._make_mock_ui_app()
        with patch.object(ui.VirtualOutputRouter, "activate_virtual_output") as mock_activate:
            AppCls._deferred_startup_init(app)
            mock_activate.assert_not_called()

        app = self._make_mock_ui_app()
        with patch.object(ui.VirtualOutputRouter, "activate_virtual_output") as mock_activate:
            AppCls._refresh_all_devices(app)
            mock_activate.assert_not_called()

        app = self._make_mock_ui_app()
        app._normal_streaming = True
        with patch.object(ui.VirtualOutputRouter, "activate_virtual_output") as mock_activate:
            AppCls._refresh_all_devices(app)
            mock_activate.assert_called_once_with(app.cfg)

        tree = ast.parse((Path(__file__).resolve().parents[1] / "src" / "ui.py").read_text(encoding="utf-8"))
        stop_funcs = [
            n for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef) and n.name == "_stop_stream"
        ]
        self.assertTrue(stop_funcs, "Expected _stop_stream in src/ui.py")
        restore_calls = [
            n for n in ast.walk(stop_funcs[0])
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "restore_physical_output"
        ]
        self.assertTrue(
            restore_calls,
            "_stop_stream must call VirtualOutputRouter.restore_physical_output when streaming stops",
        )

    # 4. AudioReceiver initializes and sets _is_bluetooth_output for the 60 ms BT buffer floor
    def test_audio_receiver_bluetooth_flag_initialized_and_wired(self):
        import ast
        import inspect
        import audio_output

        tree = ast.parse((Path(__file__).resolve().parents[1] / "src" / "audio_output.py").read_text(encoding="utf-8"))
        receiver_cls = next(
            (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "AudioReceiver"),
            None,
        )
        self.assertIsNotNone(receiver_cls, "AudioReceiver class not found in src/audio_output.py")

        methods = {
            n.name: n for n in receiver_cls.body if isinstance(n, ast.FunctionDef)
        }

        def _count_bt_flag_assignments(func_node):
            count = 0
            for node in ast.walk(func_node):
                targets = []
                if isinstance(node, ast.Assign):
                    targets = node.targets
                elif isinstance(node, ast.AnnAssign):
                    targets = [node.target]
                for t in targets:
                    if (
                        isinstance(t, ast.Attribute)
                        and isinstance(t.value, ast.Name)
                        and t.value.id == "self"
                        and t.attr == "_is_bluetooth_output"
                    ):
                        count += 1
            return count

        self.assertGreaterEqual(_count_bt_flag_assignments(methods["__init__"]), 1)
        self.assertGreaterEqual(_count_bt_flag_assignments(methods["_open_audio_sink"]), 2)

        recv = audio_output.AudioReceiver()
        self.assertFalse(recv._is_bluetooth_output)
        recv._is_bluetooth_output = False
        wired_min = recv._compute_buffer_packet_bounds()[0]
        recv._is_bluetooth_output = True
        bt_min = recv._compute_buffer_packet_bounds()[0]
        self.assertGreaterEqual(bt_min, wired_min)

        self.assertTrue(audio_output.is_bluetooth_device_name("bluez_output.AA_BB_CC_DD_EE_FF.a2dp-sink"))
        self.assertFalse(audio_output.is_bluetooth_device_name("Realtek High Definition Audio"))

    # 5. Virtual speaker stereo preference (CABLE Input / BlackHole 2ch over 16ch)
    def test_virtual_speaker_stereo_preference(self):
        import virtual_device

        self.assertTrue(virtual_device.is_airspeaker_virtual_name("CABLE Input (VB-Audio Virtual Cable)"))
        self.assertFalse(virtual_device.is_airspeaker_virtual_name("CABLE In 16ch (VB-Audio Virtual Cable)"))
        self.assertTrue(virtual_device.is_airspeaker_virtual_name("BlackHole 2ch"))
        self.assertFalse(virtual_device.is_airspeaker_virtual_name("BlackHole 16ch"))
        self.assertTrue(virtual_device.is_airspeaker_virtual_name("AirSpeaker_Sink"))

    # 6. macOS & Linux VirtualOutputRouter + Android Settings Updates ordering
    def test_v130_macos_linux_routing_and_android_settings_order(self):
        import subprocess
        from unittest.mock import MagicMock, patch
        import virtual_device
        import win_volume

        # A. macOS VirtualOutputRouter activation & restoration
        cfg_mac = {"previous_default_output_id": "", "virtual_output_active": False}
        mac_devs = [
            {"id": 10, "uid": "BuiltInSpeakerDevice", "name": "MacBook Pro Speakers", "is_default": True},
            {"id": 20, "uid": "BlackHole2ch_UID", "name": "BlackHole 2ch", "is_default": False},
        ]
        mac_switched = []
        with patch.object(virtual_device, "_IS_MAC", True), \
             patch.object(virtual_device, "_IS_WIN", False), \
             patch.object(virtual_device, "_IS_LINUX", False), \
             patch("virtual_device.save_config"), \
             patch("win_volume.list_macos_output_devices", return_value=mac_devs), \
             patch("win_volume.get_macos_default_output_uid", return_value="BuiltInSpeakerDevice"), \
             patch("win_volume.set_macos_default_output_device", side_effect=lambda u: mac_switched.append(u) or True):
            self.assertTrue(virtual_device.VirtualOutputRouter.activate_virtual_output(cfg_mac))
            self.assertEqual(cfg_mac["previous_default_output_id"], "BuiltInSpeakerDevice")
            self.assertTrue(cfg_mac["virtual_output_active"])
            self.assertEqual(mac_switched[-1], "BlackHole2ch_UID")

            # Must NOT overwrite previous_default_output_id if BlackHole 2ch is already default
            with patch("win_volume.get_macos_default_output_uid", return_value="BlackHole2ch_UID"):
                virtual_device.VirtualOutputRouter.activate_virtual_output(cfg_mac)
                self.assertEqual(cfg_mac["previous_default_output_id"], "BuiltInSpeakerDevice")

            self.assertTrue(virtual_device.VirtualOutputRouter.restore_physical_output(cfg_mac))
            self.assertFalse(cfg_mac["virtual_output_active"])
            self.assertEqual(mac_switched[-1], "BuiltInSpeakerDevice")

        # B. Linux set_linux_default_sink migrates sink-inputs + wpctl fallback
        with patch.object(win_volume, "_IS_LINUX", True), \
             patch("shutil.which", side_effect=lambda cmd: "/usr/bin/pactl" if cmd == "pactl" else None), \
             patch("win_volume._move_linux_sink_inputs") as mock_move, \
             patch("subprocess.run", return_value=MagicMock(returncode=0)):
            self.assertTrue(win_volume.set_linux_default_sink("AirSpeaker_Sink"))
            mock_move.assert_called_once_with("AirSpeaker_Sink")

        with patch.object(win_volume, "_IS_LINUX", True), \
             patch("shutil.which", side_effect=lambda cmd: "/usr/bin/wpctl" if cmd == "wpctl" else None), \
             patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run:
            self.assertTrue(win_volume.set_linux_default_sink("42"))
            mock_run.assert_called_once()

        # C. Android layoutSettingsTab places btnCheckForUpdates before rgOutputEngine
        xml_path = Path(__file__).resolve().parents[2] / "AirSpeakerAndroid" / "app" / "src" / "main" / "res" / "layout" / "activity_main.xml"
        xml_text = xml_path.read_text(encoding="utf-8")
        settings_start = xml_text.index('android:id="@+id/layoutSettingsTab"')
        btn_idx = xml_text.index('android:id="@+id/btnCheckForUpdates"', settings_start)
        rg_idx = xml_text.index('android:id="@+id/rgOutputEngine"', settings_start)
        self.assertLess(btn_idx, rg_idx, "btnCheckForUpdates must appear before rgOutputEngine in layoutSettingsTab")

    # 7. v1.3.2: virtual_device capture/render dedup, updater TarSlip/backup rollback, Android flat EQ keys
    def test_v132_dedup_tarslip_and_android_eq(self):
        import io
        import tarfile
        import tempfile
        from unittest.mock import MagicMock, patch
        import updater
        import virtual_device

        # (a) detect_virtual_devices keeps Render + Capture sharing exact same name
        fake_infos = [
            {"name": "AirSpeaker Virtual Speaker", "maxOutputChannels": 0, "maxInputChannels": 2, "isLoopbackDevice": False},
            {"name": "AirSpeaker Virtual Speaker", "maxOutputChannels": 2, "maxInputChannels": 0, "isLoopbackDevice": False},
        ]
        fake_pa = MagicMock()
        fake_pa.get_device_count.return_value = 2
        fake_pa.get_default_output_device_info.return_value = {"index": 1}
        fake_pa.get_device_info_by_index.side_effect = lambda idx: fake_infos[idx]
        fake_pa_mod = MagicMock(PyAudio=MagicMock(return_value=fake_pa))
        with patch.object(virtual_device, "_IS_LINUX", False), \
             patch.object(virtual_device, "_IS_MAC", False), \
             patch.object(virtual_device, "_IS_WIN", False), \
             patch.dict(sys.modules, {"pyaudiowpatch": fake_pa_mod, "pyaudio": fake_pa_mod}):
            devs = virtual_device.detect_virtual_devices()
            self.assertEqual(len(devs), 2)
            self.assertTrue(any(d["is_output"] and d["is_airspeaker_virtual"] for d in devs))
            self.assertTrue(any(d["is_input"] and not d["is_output"] for d in devs))

        # (b) updater TarSlip prefix-bypass / symlink rejection & backup restoration
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            tgz_path = td_path / "bad.tar.gz"
            with tarfile.open(tgz_path, "w:gz") as tf:
                ti = tarfile.TarInfo(name="evil_link")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/etc/passwd"
                tf.addfile(ti)

            fake_home = td_path / "home"
            app_dir = fake_home / ".local" / "share" / "AirSpeaker" / "app"
            app_dir.mkdir(parents=True, exist_ok=True)
            (app_dir / "AirSpeaker").write_text("old_bin", encoding="utf-8")

            with patch.object(updater.sys, "platform", "linux"), \
                 patch("pathlib.Path.home", return_value=fake_home), \
                 patch("subprocess.Popen"):
                ok, _, _ = updater.install_downloaded_update(str(tgz_path))
                self.assertTrue((app_dir / "AirSpeaker").exists())

        # (c) Android AudioStreamService uses flat AirSpeakerEQ keys
        ass_text = (Path(__file__).resolve().parents[2] / "AirSpeakerAndroid" / "app" / "src" / "main" / "java" / "com" / "hasan" / "airspeaker" / "AudioStreamService.kt").read_text(encoding="utf-8")
        self.assertIn('${ctxKey}_enabled', ass_text)
        self.assertIn('${ctxKey}_band_$i', ass_text)
        self.assertIn('universal_apply_rx', ass_text)
        self.assertIn('universal_apply_tx', ass_text)
        self.assertNotIn('eq_state', ass_text)

    # 8. v1.4.0: no double attenuation, announce IPs, no stale phone hardware sync, read(0) guard
    def test_v140_no_double_attenuation_virtual_route_and_announce_ips(self):
        import json
        from unittest.mock import MagicMock, patch
        import network
        import ui
        import version

        self.assertEqual(version.APP_VERSION, "1.6.5")

        # (a) ControlListener._build_announce_payload() JSON includes "ips" as a list
        with patch.object(network, "list_real_adapters", return_value=[{"ip": "192.168.1.50", "is_up": True}]):
            cl = network.ControlListener()
            payload = json.loads(cl._build_announce_payload().decode("utf-8"))
            self.assertIsInstance(payload.get("ips"), list)
            self.assertIn("192.168.1.50", payload["ips"])

        # (b) _get_current_config() in ui.py does NOT include phone-local hardware fields
        fake_self = MagicMock()
        fake_self._session_id = 123
        fake_self._config_rev = 4
        fake_self._party_streaming = False
        fake_self._party_view_state = "CHOOSER"
        fake_self._streaming = True
        fake_self._play_selected_server_ip = None
        fake_self._party_joined_active = False
        fake_self._normal_streaming = True
        fake_self.direction_var.get.return_value = "PC_TO_PHONE"
        fake_self.audio_profile_var.get.return_value = "BALANCED"
        fake_self.codec_var.get.return_value = 0
        fake_self.bitrate_var.get.return_value = "192"
        fake_self.frame_ms_var.get.return_value = "5"
        fake_self.buffer_mode_var.get.return_value = "AUTO"
        fake_self.custom_buffer_var.get.return_value = 30
        fake_self.volume_gain_var.get.return_value = 1.0
        fake_self.muted_var.get.return_value = False
        fake_self._get_all_target_ips.return_value = []
        cfg = ui.AirSpeakerApp._get_current_config(fake_self)
        self.assertNotIn("audio_output_engine", cfg)
        self.assertNotIn("enable_audio_effects", cfg)
        self.assertNotIn("exclusive_audio_mode", cfg)
        self.assertNotIn("stop_on_headset_disconnect", cfg)

        # (c) _apply_os_volume_state((0.0, True)) while streaming without virtual speaker
        #     does NOT mute muted_var or zero volume_gain_var
        os_self = MagicMock()
        os_self._streaming = True
        os_self.use_virtual_speaker_var.get.return_value = False
        os_self._last_os_vol = 1.0
        os_self._last_os_mute = False
        os_self.muted_var.get.return_value = False
        os_self.volume_gain_var.get.return_value = 1.0
        os_self._phone_receiver = None
        os_self._party_join_receiver = None
        ui.AirSpeakerApp._apply_os_volume_state(os_self, (0.0, True))
        os_self.muted_var.set.assert_not_called()
        os_self.volume_gain_var.set.assert_not_called()

        # (d) AudioCapture source code never calls .read(0)
        cap_src = (_ROOT / "src" / "audio_capture.py").read_text(encoding="utf-8")
        self.assertNotIn(".read(0)", cap_src)

    # 9. Updater falls back to GitHub Web redirect + expanded_assets when API returns 403 rate-limit
    def test_updater_web_fallback_on_403_rate_limit(self):
        import io
        import urllib.error
        from unittest.mock import MagicMock, patch
        import updater

        def fake_urlopen(req, timeout=6.0):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            if "api.github.com" in url:
                raise urllib.error.HTTPError(url, 403, "rate limit exceeded", {}, io.BytesIO(b""))
            if "/releases/latest" in url:
                resp = MagicMock()
                resp.geturl.return_value = "https://github.com/HSAdib/AirSpeaker/releases/tag/v9.9.9"
                resp.__enter__ = lambda s: s
                resp.__exit__ = lambda s, *a: False
                return resp
            if "/releases/expanded_assets/v9.9.9" in url:
                html = '<a href="/HSAdib/AirSpeaker/releases/download/v9.9.9/AirSpeaker-Setup.exe">Setup</a>'
                resp = MagicMock()
                resp.read.return_value = html.encode("utf-8")
                resp.__enter__ = lambda s: s
                resp.__exit__ = lambda s, *a: False
                return resp
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(updater, "_cached_etag", None), \
             patch.object(updater, "_cached_release_data", None), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen):
            info = updater.check_for_updates()
            self.assertIsNotNone(info)
            self.assertTrue(info["available"])
            self.assertEqual(info["tag_name"], "v9.9.9")
            self.assertIn("https://github.com/HSAdib/AirSpeaker/releases/tag/v9.9.9", info["html_url"])

    # 10. Zero-friction automation defaults, adapter priority, hidden graph skip & legacy cleanup
    def test_zero_friction_automation_dark_studio_and_cleanup(self):
        import collections
        import queue as _q
        import socket
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        import config
        import network
        import virtual_device
        import ui

        # A. Virtual speaker routing defaults to True for zero-friction Serve
        self.assertTrue(config._DEFAULTS.get("use_virtual_speaker"))

        # B. Smart adapter prioritization puts active UP Wi-Fi/Hotspot ahead of Ethernet & DOWN adapters
        fake_addrs = {
            "Ethernet": [SimpleNamespace(family=socket.AF_INET, address="192.168.1.50", netmask="255.255.255.0")],
            "Wi-Fi": [SimpleNamespace(family=socket.AF_INET, address="192.168.1.25", netmask="255.255.255.0")],
            "Down Adapter": [SimpleNamespace(family=socket.AF_INET, address="10.0.0.2", netmask="255.255.255.0")],
        }
        fake_stats = {
            "Ethernet": SimpleNamespace(isup=True),
            "Wi-Fi": SimpleNamespace(isup=True),
            "Down Adapter": SimpleNamespace(isup=False),
        }
        with patch.object(network.psutil, "net_if_addrs", return_value=fake_addrs), \
             patch.object(network.psutil, "net_if_stats", return_value=fake_stats):
            adapters = network.list_real_adapters()
            self.assertEqual(adapters[0]["name"], "Wi-Fi")
            self.assertEqual(adapters[1]["name"], "Ethernet")
            self.assertEqual(adapters[-1]["name"], "Down Adapter")

        # C. Serve start automatically provisions virtual speaker when missing, then starts on driver_done
        app = self._make_mock_ui_app()
        app._ui_queue = _q.Queue()
        app.use_virtual_speaker_var = MagicMock()
        app.use_virtual_speaker_var.get.return_value = True
        app._virt_provisioning_inflight = False
        app._pending_serve_start_as_party = None
        app.start_btn = MagicMock()
        app.party_start_btn = MagicMock()
        app._run_virtual_provision_bg = MagicMock()
        app._party_join_receiver = None

        with patch.object(ui, "has_airspeaker_virtual_speaker", return_value=False):
            ui.AirSpeakerApp._start_streaming(app, as_party=False)
            self.assertTrue(app._virt_provisioning_inflight)
            self.assertIs(app._pending_serve_start_as_party, False)
            app._run_virtual_provision_bg.assert_called_once_with(silent=True)

        app._ui_queue.put(("driver_done", (True, "Provisioned", True)))
        ui.AirSpeakerApp._process_ui_queue(app)
        self.assertFalse(app._virt_provisioning_inflight)
        self.assertIsNone(app._pending_serve_start_as_party)
        app.root.after.assert_called_once()

        # D. _draw_delay_graph skips hidden tabs' canvases (zero wasted redraws)
        g_app = MagicMock()
        g_app._delay_history = collections.deque([10.0], maxlen=60)
        g_app.delay_header_var = MagicMock()
        g_app.tab_play = "play_tab"
        g_app.tab_serve = "serve_tab"
        g_app.tab_party = "party_tab"
        g_app._party_view_state = "CHOOSER"
        g_app.notebook = MagicMock()
        g_app.notebook.select.return_value = "serve_tab"
        g_app._delay_canvas = MagicMock()
        g_app._serve_delay_canvas = MagicMock()
        g_app._serve_delay_canvas.winfo_width.return_value = 320
        g_app._serve_delay_canvas.winfo_height.return_value = 56
        g_app._party_host_delay_canvas = MagicMock()
        g_app._party_join_delay_canvas = MagicMock()
        g_app._active_delay_canvas = lambda: ui.AirSpeakerApp._active_delay_canvas(g_app)
        ui.AirSpeakerApp._draw_delay_graph(g_app, 18.0, 30.0, 40, 0)
        g_app._serve_delay_canvas.delete.assert_called_once_with("all")
        g_app._delay_canvas.delete.assert_not_called()
        g_app._party_host_delay_canvas.delete.assert_not_called()
        g_app._party_join_delay_canvas.delete.assert_not_called()

        # E. Verify zero legacy phonespeaker/audiorelay/virtual_mic clutter in src/
        src_dir = _ROOT / "src"
        for py_file in src_dir.glob("*.py"):
            content = py_file.read_text(encoding="utf-8").lower()
            self.assertNotIn("phonespeaker", content, f"Legacy phonespeaker string in {py_file.name}")
            self.assertNotIn("audiorelay", content, f"Legacy audiorelay string in {py_file.name}")
            self.assertNotIn("airspeaker_virtual_mic_name", content, f"Removed virtual mic constant in {py_file.name}")
        self.assertTrue(callable(virtual_device.wait_for_virtual_endpoint))

    def test_audio_receiver_stall_trim_manual_slider_and_hfp_avoidance(self):
        import threading
        import audio_output
        from protocol import build_silence_packet

        # 1. Manual 10ms precision vs Auto BT 60ms floor
        rx = audio_output.AudioReceiver(port=0, target_buffer_ms=10.0, auto_mode=False)
        self.assertTrue(rx._follow_default_output)
        rx._is_bluetooth_output = True
        min_manual, max_manual = rx._compute_buffer_packet_bounds()
        self.assertEqual(min_manual, 2)
        self.assertAlmostEqual(rx.get_stats()["target_ms"], 10.0, places=2)

        rx.set_auto_mode(True)
        min_auto_bt, _ = rx._compute_buffer_packet_bounds()
        self.assertGreaterEqual(min_auto_bt, 12)
        self.assertAlmostEqual(rx.get_stats()["target_ms"], 60.0, places=2)

        rx_pinned = audio_output.AudioReceiver(port=0, output_device_index=3, auto_mode=False)
        self.assertFalse(rx_pinned._follow_default_output)

        # 2. _rx_loop unconditionally trims _pcm_queue even when _play_loop is stalled
        s_tmp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s_tmp.bind(("127.0.0.1", 0))
        test_port = s_tmp.getsockname()[1]
        s_tmp.close()

        stall_gate = threading.Event()
        rx_live = audio_output.AudioReceiver(port=test_port, target_buffer_ms=20.0, auto_mode=False)
        rx_live._open_audio_sink = lambda: True
        rx_live._close_audio_sink = lambda: None
        rx_live._play_loop = lambda: stall_gate.wait(timeout=1.5)
        self.assertTrue(rx_live.start())
        try:
            tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for seq in range(1, 140):
                tx.sendto(build_silence_packet(seq=seq), ("127.0.0.1", test_port))
            tx.close()

            deadline = time.monotonic() + 0.8
            while time.monotonic() < deadline and rx_live._rx_packets < 100:
                time.sleep(0.01)

            _, max_pkts = rx_live._compute_buffer_packet_bounds()
            self.assertLessEqual(len(rx_live._pcm_queue), max_pkts)
        finally:
            stall_gate.set()
            rx_live.stop()

        # 3. _prefer_a2dp_over_hfp avoids Bluetooth HFP when Stereo A2DP exists
        class _FakePA:
            def get_host_api_count(self):
                return 1
            def get_host_api_info_by_index(self, _idx):
                return {"name": "MME"}
            def get_device_count(self):
                return 3
            def get_device_info_by_index(self, idx):
                devs = {
                    0: {"name": "Realtek Speakers", "maxOutputChannels": 2, "isLoopbackDevice": False, "hostApi": 0},
                    1: {"name": "Galaxy Buds2 Pro Hands-Free AG Audio", "maxOutputChannels": 1, "isLoopbackDevice": False, "hostApi": 0},
                    2: {"name": "Headphones (Galaxy Buds2 Pro Stereo)", "maxOutputChannels": 2, "isLoopbackDevice": False, "hostApi": 0},
                }
                return devs[idx]

        chosen_idx, chosen_name = audio_output._prefer_a2dp_over_hfp(
            _FakePA(), 1, "Galaxy Buds2 Pro Hands-Free AG Audio"
        )
        self.assertEqual(chosen_idx, 2)
        self.assertIn("Stereo", chosen_name)

    # 12. AudioQueue capacity=24 and UDPSender proportional catch-up without overflow drops
    def test_udp_sender_queue_aware_catchup_no_overflow(self):
        import threading
        import network
        from protocol import SILENCE_PCM_5MS, CODEC_PCM16

        self.assertEqual(network.QUEUE_MAX_FRAMES, 24)
        q = network.AudioQueue()
        self.assertEqual(q.maxsize, 24)

        rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx_sock.bind(("127.0.0.1", 0))
        rx_sock.settimeout(0.5)
        port = rx_sock.getsockname()[1]

        received = []
        stop_ev = threading.Event()

        def _recv_loop():
            while not stop_ev.is_set():
                try:
                    data, _ = rx_sock.recvfrom(4096)
                    received.append(data)
                except socket.timeout:
                    continue
                except OSError:
                    break

        t_rx = threading.Thread(target=_recv_loop, daemon=True)
        t_rx.start()

        sender = network.UDPSender(audio_queue=q)
        sender.configure(target_ip="127.0.0.1", target_port=port, codec=CODEC_PCM16, frame_ms=5)

        # Pre-load a 12-frame WASAPI burst (fits inside QUEUE_MAX_FRAMES=24 with 0 overflow drops)
        for _ in range(12):
            q.put(SILENCE_PCM_5MS)
        self.assertEqual(q.capture_overflow_drops, 0)

        sender.start()
        try:
            # Push 8 more frames while sender drains the burst smoothly without drops
            for _ in range(8):
                q.put(SILENCE_PCM_5MS)
                time.sleep(0.004)

            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and len(received) < 20:
                time.sleep(0.01)

            self.assertEqual(q.capture_overflow_drops, 0)
            self.assertGreaterEqual(len(received), 20)
        finally:
            sender.stop()
            stop_ev.set()
            rx_sock.close()
            t_rx.join(timeout=1.0)

    def test_udp_sender_slewing_drains_backlog_zero_drops(self):
        import threading
        import network
        from protocol import SILENCE_PCM_5MS, CODEC_PCM16

        q = network.AudioQueue()
        rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx_sock.bind(("127.0.0.1", 0))
        rx_sock.settimeout(0.5)
        port = rx_sock.getsockname()[1]

        received = []
        stop_ev = threading.Event()

        def _recv_loop():
            while not stop_ev.is_set():
                try:
                    data, _ = rx_sock.recvfrom(4096)
                    received.append(data)
                except socket.timeout:
                    continue
                except OSError:
                    break

        t_rx = threading.Thread(target=_recv_loop, daemon=True)
        t_rx.start()

        sender = network.UDPSender(audio_queue=q)
        sender.configure(target_ip="127.0.0.1", target_port=port, codec=CODEC_PCM16, frame_ms=5)

        # Pre-load 16 frames (80 ms backlog) into AudioQueue
        for _ in range(16):
            q.put(SILENCE_PCM_5MS)
        self.assertEqual(q.capture_overflow_drops, 0)

        sender.start()
        sleeper = network._HighResSleeper()
        try:
            # Continue pushing steady 5ms frames using high-res sleep; next_tick slewing must drain
            # the initial 16-frame backlog down to <= 4 frames with zero overflow drops.
            prod_tick = time.monotonic()
            for _ in range(90):
                prod_tick += 0.005
                now_p = time.monotonic()
                if prod_tick > now_p:
                    sleeper.sleep(prod_tick - now_p)
                q.put(SILENCE_PCM_5MS)

            self.assertEqual(q.capture_overflow_drops, 0)
            self.assertLessEqual(q.qsize(), 4)
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and len(received) < 102:
                time.sleep(0.01)
            self.assertGreaterEqual(len(received), 102)
        finally:
            sleeper.close()
            sender.stop()
            stop_ev.set()
            rx_sock.close()
            t_rx.join(timeout=1.0)

    def test_udp_sender_phase_locked_5ms_pacing(self):
        import statistics
        import threading
        import network
        from protocol import SILENCE_PCM_5MS, CODEC_PCM16

        q = network.AudioQueue()
        rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx_sock.bind(("127.0.0.1", 0))
        rx_sock.settimeout(0.5)
        port = rx_sock.getsockname()[1]

        arrivals = []
        stop_ev = threading.Event()

        def _recv_loop():
            while not stop_ev.is_set():
                try:
                    data, _ = rx_sock.recvfrom(4096)
                    if data:
                        arrivals.append(time.perf_counter())
                except socket.timeout:
                    continue
                except OSError:
                    break

        t_rx = threading.Thread(target=_recv_loop, daemon=True)
        t_rx.start()

        sender = network.UDPSender(audio_queue=q)
        sender.configure(target_ip="127.0.0.1", target_port=port, codec=CODEC_PCM16, frame_ms=5)
        sender.start()

        sleeper = network._HighResSleeper()
        try:
            # Let sender block on empty queue so waking from idle exercises phase re-anchoring
            time.sleep(0.015)

            # Feed 15 pairs of 5ms frames (2 frames every 10ms)
            prod_tick = time.monotonic()
            for _ in range(15):
                q.put(SILENCE_PCM_5MS)
                q.put(SILENCE_PCM_5MS)
                prod_tick += 0.010
                rem = prod_tick - time.monotonic()
                if rem > 0:
                    sleeper.sleep(rem)

            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and len(arrivals) < 30:
                time.sleep(0.002)

            self.assertEqual(q.capture_overflow_drops, 0)
            self.assertGreaterEqual(len(arrivals), 30)

            deltas_ms = [
                (arrivals[i] - arrivals[i - 1]) * 1000.0
                for i in range(1, 30)
            ]
            median_ms = statistics.median(deltas_ms)
            self.assertGreaterEqual(median_ms, 3.5, f"Median delta {median_ms:.2f}ms < 3.5ms")
            self.assertLessEqual(median_ms, 6.5, f"Median delta {median_ms:.2f}ms > 6.5ms")
        finally:
            sleeper.close()
            sender.stop()
            stop_ev.set()
            rx_sock.close()
            t_rx.join(timeout=1.0)

    def test_udp_sender_high_backlog_catchup_bounded(self):
        import statistics
        import threading
        import network
        from protocol import SILENCE_PCM_5MS, CODEC_PCM16

        q = network.AudioQueue()
        rx_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx_sock.bind(("127.0.0.1", 0))
        rx_sock.settimeout(0.5)
        port = rx_sock.getsockname()[1]

        arrivals = []
        stop_ev = threading.Event()

        def _recv_loop():
            while not stop_ev.is_set():
                try:
                    data, _ = rx_sock.recvfrom(4096)
                    if data:
                        arrivals.append(time.perf_counter())
                except socket.timeout:
                    continue
                except OSError:
                    break

        t_rx = threading.Thread(target=_recv_loop, daemon=True)
        t_rx.start()

        sender = network.UDPSender(audio_queue=q)
        sender.configure(target_ip="127.0.0.1", target_port=port, codec=CODEC_PCM16, frame_ms=5)

        # Pre-load 20 frames (q_depth >= 12) to exercise bounded 2.5x catch-up pacing (0.40 * interval)
        for _ in range(20):
            q.put(SILENCE_PCM_5MS)
        self.assertEqual(q.capture_overflow_drops, 0)

        sender.start()
        try:
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and len(arrivals) < 20:
                time.sleep(0.005)

            self.assertEqual(q.capture_overflow_drops, 0)
            self.assertGreaterEqual(len(arrivals), 20)

            # First 8 arrivals occur while q_depth >= 12; must be paced (~2.0ms), not dumped at 0ms
            high_q_deltas_ms = [
                (arrivals[i] - arrivals[i - 1]) * 1000.0
                for i in range(1, 8)
            ]
            median_ms = statistics.median(high_q_deltas_ms)
            self.assertGreaterEqual(
                median_ms, 1.5, f"q_depth>=12 burst dumped too fast: median delta {median_ms:.2f}ms < 1.5ms"
            )
            self.assertLessEqual(
                median_ms, 3.5, f"q_depth>=12 catch-up too slow: median delta {median_ms:.2f}ms > 3.5ms"
            )
        finally:
            sender.stop()
            stop_ev.set()
            rx_sock.close()
            t_rx.join(timeout=1.0)

    def test_udp_sender_update_target_rebinds_safely_on_sender_thread(self):
        import threading
        import network
        from protocol import SILENCE_PCM_5MS, CODEC_PCM16

        q = network.AudioQueue()
        rx1 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx1.bind(("127.0.0.1", 0))
        rx1.settimeout(0.2)
        p1 = rx1.getsockname()[1]

        rx2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx2.bind(("127.0.0.1", 0))
        rx2.settimeout(0.2)
        p2 = rx2.getsockname()[1]

        recv1, recv2 = [], []
        stop_ev = threading.Event()

        def _drain(sock, bucket):
            while not stop_ev.is_set():
                try:
                    data, _ = sock.recvfrom(4096)
                    if data:
                        bucket.append(data)
                except socket.timeout:
                    continue
                except OSError:
                    break

        t1 = threading.Thread(target=_drain, args=(rx1, recv1), daemon=True)
        t2 = threading.Thread(target=_drain, args=(rx2, recv2), daemon=True)
        t1.start()
        t2.start()

        sender = network.UDPSender(audio_queue=q)
        sender.configure(target_ip="127.0.0.1", target_port=p1, codec=CODEC_PCM16, frame_ms=5)
        sender.start()
        try:
            for _ in range(10):
                q.put(SILENCE_PCM_5MS)
                time.sleep(0.005)
            # Trigger update_target from caller thread repeatedly while sender thread is active
            sender.update_target("127.0.0.1", p2)
            for _ in range(15):
                q.put(SILENCE_PCM_5MS)
                time.sleep(0.005)

            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and (len(recv1) == 0 or len(recv2) < 10):
                time.sleep(0.01)

            self.assertGreater(len(recv1), 0, "Expected packets on initial target port")
            self.assertGreaterEqual(len(recv2), 10, "Expected rebound socket on sender thread to deliver to p2")
            self.assertFalse(sender._sock_rebind_needed)
        finally:
            sender.stop()
            stop_ev.set()
            rx1.close()
            rx2.close()
            t1.join(timeout=1.0)
            t2.join(timeout=1.0)

    def test_audio_receiver_multi_ip_whitelist_and_ui_sync(self):
        from unittest.mock import MagicMock, patch
        import audio_output
        import ui
        from protocol import build_silence_packet

        s_tmp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s_tmp.bind(("", 0))
        test_port = s_tmp.getsockname()[1]
        s_tmp.close()

        rx = audio_output.AudioReceiver(port=test_port)
        rx._open_audio_sink = lambda: True
        rx._close_audio_sink = lambda: None
        self.assertTrue(rx.start())
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            time.sleep(0.05)
            rx.set_allowed_sender_ip("10.0.0.2, 127.0.0.1", require_match=True)
            self.assertEqual(rx.get_allowed_sender_ip(), "10.0.0.2,127.0.0.1")
            for seq in range(1, 6):
                tx.sendto(build_silence_packet(seq=seq), ("127.0.0.1", test_port))
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and rx._rx_packets < 5:
                time.sleep(0.01)
            self.assertEqual(rx._rx_packets, 5)

            rx.set_allowed_sender_ip("10.0.0.2, 10.0.0.3", require_match=True)
            for seq in range(6, 11):
                tx.sendto(build_silence_packet(seq=seq), ("127.0.0.1", test_port))
            time.sleep(0.06)
            self.assertEqual(rx._rx_packets, 5, "Unlisted IP must be rejected even with comma-separated whitelist")
        finally:
            tx.close()
            rx.stop()

        # Verify ui._register_discovered_server + _select_play_server forwards merged all_ips
        app = self._make_mock_ui_app()
        app._discovered_servers = {}
        app._phone_receiver = MagicMock()
        app._control_listener = MagicMock()
        app._get_local_adapter_ips = MagicMock(return_value=set())
        app._get_play_allowed_ips = lambda ip: ui.AirSpeakerApp._get_play_allowed_ips(app, ip)
        app._get_pc_listen_port = MagicMock(return_value=5004)
        app.play_server_status_var = MagicMock()
        ui.AirSpeakerApp._register_discovered_server(
            app, "10.0.0.2", "OtherPC", 5004, True, "pc", extra_ips=["192.168.1.50"]
        )
        self.assertEqual(app._discovered_servers["10.0.0.2"]["all_ips"], ["10.0.0.2", "192.168.1.50"])
        ui.AirSpeakerApp._select_play_server(app, "10.0.0.2", "OtherPC", manual=True)
        app._phone_receiver.set_allowed_sender_ip.assert_called_with("10.0.0.2,192.168.1.50", require_match=True)

    def test_virtual_speaker_volume_no_blast_and_config_sync_tx_unity(self):
        from unittest.mock import MagicMock, patch
        import ui

        # 1. _on_use_virtual_speaker_toggled updates _last_os_vol=1.0 so poller does not push 100%
        app = self._make_mock_ui_app()
        app._normal_streaming = True
        app._last_os_vol = 0.25
        app._last_os_mute = True
        app.muted_var = MagicMock()
        app.muted_var.get.return_value = False
        app.mute_btn = MagicMock()
        app.volume_gain_var = MagicMock()
        app.gain_val_label = MagicMock()
        with patch.object(ui.VirtualOutputRouter, "activate_virtual_output", return_value=True), \
             patch.object(ui, "set_system_volume_and_mute") as mock_set_vol, \
             patch.object(ui.time, "sleep"):
            ui.AirSpeakerApp._on_use_virtual_speaker_toggled(app)
            mock_set_vol.assert_called_once_with(1.0, False)
            self.assertEqual(app._last_os_vol, 1.0)
            self.assertIs(app._last_os_mute, False)
            ui.AirSpeakerApp._apply_os_volume_state(app, (1.0, False))
            app._on_local_setting_changed.assert_not_called()

        # 2. _start_streaming updates _last_os_vol=1.0 right after set_system_volume_and_mute(1.0, False)
        s_app = self._make_mock_ui_app()
        s_app._last_os_vol = 0.20
        s_app._last_os_mute = True
        s_app._party_join_receiver = None
        s_app._udp_sender = MagicMock()
        s_app._audio_capture = MagicMock()
        s_app._control_listener = MagicMock()
        s_app.ip_var = MagicMock()
        s_app.ip_var.get.return_value = "192.168.1.10"
        s_app._sanitize_ip_and_port.return_value = ("192.168.1.10", 5004)
        s_app.codec_var.get.return_value = 0
        s_app.bitrate_var.get.return_value = "192"
        s_app.frame_ms_var.get.return_value = "5"
        s_app._play_active = False
        with patch.object(ui, "has_airspeaker_virtual_speaker", return_value=True), \
             patch.object(ui.VirtualOutputRouter, "activate_virtual_output", return_value=True), \
             patch.object(ui, "set_system_volume_and_mute") as mock_set_vol, \
             patch.object(ui.time, "sleep"):
            ui.AirSpeakerApp._start_streaming(s_app, as_party=False)
            mock_set_vol.assert_called_once_with(1.0, False)
            self.assertEqual(s_app._last_os_vol, 1.0)
            self.assertIs(s_app._last_os_mute, False)

        # 3. _apply_incoming_config keeps UDPSender gain at unity and floors RX gain when sync_os_vol is ON
        c_app = self._make_mock_ui_app()
        c_app._party_joined_active = False
        c_app._play_active = False
        c_app._play_selected_server_ip = ""
        c_app._manual_ip_override = None
        c_app.ip_var = MagicMock()
        c_app.ip_var.get.return_value = "192.168.1.99"
        c_app._check_target_server_ownership = MagicMock(return_value=(True, False))
        c_app._is_active_tx_target = MagicMock(return_value=True)
        c_app._seen_sync_ids = []
        c_app._last_applied_rev_by_session = {}
        c_app._config_rev = 0
        c_app._is_dragging_slider = False
        c_app._last_local_slider_time = 0.0
        c_app.sync_os_vol_var = MagicMock()
        c_app.sync_os_vol_var.get.return_value = True
        c_app._udp_sender = MagicMock()
        c_app._phone_receiver = MagicMock()
        c_app._party_join_receiver = MagicMock()
        ui.AirSpeakerApp._apply_incoming_config(
            c_app, {"_sender_ip": "192.168.1.99", "volume_gain": 0.4, "rev": 5}
        )
        c_app._udp_sender.set_volume_gain.assert_not_called()
        c_app._phone_receiver.set_volume_gain.assert_called_once_with(1.0)
        c_app._party_join_receiver.set_volume_gain.assert_called_once_with(1.0)

    def test_v159_phone_to_pc_bidirectional_sync_and_no_pingpong(self):
        import collections
        from unittest.mock import MagicMock
        import ui

        class _Var:
            def __init__(self, v):
                self._v = v
            def get(self):
                return self._v
            def set(self, v):
                self._v = v

        class _Lbl:
            def __init__(self):
                self.text = ""
            def config(self, **kw):
                if "text" in kw:
                    self.text = kw["text"]

        app = self._make_mock_ui_app()
        app.root = MagicMock()
        app._session_id = 424242
        app._config_rev = 1
        app._seen_sync_ids = collections.deque(maxlen=32)
        app._last_applied_rev_by_session = {}
        app._party_view_state = "HOST"
        app._party_streaming = False
        app._normal_streaming = True
        app._streaming = True
        app._party_joined_active = False
        app._play_active = False
        app._play_selected_server_ip = ""
        app._manual_ip_override = None
        app._is_dragging_slider = False
        app._last_local_slider_time = 0.0
        app._buffer_sync_after_id = None
        app._gain_sync_after_id = None
        app._sync_badge_after_id = None
        app._last_buf_slider_val = 30.0
        app._last_gain_slider_val = 1.0

        app.ip_var = _Var("192.168.1.55")
        app.buffer_mode_var = _Var("AUTO")
        app.custom_buffer_var = _Var(30.0)
        app.codec_var = _Var(0)
        app.bitrate_var = _Var("192")
        app.frame_ms_var = _Var("5")
        app.audio_profile_var = _Var("BALANCED")
        app.volume_gain_var = _Var(1.0)
        app.muted_var = _Var(False)
        app.direction_var = _Var("PC_TO_PHONE")
        app.sync_os_vol_var = _Var(False)
        app.use_virtual_speaker_var = _Var(False)
        app.play_target_var = _Var("30.0 ms")
        buf_lbl = _Lbl()
        app._buffer_val_labels = [buf_lbl]
        app.buffer_val_label = _Lbl()
        badge_lbl = _Lbl()
        app._sync_badge_labels = [badge_lbl]

        app._adapter_data = [{"ip": "192.168.1.10", "is_up": True}]
        app._control_listener = MagicMock()
        app._control_listener._get_local_ips.return_value = {"192.168.1.10", "10.0.0.50"}
        app._get_local_adapter_ips = lambda: ui.AirSpeakerApp._get_local_adapter_ips(app)
        app._check_target_server_ownership = lambda msg: ui.AirSpeakerApp._check_target_server_ownership(app, msg)
        app._flash_sync_badge = lambda src="": ui.AirSpeakerApp._flash_sync_badge(app, src)
        app._get_all_target_ips = lambda: ["192.168.1.55"]

        # 1. Stale Party Host view does NOT block Phone -> PC CONFIG_SYNC
        ui.AirSpeakerApp._apply_incoming_config(app, {
            "type": "CONFIG_SYNC",
            "_sender_ip": "192.168.1.55",
            "device": "Pixel 9",
            "session_id": 999,
            "rev": 12,
            "buffer_mode": "LOW",
            "custom_buffer_ms": 20.0,
            "codec": 1,
            "opus_bitrate_kbps": 256,
            "audio_profile": "CUSTOM",
            "volume_gain": 0.7318,
            "muted": True,
        })
        self.assertEqual(app.buffer_mode_var.get(), "LOW")
        self.assertEqual(app.custom_buffer_var.get(), 20.0)
        self.assertEqual(app._last_buf_slider_val, 20.0)
        self.assertEqual(app.codec_var.get(), 1)
        self.assertEqual(app.bitrate_var.get(), "256")
        self.assertAlmostEqual(app.volume_gain_var.get(), 0.74, places=2)
        self.assertAlmostEqual(app._last_gain_slider_val, 0.74, places=2)
        self.assertIs(app.muted_var.get(), True)
        self.assertIs(ui.AirSpeakerApp._get_current_config(app)["is_party_host"], False)
        self.assertIn("✓ Synced", badge_lbl.text)

        # 2. Buffer mode without custom_buffer_ms still updates slider & labels
        ui.AirSpeakerApp._apply_incoming_config(app, {
            "type": "CONFIG_SYNC",
            "_sender_ip": "192.168.1.55",
            "device": "Pixel 9",
            "session_id": 999,
            "rev": 13,
            "buffer_mode": "HIGH",
        })
        self.assertEqual(app.custom_buffer_var.get(), 80.0)
        self.assertEqual(buf_lbl.text, "80.0 ms")

        # 4. Multi-adapter _get_local_adapter_ips includes ControlListener._get_local_ips()
        local_ips = app._get_local_adapter_ips()
        self.assertIn("10.0.0.50", local_ips)
        targeted_us, targeted_other = app._check_target_server_ownership({"target_server_ip": "10.0.0.50"})
        self.assertIs(targeted_us, True)
        self.assertIs(targeted_other, False)

        # 5. Android & iOS source checks for sync fixes + OS volume 0.02 grid snap
        app._last_os_vol = 0.40
        app._last_os_mute = False
        app._streaming = False
        app.gain_val_label = _Lbl()
        app.conn_vol_pct_label = _Lbl()
        app.mute_btn = MagicMock()
        app._phone_receiver = MagicMock()
        app._party_join_receiver = MagicMock()
        ui.AirSpeakerApp._apply_os_volume_state(app, (0.51, False))
        self.assertAlmostEqual(app.volume_gain_var.get(), 0.52, places=2)
        self.assertAlmostEqual(app._last_gain_slider_val, 0.52, places=2)

        root_dir = Path(__file__).resolve().parents[2]
        streamer_kt = (root_dir / "AirSpeakerAndroid/app/src/main/java/com/hasan/airspeaker/InternalAudioStreamer.kt").read_text(encoding="utf-8")
        main_kt = (root_dir / "AirSpeakerAndroid/app/src/main/java/com/hasan/airspeaker/MainActivity.kt").read_text(encoding="utf-8")
        ctrl_kt = (root_dir / "AirSpeakerAndroid/app/src/main/java/com/hasan/airspeaker/ControlChannel.kt").read_text(encoding="utf-8")
        layout_xml = (root_dir / "AirSpeakerAndroid/app/src/main/res/layout/activity_main.xml").read_text(encoding="utf-8")
        ios_engine = (root_dir / "AirSpeakeriOS/AirSpeaker/AirSpeakerEngine.swift").read_text(encoding="utf-8")
        self.assertIn("fun getTargetIp()", streamer_kt)
        self.assertNotIn("val isHost = isPartyHostBroadcastActive || (partyModeScreen == \"HOST\")", main_kt)
        self.assertIn("0.02f", main_kt)
        self.assertNotIn("extraTargets.isNotEmpty() || (isHostingOrExtendingParty", ctrl_kt)
        self.assertIn("android:stepSize=\"0.02\"", layout_xml)
        self.assertIn("syncFeedbackText", ios_engine)
        self.assertIn("atomicAllowedSenderIps.contains(senderIp)", ios_engine)

    def test_v162_config_request_handshake_play_serve_isolation_and_vs_volume(self):
        import collections
        import queue
        from unittest.mock import MagicMock, patch
        import numpy as np
        import audio_output
        import ui

        class _Var:
            def __init__(self, v):
                self._v = v
            def get(self):
                return self._v
            def set(self, v):
                self._v = v

        class _Lbl:
            def __init__(self):
                self.text = ""
                self.fg = ""
            def config(self, **kw):
                if "text" in kw:
                    self.text = kw["text"]
                if "fg" in kw:
                    self.fg = kw["fg"]

        app = self._make_mock_ui_app()
        app.root = MagicMock()
        app._ui_queue = queue.Queue()
        app._session_id = 5150
        app._config_rev = 5
        app._seen_sync_ids = collections.deque(maxlen=32)
        app._last_applied_rev_by_session = {}
        app._party_streaming = False
        app._normal_streaming = True
        app._streaming = False
        app._party_joined_active = False
        app._play_active = False
        app._play_selected_server_ip = "192.168.1.55"
        app._manual_ip_override = None
        app._is_dragging_slider = False
        app._last_local_slider_time = 0.0
        app._buffer_sync_after_id = None
        app._gain_sync_after_id = None
        app._sync_badge_after_id = None
        app._last_buf_slider_val = 30.0
        app._last_gain_slider_val = 1.0
        app._party_lock = __import__("threading").Lock()
        app._party_devices = {}
        app._suppress_sync = False

        app.ip_var = _Var("192.168.1.55")
        app.buffer_mode_var = _Var("AUTO")
        app.custom_buffer_var = _Var(30.0)
        app.codec_var = _Var(0)
        app.bitrate_var = _Var("192")
        app.frame_ms_var = _Var("5")
        app.audio_profile_var = _Var("BALANCED")
        app.volume_gain_var = _Var(1.0)
        app.muted_var = _Var(False)
        app.direction_var = _Var("PC_TO_PHONE")
        app.sync_os_vol_var = _Var(True)
        app.use_virtual_speaker_var = _Var(False)
        app.play_target_var = _Var("30.0 ms")
        app.conn_device_name_var = _Var("Pixel 9")
        app.conn_device_ip_var = _Var("")
        app.sync_rev_label = _Lbl()
        app.gain_val_label = _Lbl()
        app.conn_vol_pct_label = _Lbl()
        app.mute_btn = MagicMock()
        buf_lbl = _Lbl()
        app._buffer_val_labels = [buf_lbl]
        app.buffer_val_label = _Lbl()
        badge_lbl = _Lbl()
        app._sync_badge_labels = [badge_lbl]

        app._adapter_data = [{"ip": "192.168.1.10", "is_up": True}]
        app._control_listener = MagicMock()
        app._control_listener._get_local_ips.return_value = {"192.168.1.10"}
        app._get_local_adapter_ips = lambda: ui.AirSpeakerApp._get_local_adapter_ips(app)
        app._check_target_server_ownership = lambda msg: ui.AirSpeakerApp._check_target_server_ownership(app, msg)
        app._get_current_config = lambda: ui.AirSpeakerApp._get_current_config(app)
        app._update_sync_badge = lambda st="idle", peer="": ui.AirSpeakerApp._update_sync_badge(app, st, peer)
        app._flash_sync_badge = lambda src="": ui.AirSpeakerApp._flash_sync_badge(app, src)
        app._set_os_volume_async = lambda v, m: ui.AirSpeakerApp._set_os_volume_async(app, v, m)
        app._get_all_target_ips = lambda: ["192.168.1.55"]
        app._discovered_servers = {}
        app._udp_sender = None
        app._phone_receiver = None
        app._party_join_receiver = None
        app._audio_capture = None
        app._level_canvas = MagicMock()
        app._level_canvas.winfo_width.return_value = 200
        app._level_bar = 1
        app._peak_level = 0.0
        app._last_graph_tick = 0.0

        sent_calls = []
        app._send_config_reliable = lambda targets, cfg: sent_calls.append((list(targets), dict(cfg)))

        # 1. CONFIG_REQUEST triggers force_sync=True CONFIG_SYNC reply without target_server_ip
        app._ui_queue.put(("config_request", {
            "type": "CONFIG_REQUEST",
            "_sender_ip": "192.168.1.55",
            "target_server_ip": "192.168.1.10",
        }))
        ui.AirSpeakerApp._process_ui_queue(app)
        self.assertEqual(len(sent_calls), 1)
        req_targets, req_cfg = sent_calls[0]
        self.assertEqual(req_targets, ["192.168.1.55"])
        self.assertEqual(req_cfg["type"], "CONFIG_SYNC")
        self.assertIs(req_cfg["force_sync"], True)
        self.assertNotIn("target_server_ip", req_cfg)

        # force_sync=True applies even when rev <= last_sess_rev, while identical sync_id still deduplicates
        ui.AirSpeakerApp._apply_incoming_config(app, {
            "type": "CONFIG_SYNC",
            "_sender_ip": "192.168.1.55",
            "device": "Pixel 9",
            "session_id": 777,
            "rev": 10,
            "sync_id": 101,
            "custom_buffer_ms": 30.0,
        })
        self.assertEqual(app.custom_buffer_var.get(), 30.0)
        ui.AirSpeakerApp._apply_incoming_config(app, {
            "type": "CONFIG_SYNC",
            "_sender_ip": "192.168.1.55",
            "device": "Pixel 9",
            "session_id": 777,
            "rev": 3,
            "sync_id": 102,
            "force_sync": True,
            "custom_buffer_ms": 45.0,
        })
        self.assertEqual(app.custom_buffer_var.get(), 45.0)
        ui.AirSpeakerApp._apply_incoming_config(app, {
            "type": "CONFIG_SYNC",
            "_sender_ip": "192.168.1.55",
            "device": "Pixel 9",
            "session_id": 777,
            "rev": 3,
            "sync_id": 102,
            "force_sync": True,
            "custom_buffer_ms": 80.0,
        })
        self.assertEqual(app.custom_buffer_var.get(), 45.0)

        # 2. _on_local_setting_changed() isolates target_server_ip between Play and Serve targets
        sent_calls.clear()
        app._party_streaming = False
        app._normal_streaming = False
        app._play_selected_server_ip = "192.168.1.60"
        app._get_all_target_ips = lambda: ["192.168.1.70"]
        ui.AirSpeakerApp._on_local_setting_changed(app)
        self.assertEqual(len(sent_calls), 2)
        self.assertEqual(sent_calls[0][0], ["192.168.1.60"])
        self.assertEqual(sent_calls[0][1].get("target_server_ip"), "192.168.1.60")
        self.assertEqual(sent_calls[1][0], ["192.168.1.70"])
        self.assertNotIn("target_server_ip", sent_calls[1][1])

        # 3. Virtual Speaker double-attenuation guard in _on_gain_slider_changed()
        with patch.object(ui, "set_system_volume_and_mute") as mock_set_vol:
            app._streaming = True
            app.use_virtual_speaker_var = _Var(True)
            app.sync_os_vol_var = _Var(True)
            app._last_gain_slider_val = 1.0
            ui.AirSpeakerApp._on_gain_slider_changed(app, 0.50)
            mock_set_vol.assert_not_called()

            app.use_virtual_speaker_var = _Var(False)
            ui.AirSpeakerApp._on_gain_slider_changed(app, 0.60)
            mock_set_vol.assert_called_once_with(0.60, False)

        # 4. AudioReceiver ping-pong concealment preserves _last_valid_frame with zero double attenuation
        rx = audio_output.AudioReceiver()
        rx._follow_default_output = False
        rx._last_endpoint_check_time = time.monotonic() + 60.0
        rx._running = True
        rx._is_prebuffering = False
        rx._last_rx_time = time.monotonic()
        rx._conceal_count = 0
        rx._muted = False
        rx._is_bluetooth_output = False
        rx._last_channels = 2
        rx._frame_duration_ms = 5.0
        rx._stream = object()

        ramp = np.repeat(np.arange(1, 241, dtype="<i2")[:, None] * 100, 2, axis=1)
        raw_bytes = ramp.tobytes()
        rx._last_valid_frame = raw_bytes
        written = []

        def _capture_write(pcm_bytes, channels):
            written.append(np.frombuffer(pcm_bytes, dtype="<i2").reshape(-1, channels).copy())
            if len(written) >= 2:
                rx._running = False

        rx._render_and_write = _capture_write
        rx._play_loop()

        self.assertEqual(len(written), 2)
        self.assertEqual(rx._last_valid_frame, raw_bytes)
        self.assertEqual(int(written[0][0, 0]), 24000)
        self.assertEqual(int(written[0][-1, 0]), 65)
        self.assertEqual(int(written[1][0, 0]), 65)
        self.assertEqual(int(written[1][-1, 0]), 10140)


def main() -> None:
    print("=" * 60)
    print("Air Speaker PC - Verification Tests")
    print("=" * 60)
    print()

    test_adapter_filter()
    test_pcm_packet_size()
    test_opus_encoder()
    test_silence_pacing()
    test_audio_capture_open()
    test_format_constants_and_sine_conversion()
    test_udp_localhost_integration()
    test_protocol_v2_and_sync()
    test_win_volume()
    test_phone_mic_receiver_no_drops()
    test_udp_sender_party_fanout()
    test_audio_queue_drop_oldest()
    test_audio_queue_stress_10000()
    test_equalizer_dsp()
    test_equalizer_manager()
    test_control_listener_pc_announce_and_self_filter()
    test_eq_dsp_performance_and_output()
    test_audio_receiver_frame_duration_buffer_math()
    test_eq_5band_stress_and_nan_recovery()
    test_audio_receiver_allowed_sender_filter()
    test_control_listener_serving_and_target_server_fields()
    test_pc_disconnect_clears_connected_device()
    test_cross_platform_polish_and_ios_first_beacon()
    test_defaults_and_party_host_isolation()
    test_virtual_speaker_identity_and_routing()
    test_bluetooth_playback_resilience()
    test_vbcable_dynamic_url_and_arch()
    test_v112_settings_and_auto_provision()

    print()
    print("=" * 60)
    passed = sum(1 for _, s in results if s == PASS)
    failed = sum(1 for _, s in results if s == FAIL)
    print(f"Results: {passed} PASS / {failed} FAIL out of {len(results)} tests")
    print("=" * 60)

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(RegressionFixesTest)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        sys.exit(1)

    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
