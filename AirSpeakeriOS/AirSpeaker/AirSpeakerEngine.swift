//
//  AirSpeakerEngine.swift
//  AirSpeaker
//
//  Full native iOS audio streaming, jitter buffering, microphone transmission,
//  multi-device party mode daisy-chain relay, and control protocol.
//  100% wire-compatible with Windows, Linux, macOS, and Android (Air Speaker v1.0).
//

import Foundation
import UIKit
import AVFoundation
import CoreMedia
import ReplayKit
import Combine

// MARK: - Party Models
public struct PartyMember: Identifiable, Equatable {
    public let id: String
    public let name: String
    public let ip: String
    public var lastSeen: Date
    public var isManual: Bool

    public init(name: String, ip: String, isManual: Bool = false) {
        self.id = "\(name)_\(ip)"
        self.name = name
        self.ip = ip
        self.lastSeen = Date()
        self.isManual = isManual
    }
}

public struct DiscoveredHost: Identifiable, Equatable {
    public let id: String
    public let name: String
    public let ip: String
    public let port: Int
    public var isExtended: Bool
    public var lastSeen: Date

    public init(name: String, ip: String, port: Int = 5004, isExtended: Bool = false) {
        self.id = "\(name)_\(ip)_\(port)"
        self.name = name
        self.ip = ip
        self.port = port
        self.isExtended = isExtended
        self.lastSeen = Date()
    }
}

// MARK: - Thread-safe Atomic Counter Helper
final class AtomicInt {
    private var val: Int = 0
    private let lock = NSLock()

    var value: Int {
        lock.lock()
        defer { lock.unlock() }
        return val
    }

    func increment() {
        lock.lock()
        val += 1
        lock.unlock()
    }

    func decrement() {
        lock.lock()
        if val > 0 { val -= 1 }
        lock.unlock()
    }

    func reset() {
        lock.lock()
        val = 0
        lock.unlock()
    }
}

// MARK: - 5-Band Biquad Equalizer Config & DSP
public struct StudioEQConfig: Codable, Equatable {
    public var enabled: Bool = false
    public var presetName: String = "Flat"
    public var bands: [Float] = [0, 0, 0, 0, 0] // 60Hz, 230Hz, 910Hz, 3.6kHz, 14kHz

    public init(enabled: Bool = false, presetName: String = "Flat", bands: [Float] = [0, 0, 0, 0, 0]) {
        self.enabled = enabled
        self.presetName = presetName
        self.bands = (bands + [0, 0, 0, 0, 0]).prefix(5).map { $0 }
    }
}

public final class Swift5BandBiquadDSP {
    private struct Coeffs {
        var b0: Double = 1.0
        var b1: Double = 0.0
        var b2: Double = 0.0
        var a1: Double = 0.0
        var a2: Double = 0.0
        var active: Bool = false
    }
    private let lock = NSLock()
    private var coeffs: [Coeffs] = Array(repeating: Coeffs(), count: 5)
    private var z1 = [[Double]](repeating: [0.0, 0.0], count: 5)
    private var z2 = [[Double]](repeating: [0.0, 0.0], count: 5)
    private var isEnabled: Bool = false
    private var preampGain: Double = 1.0
    private var sampleRate: Double = 48000.0
    private var eqMix: Double = 0.0
    private var limiterEnv: Double = 0.0
    private var needsStateReset: Bool = false
    private var lastChannels: Int = 2

    public func reset() {
        lock.lock()
        needsStateReset = true
        lock.unlock()
    }

    public func setGains(enabled: Bool, gains: [Float], sampleRate srIn: Double = 48000.0) {
        let freqs: [Double] = [60.0, 230.0, 910.0, 3600.0, 14000.0]
        let sr: Double = max(8000.0, srIn)
        let q: Double = 1.15
        var anyActive = false
        var maxPosDb: Double = 0.0
        var newCoeffs = Array(repeating: Coeffs(), count: 5)

        for i in 0..<5 {
            let raw = i < gains.count ? gains[i] : 0.0
            let g = raw.isFinite ? Double(max(-12.0, min(12.0, raw))) : 0.0
            if g > maxPosDb { maxPosDb = g }
            if abs(g) <= 0.05 {
                newCoeffs[i] = Coeffs(b0: 1.0, b1: 0.0, b2: 0.0, a1: 0.0, a2: 0.0, active: false)
                continue
            }
            anyActive = true
            let fc = min(freqs[i], 0.45 * sr)
            let A = pow(10.0, g / 40.0)
            let w0 = 2.0 * Double.pi * fc / sr
            let alpha = sin(w0) / (2.0 * q)
            let cos_w0 = cos(w0)
            let a0 = 1.0 + alpha / A

            newCoeffs[i] = Coeffs(
                b0: (1.0 + alpha * A) / a0,
                b1: (-2.0 * cos_w0) / a0,
                b2: (1.0 - alpha * A) / a0,
                a1: (-2.0 * cos_w0) / a0,
                a2: (1.0 - alpha / A) / a0,
                active: true
            )
        }

        let nextEnabled = enabled && anyActive
        let nextPreamp = (anyActive && maxPosDb > 0.05) ? pow(10.0, -0.75 * maxPosDb / 20.0) : 1.0

        lock.lock()
        self.sampleRate = sr
        self.coeffs = newCoeffs
        self.preampGain = nextPreamp
        self.isEnabled = nextEnabled
        lock.unlock()
    }

    private func snapshotAndPrepareState(channels: Int) -> (Bool, Double, Double, [Coeffs]) {
        lock.lock()
        let isEn = isEnabled
        let preamp = preampGain
        let sr = sampleRate
        let localCoeffs = coeffs
        let shouldReset = needsStateReset
        if shouldReset { needsStateReset = false }
        lock.unlock()

        if shouldReset || channels != lastChannels {
            for i in 0..<5 {
                z1[i][0] = 0.0; z1[i][1] = 0.0
                z2[i][0] = 0.0; z2[i][1] = 0.0
            }
            limiterEnv = 0.0
            lastChannels = channels
        }
        return (isEn, preamp, sr, localCoeffs)
    }

    /// Zero-allocation RX float stereo pass combining EQ + headroom + smooth wet/dry crossfade + stereo-linked peak limiter.
    public func processFloatStereo(
        left: UnsafeMutablePointer<Float>,
        right: UnsafeMutablePointer<Float>,
        frameCount: Int,
        gain: Float
    ) {
        let (isEn, preamp, sr, localCoeffs) = snapshotAndPrepareState(channels: 2)
        guard frameCount > 0 else { return }

        let safeGain: Float = gain.isFinite ? max(0.0, min(2.0, gain)) : 1.0
        let dGain = Double(safeGain)
        let applyGain = abs(safeGain - 1.0) > 0.001

        if !isEn && eqMix <= 0.0001 && !(applyGain && safeGain > 1.0) {
            if applyGain {
                for n in 0..<frameCount {
                    left[n] = Float(max(-1.0, min(1.0, Double(left[n]) * dGain)))
                    right[n] = Float(max(-1.0, min(1.0, Double(right[n]) * dGain)))
                }
            }
            return
        }

        let mixTarget: Double = isEn ? 1.0 : 0.0
        let mixStep: Double = 1.0 / (0.012 * sr)
        let attCoeff: Double = exp(-1.0 / (0.001 * sr))
        let relCoeff: Double = exp(-1.0 / (0.100 * sr))
        let limThresh: Double = 0.96

        for n in 0..<frameCount {
            if eqMix < mixTarget {
                eqMix = min(mixTarget, eqMix + mixStep)
            } else if eqMix > mixTarget {
                eqMix = max(mixTarget, eqMix - mixStep)
            }
            let wetMix = eqMix
            let dryMix = 1.0 - wetMix

            let dryL = Double(left[n])
            let dryR = Double(right[n])
            var mixL = dryL
            var mixR = dryR

            if wetMix > 0.0 {
                var xL = dryL * preamp
                var xR = dryR * preamp
                var okL = true
                var okR = true

                for b in 0..<5 {
                    let c = localCoeffs[b]
                    if !c.active { continue }

                    if okL {
                        let yL = c.b0 * xL + z1[b][0]
                        let nz1L = c.b1 * xL - c.a1 * yL + z2[b][0]
                        let nz2L = c.b2 * xL - c.a2 * yL
                        if yL.isFinite && nz1L.isFinite && nz2L.isFinite {
                            z1[b][0] = nz1L
                            z2[b][0] = nz2L
                            xL = yL
                        } else {
                            z1[b][0] = 0.0; z2[b][0] = 0.0
                            okL = false
                        }
                    }
                    if okR {
                        let yR = c.b0 * xR + z1[b][1]
                        let nz1R = c.b1 * xR - c.a1 * yR + z2[b][1]
                        let nz2R = c.b2 * xR - c.a2 * yR
                        if yR.isFinite && nz1R.isFinite && nz2R.isFinite {
                            z1[b][1] = nz1R
                            z2[b][1] = nz2R
                            xR = yR
                        } else {
                            z1[b][1] = 0.0; z2[b][1] = 0.0
                            okR = false
                        }
                    }
                }

                if !okL { xL = dryL }
                if !okR { xR = dryR }
                mixL = dryMix * dryL + wetMix * xL
                mixR = dryMix * dryR + wetMix * xR
            }
            if applyGain {
                mixL *= dGain
                mixR *= dGain
            }

            let peak = max(abs(mixL), abs(mixR))
            if peak > limiterEnv {
                limiterEnv = attCoeff * limiterEnv + (1.0 - attCoeff) * peak
            } else {
                limiterEnv = relCoeff * limiterEnv + (1.0 - relCoeff) * peak
            }
            let limGain = limiterEnv > limThresh ? (limThresh / limiterEnv) : 1.0

            left[n] = (mixL * limGain).isFinite ? Float(max(-1.0, min(1.0, mixL * limGain))) : 0.0
            right[n] = (mixR * limGain).isFinite ? Float(max(-1.0, min(1.0, mixR * limGain))) : 0.0
        }

        // Flush denormals once per packet
        for b in 0..<5 {
            if abs(z1[b][0]) < 1e-18 { z1[b][0] = 0.0 }
            if abs(z2[b][0]) < 1e-18 { z2[b][0] = 0.0 }
            if abs(z1[b][1]) < 1e-18 { z1[b][1] = 0.0 }
            if abs(z2[b][1]) < 1e-18 { z2[b][1] = 0.0 }
        }
    }

    public func processInt16Samples(_ samples: inout [Int16], channels: Int = 2) {
        let ch = channels == 1 ? 1 : 2
        let (isEn, preamp, sr, localCoeffs) = snapshotAndPrepareState(channels: ch)
        guard !samples.isEmpty, (isEn || eqMix > 0.0001) else { return }

        let numFrames = samples.count / ch
        let mixTarget: Double = isEn ? 1.0 : 0.0
        let mixStep: Double = 1.0 / (0.012 * sr)
        let attCoeff: Double = exp(-1.0 / (0.001 * sr))
        let relCoeff: Double = exp(-1.0 / (0.100 * sr))
        let limThresh: Double = 0.96

        for n in 0..<numFrames {
            if eqMix < mixTarget {
                eqMix = min(mixTarget, eqMix + mixStep)
            } else if eqMix > mixTarget {
                eqMix = max(mixTarget, eqMix - mixStep)
            }
            let wetMix = eqMix
            let dryMix = 1.0 - wetMix

            var proc0 = 0.0
            var proc1 = 0.0
            for c in 0..<ch {
                let dry = Double(samples[n * ch + c]) / 32768.0
                var mixed = dry
                if wetMix > 0.0 {
                    var x = dry * preamp
                    var stateOk = true
                    for b in 0..<5 {
                        let coeff = localCoeffs[b]
                        if !coeff.active { continue }
                        let y = coeff.b0 * x + z1[b][c]
                        let nz1 = coeff.b1 * x - coeff.a1 * y + z2[b][c]
                        let nz2 = coeff.b2 * x - coeff.a2 * y
                        if !y.isFinite || !nz1.isFinite || !nz2.isFinite {
                            z1[b][c] = 0.0
                            z2[b][c] = 0.0
                            stateOk = false
                            break
                        }
                        z1[b][c] = nz1
                        z2[b][c] = nz2
                        x = y
                    }
                    if !stateOk {
                        x = dry
                    }
                    mixed = dryMix * dry + wetMix * x
                }
                if c == 0 { proc0 = mixed } else { proc1 = mixed }
            }

            let peak = ch == 2 ? max(abs(proc0), abs(proc1)) : abs(proc0)
            if peak > limiterEnv {
                limiterEnv = attCoeff * limiterEnv + (1.0 - attCoeff) * peak
            } else {
                limiterEnv = relCoeff * limiterEnv + (1.0 - relCoeff) * peak
            }
            let limGain = limiterEnv > limThresh ? (limThresh / limiterEnv) : 1.0

            for c in 0..<ch {
                let raw = (c == 0 ? proc0 : proc1) * limGain
                let safeX = raw.isFinite ? max(-1.0, min(1.0, raw)) : 0.0
                let clamped = Int32(safeX * 32767.0)
                samples[n * ch + c] = Int16(max(-32768, min(32767, clamped)))
            }
        }

        for b in 0..<5 {
            for c in 0..<ch {
                if abs(z1[b][c]) < 1e-18 { z1[b][c] = 0.0 }
                if abs(z2[b][c]) < 1e-18 { z2[b][c] = 0.0 }
            }
        }
    }
}

// MARK: - Discovered Server Model
public struct DiscoveredServer: Identifiable, Equatable {
    public var id: String { ip }
    public let ip: String
    public let hostname: String
    public let port: Int
    public let serving: Bool
    public let platform: String
    public let lastSeen: Date
    public let allIps: [String]

    public init(ip: String, hostname: String, port: Int, serving: Bool, platform: String, lastSeen: Date, allIps: [String]? = nil) {
        self.ip = ip
        self.hostname = hostname
        self.port = port
        self.serving = serving
        self.platform = platform
        self.lastSeen = lastSeen
        self.allIps = allIps ?? [ip]
    }
}

// MARK: - AirSpeakerEngine
public final class AirSpeakerEngine: NSObject, ObservableObject {
    public static let shared = AirSpeakerEngine()

    private let rxEQDSP = Swift5BandBiquadDSP()
    private let txEQDSP = Swift5BandBiquadDSP()

    // MARK: - Equalizer States
    @Published public var playEQ = StudioEQConfig() { didSet { saveEQState(); updateEffectiveEQ() } }
    @Published public var serveEQ = StudioEQConfig() { didSet { saveEQState(); updateEffectiveEQ() } }
    @Published public var partyHostEQ = StudioEQConfig() { didSet { saveEQState(); updateEffectiveEQ() } }
    @Published public var partyJoinEQ = StudioEQConfig() { didSet { saveEQState(); updateEffectiveEQ() } }
    @Published public var universalEQ = StudioEQConfig() { didSet { saveEQState(); updateEffectiveEQ() } }
    @Published public var universalApplyTx: Bool = false {
        didSet {
            if universalApplyTx && !universalEQ.enabled { universalEQ.enabled = true }
            saveEQState(); updateEffectiveEQ()
        }
    }
    @Published public var universalApplyRx: Bool = false {
        didSet {
            if universalApplyRx && !universalEQ.enabled { universalEQ.enabled = true }
            saveEQState(); updateEffectiveEQ()
        }
    }
    @Published public var customEQPresets: [String: [Float]] = [:] { didSet { saveEQState() } }

    public static let builtinEQPresets: [String: [Float]] = [
        "Flat": [0.0, 0.0, 0.0, 0.0, 0.0],
        "Bass Boost": [6.5, 4.0, 0.0, 1.0, 1.5],
        "Vocal Crisp": [-2.0, -1.0, 3.5, 5.0, 2.0],
        "Gaming Footsteps": [-3.0, 1.5, 4.5, 6.0, 3.5],
        "Warm Studio": [3.5, 2.5, -0.5, 1.5, 2.5],
        "Treble Air": [0.0, 0.0, 1.0, 4.0, 7.0]
    ]

    // MARK: - Published UI States
    @Published public var currentLocalIp: String = "Detecting..."
    @Published public var localListenPort: UInt16 = 5004
    @Published public var targetServerPort: UInt16 = 5004
    @Published public var isAudioPlaying: Bool = false

    public func applyLocalListenPort(_ newPort: UInt16) {
        let validPort = (newPort >= 1024) ? newPort : 5004
        localListenPort = validPort
        UserDefaults.standard.set(Int(validPort), forKey: "AirSpeakerLocalListenPort")
        broadcastBeacon()
        if isAudioPlaying && !isPartyJoined {
            stopSpeakerPlayer()
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in
                guard let self = self else { return }
                self.startSpeakerPlayer(port: Int(validPort))
            }
        }
    }

    public func applyTargetServerPort(_ newPort: UInt16) {
        let validPort = (newPort >= 1024) ? newPort : 5004
        targetServerPort = validPort
        stateLock.lock()
        atomicTargetServerPort = validPort
        stateLock.unlock()
        UserDefaults.standard.set(Int(validPort), forKey: "AirSpeakerTargetServerPort")
    }
    @Published public var isInternalAudioServing: Bool = false
    @Published public var discoveredServers: [DiscoveredServer] = []
    @Published public var selectedServerIp: String? = nil

    private let allowedSenderLock = NSLock()
    private var _atomicAllowedSenderIp: String = ""
    private var _atomicAllowedSenderIps: Set<String> = []
    public var atomicAllowedSenderIp: String {
        get {
            allowedSenderLock.lock()
            defer { allowedSenderLock.unlock() }
            return _atomicAllowedSenderIp
        }
        set {
            allowedSenderLock.lock()
            _atomicAllowedSenderIp = newValue
            if newValue.isEmpty {
                _atomicAllowedSenderIps.removeAll()
            } else {
                _atomicAllowedSenderIps = [newValue]
            }
            allowedSenderLock.unlock()
        }
    }
    public var atomicAllowedSenderIps: Set<String> {
        get {
            allowedSenderLock.lock()
            defer { allowedSenderLock.unlock() }
            return _atomicAllowedSenderIps
        }
        set {
            allowedSenderLock.lock()
            _atomicAllowedSenderIps = newValue
            allowedSenderLock.unlock()
        }
    }

    public func selectServer(ip: String?, manual: Bool = true) {
        let clean = ip?.trimmingCharacters(in: .whitespacesAndNewlines)
        let valid = (clean != nil && !clean!.isEmpty && !AirSpeakerEngine.getLocalIpv4Addresses().contains(clean!)) ? clean : nil
        selectedServerIp = valid
        atomicAllowedSenderIp = valid ?? ""
        if let v = valid {
            if let found = discoveredServers.first(where: { $0.ip == v }) {
                connectedServerName = found.hostname
                atomicAllowedSenderIps = Set(found.allIps + [v])
            } else {
                connectedServerName = v
                atomicAllowedSenderIps = [v]
            }
            connectedServerIp = v
            broadcastBeacon()
            sendConfigSync(forcePcm: true, targetIp: v)
            sendConfigRequest(targetIp: v)
        } else {
            atomicAllowedSenderIps = []
        }
        reconcileServerSelection()
    }

    public func clearSelectedServer() {
        let prevIp = selectedServerIp
        selectedServerIp = nil
        connectedServerIp = ""
        connectedServerName = "PC"
        atomicAllowedSenderIp = ""
        atomicAllowedSenderIps = []
        stateLock.lock()
        atomicConnectedServerIp = ""
        stateLock.unlock()
        if isAudioPlaying && !isPartyJoined && !(isPartyHost && isPartyHostBroadcasting) {
            stopSpeakerPlayer()
        }
        if let prev = prevIp, !prev.isEmpty {
            let discBeacon: [String: Any] = [
                "type": "BEACON",
                "app": "AirSpeaker",
                "version": 1,
                "ips": AirSpeakerEngine.getLocalIpv4Addresses(),
                "audio_port": Int(self.localListenPort),
                "device": self.deviceName,
                "party_join": false,
                "is_party_host": false,
                "is_extended_host": false,
                "serving": self.isInternalAudioServing,
                "playing": false,
                "platform": "ios",
                "disconnected_server_ip": prev
            ]
            sendControlMessage(discBeacon, toIp: prev)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) { [weak self] in
                self?.sendControlMessage(discBeacon, toIp: prev)
            }
        }
        broadcastBeacon()
        reconcileServerSelection()
    }

    private func updateDiscoveredServer(ip: String, hostname: String, port: Int, serving: Bool, platform: String, extraIps: [String] = []) {
        let clean = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        let myIps = AirSpeakerEngine.getLocalIpv4Addresses()
        if clean.isEmpty || myIps.contains(clean) || clean == "127.0.0.1" { return }
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            let existingIdx = self.discoveredServers.firstIndex { $0.ip == clean }
            let sName = !hostname.isEmpty ? hostname : (existingIdx != nil ? self.discoveredServers[existingIdx!].hostname : "AirSpeaker Server")
            let sPort = (port > 0) ? port : 5004
            var merged = Set<String>([clean])
            for e in extraIps {
                let t = e.trimmingCharacters(in: .whitespacesAndNewlines)
                if !t.isEmpty && t != "127.0.0.1" && !myIps.contains(t) {
                    merged.insert(t)
                }
            }
            if let idx = existingIdx {
                for old in self.discoveredServers[idx].allIps {
                    merged.insert(old)
                }
            }
            let s = DiscoveredServer(ip: clean, hostname: sName, port: sPort, serving: serving, platform: platform, lastSeen: Date(), allIps: Array(merged))
            if let idx = existingIdx {
                self.discoveredServers[idx] = s
            } else {
                self.discoveredServers.append(s)
            }
            if self.selectedServerIp == clean {
                self.atomicAllowedSenderIps = merged
            }
            self.reconcileServerSelection()
        }
    }

    public func reconcileServerSelection() {
        let now = Date()
        discoveredServers.removeAll { now.timeIntervalSince($0.lastSeen) > 12.0 }
        // NO automatic connection — even when only 1 server is found on Wi-Fi.
    }

    @Published public var connectedServerIp: String = "" {
        didSet {
            stateLock.lock()
            atomicConnectedServerIp = connectedServerIp
            stateLock.unlock()
        }
    }
    @Published public var connectedServerName: String = "PC"
    @Published public var latencyMs: Double = 0.0
    @Published public var packetLossPercent: Double = 0.0
    @Published public var packetsLostCount: UInt64 = 0
    @Published public var rxPps: Int = 0
    @Published public var serveTxPps: Int = 0
    @Published public var servePeakLevel: Float = 0.0
    @Published public var underrunCount: Int = 0
    @Published public var syncFeedbackText: String = ""

    @Published public var volume: Float = 1.0 {
        didSet {
            let clamped = volume.isFinite ? min(2.0, max(0.0, volume)) : 1.0
            stateLock.lock()
            atomicVolume = clamped
            stateLock.unlock()
        }
    }
    @Published public var isMuted: Bool = false {
        didSet {
            let mutedSnapshot = isMuted
            stateLock.lock()
            atomicMuted = mutedSnapshot
            stateLock.unlock()
            audioControlQueue.async { [weak self] in
                guard let self = self else { return }
                self.playerNode.volume = mutedSnapshot ? 0.0 : 1.0
            }
        }
    }
    @Published public var bufferTargetMs: Int = (UserDefaults.standard.object(forKey: "AirSpeakerBufferTargetMs") as? Int).map { min(200, max(10, $0)) } ?? 30 {
        didSet {
            let clamped = min(200, max(10, bufferTargetMs))
            if bufferTargetMs != clamped { bufferTargetMs = clamped; return }
            stateLock.lock()
            atomicBufferTargetMs = clamped
            stateLock.unlock()
            UserDefaults.standard.set(clamped, forKey: "AirSpeakerBufferTargetMs")
        }
    }
    @Published public var bufferMode: String = UserDefaults.standard.string(forKey: "AirSpeakerBufferMode") ?? "AUTO" { // AUTO, LOW, MEDIUM, HIGH, or CUSTOM
        didSet {
            stateLock.lock()
            atomicBufferMode = bufferMode
            stateLock.unlock()
            UserDefaults.standard.set(bufferMode, forKey: "AirSpeakerBufferMode")
        }
    }
    @Published public var soundMode: String = "BALANCED" // BALANCED, GAMING, QUALITY, CUSTOM

    // Studio Telemetry & PC Synced State
    @Published public var delayHistory: [Double] = Array(repeating: 0.0, count: 60)
    @Published public var activeCodecName: String = "PCM16"
    @Published public var opusBitrateKbps: String = "192"
    @Published public var outputEngineMode: String = UserDefaults.standard.string(forKey: "AirSpeakerOutputEngineMode") ?? "AUDIOTRACK_STANDARD" {
        didSet { UserDefaults.standard.set(outputEngineMode, forKey: "AirSpeakerOutputEngineMode") }
    }
    @Published public var activeAudioRouteName: String = "System Output"
    @Published public var keepScreenAwake: Bool = (UserDefaults.standard.object(forKey: "keep_screen_awake") as? Bool) ?? true {
        didSet {
            UserDefaults.standard.set(keepScreenAwake, forKey: "keep_screen_awake")
            DispatchQueue.main.async {
                UIApplication.shared.isIdleTimerDisabled = self.keepScreenAwake
            }
        }
    }
    @Published public var enableAudioEffects: Bool = false
    @Published public var exclusiveAudioMode: String = UserDefaults.standard.string(forKey: "AirSpeakerExclusiveAudioMode") ?? "MIX_WITH_OTHERS" {
        didSet { UserDefaults.standard.set(exclusiveAudioMode, forKey: "AirSpeakerExclusiveAudioMode") }
    }
    @Published public var stopOnHeadsetDisconnect: Bool = UserDefaults.standard.bool(forKey: "AirSpeakerStopOnHeadsetDisconnect") {
        didSet { UserDefaults.standard.set(stopOnHeadsetDisconnect, forKey: "AirSpeakerStopOnHeadsetDisconnect") }
    }
    @Published public var availableIpListText: String = ""
    @Published public var localSyncRev: Int = 1

    // Party Mode States
    @Published public var partyScreen: String = "CHOOSER" // CHOOSER, HOST, JOIN
    @Published public var isPartyHost: Bool = false {
        didSet { syncRelayFlags(); updateEffectiveEQ() }
    }
    @Published public var isPartyHostBroadcasting: Bool = false {
        didSet { syncRelayFlags(); updateEffectiveEQ() }
    }
    @Published public var isPartyJoined: Bool = false {
        didSet { updateEffectiveEQ() }
    }
    @Published public var isPartyExtending: Bool = false {
        didSet { syncRelayFlags() }
    }
    @Published public var isPartyJoinScreenActive: Bool = false

    public func setPartyJoinScreenActive(_ active: Bool) {
        isPartyJoinScreenActive = active
        if active {
            sendPartyDiscoverProbe()
        } else if !isPartyJoined {
            discoveredPartyHosts.removeAll()
        }
    }

    public func sendPartyDiscoverProbe() {
        let probe: [String: Any] = [
            "type": "BEACON",
            "app": "AirSpeaker",
            "version": 1,
            "ips": AirSpeakerEngine.getLocalIpv4Addresses(),
            "audio_port": Int(self.localListenPort),
            "device": self.deviceName,
            "party_discover": true,
            "party_join": false,
            "is_party_host": false,
            "is_extended_host": false,
            "serving": false,
            "playing": false,
            "platform": "ios"
        ]
        broadcastControlMessage(probe)
    }
    @Published public var partyMembers: [PartyMember] = []
    @Published public var partyPeerIps: Set<String> = []
    @Published public var discoveredPartyHosts: [DiscoveredHost] = []
    @Published public var currentPartyHostIp: String = ""
    @Published public var statusMessage: String = "Ready"
    @Published public var partyBroadcastInternal: Bool = false

    @Published public var updateAssetName: String = "AirSpeaker-iOS.ipa"
    @Published public var isDownloadingUpdate: Bool = false
    @Published public var updateDownloadProgress: Double = 0.0
    @Published public var updateDownloadDetailText: String = ""
    @Published public var downloadedUpdateFileUrl: URL? = nil

    private var updateDownloadSession: URLSession?
    private var updateDownloadTask: URLSessionDownloadTask?
    private var updateDownloadLastTime: TimeInterval = 0
    private var updateDownloadLastBytes: Int64 = 0
    private var updateDownloadEmaSpeed: Double = 0

    // Slider debouncing and dragging state
    public var isUserDraggingSlider: Bool = false
    private var configSyncDebounceWorkItem: DispatchWorkItem?
    private var syncFeedbackWorkItem: DispatchWorkItem?
    private var eqSaveWorkItem: DispatchWorkItem?
    private let eqSaveQueue = DispatchQueue(label: "com.hasan.airspeaker.eqSaveQueue", qos: .utility)
    private var atomicFrameDurationMs: Double = 5.0
    private var atomicServeTargetIp: String = ""
    private var atomicTargetServerPort: UInt16 = 5004
    private var atomicServePeakLevel: Float = 0.0
    private var lastServePeakDispatchUptime: TimeInterval = 0

    // MARK: - Update Notification States
    @Published public var updateAvailableVersion: String = ""
    @Published public var updateDownloadUrl: String = ""
    @Published public var showUpdateBanner: Bool = false
    @Published public var updateStatusMessage: String = ""
    @Published public var updateId: String = ""

    // MARK: - Synchronization & Locks
    private let peersLock = NSLock()
    private let stateLock = NSLock()
    private let socketLock = NSLock()        // Guards serveTxSocket and relayTxSocket FD lifecycle & sendto()
    private let controlSocketLock = NSLock() // Guards controlSocket FD lifecycle & sendto()
    private let atomicUnderruns = AtomicInt()
    private var cachedSubnetBroadcastIp: String = ""
    private var lastSubnetBroadcastRefresh: TimeInterval = 0
    private var seenSyncIds: [Int] = []
    private var suppressSync: Bool = false
    private let localSessionId: Int = Int.random(in: 1...0x7FFFFFFE)
    private var lastAppliedRevBySession: [Int: Int] = [:]
    private var lastLocalSliderReleaseTime: TimeInterval = 0

    public func markSliderEditingChanged(_ isEditing: Bool) {
        isUserDraggingSlider = isEditing
        if !isEditing {
            lastLocalSliderReleaseTime = ProcessInfo.processInfo.systemUptime
            configSyncDebounceWorkItem?.cancel()
            sendConfigSync()
        }
    }

    // Thread-safe snapshots read by background audio/network threads
    private var atomicVolume: Float = 1.0
    private var atomicMuted: Bool = false
    private var atomicBufferTargetMs: Int = 30
    private var atomicBufferMode: String = "AUTO"
    private var atomicBluetoothRoute: Bool = false
    private var atomicRouteGeneration: UInt64 = 0
    private var atomicLastScheduleUptime: TimeInterval = 0
    private var playbackSessionId: Int = 0
    private var atomicRelayActive: Bool = false
    private var atomicConnectedServerIp: String = ""
    private var isPrebufferingAudio: Bool = true
    private var hasPlayedAudioInSession: Bool = false

    // MARK: - Audio Engine Components
    private let audioEngine = AVAudioEngine()
    private let playerNode = AVAudioPlayerNode()
    private let audioFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 48000, channels: 2, interleaved: false)!
    private let audioBufferQueueCount = AtomicInt()
    private let audioControlQueue = DispatchQueue(label: "com.hasan.airspeaker.audioControlQueue")
    private var receivedOpusPacket: Bool = false
    private var lastStatsCalcTime: Date = Date()

    // BSD POSIX UDP Sockets
    private var audioRxSocket: Int32 = -1
    private var controlSocket: Int32 = -1
    private var serveTxSocket: Int32 = -1
    private var relayTxSocket: Int32 = -1

    private func getCachedSubnetBroadcastIp(forceRefresh: Bool = false) -> String? {
        let now = ProcessInfo.processInfo.systemUptime
        stateLock.lock()
        let shouldRefresh = forceRefresh || cachedSubnetBroadcastIp.isEmpty || (now - lastSubnetBroadcastRefresh > 2.0)
        let existing = cachedSubnetBroadcastIp
        stateLock.unlock()

        if !shouldRefresh {
            return existing.isEmpty ? nil : existing
        }

        let parts = AirSpeakerEngine.getPreferredHostIp().split(separator: ".")
        let bcast = (parts.count == 4 && parts[0] != "127") ? "\(parts[0]).\(parts[1]).\(parts[2]).255" : ""
        stateLock.lock()
        cachedSubnetBroadcastIp = bcast
        lastSubnetBroadcastRefresh = now
        stateLock.unlock()
        return bcast.isEmpty ? nil : bcast
    }

    // Rx Session State & Socket Safety
    private let rxStateLock = NSLock()
    private var rxSessionId: UInt64 = 0
    private var activeAudioRxFd: Int32 = -1

    private func isRxSessionActive(_ sessionId: UInt64) -> Bool {
        rxStateLock.lock()
        defer { rxStateLock.unlock() }
        return isRunningAudio && rxSessionId == sessionId
    }

    // Background Threads
    private var rxThread: Thread?
    private var controlThread: Thread?
    private var isRunningAudio: Bool = false
    private var isRunningControl: Bool = false

    // Stats & Pacing (guarded by stateLock)
    private var packetsReceived: UInt64 = 0
    private var packetsLost: UInt64 = 0
    private var lastRxPpsCount: UInt64 = 0
    private var servePacketsSent: UInt64 = 0
    private var lastServePacketsCount: UInt64 = 0

    // Timers
    private var beaconTimer: Timer?
    private var statsTimer: Timer?
    private var partyKeepAliveTimer: Timer?

    // Protocol sync
    private var localRev: Int = 1

    // Device Identification
    public var deviceName: String {
        return UIDevice.current.name
    }

    public var localIpAddress: String {
        return AirSpeakerEngine.getPreferredHostIp()
    }

    override private init() {
        super.init()
        stateLock.lock()
        atomicBufferTargetMs = bufferTargetMs
        atomicBufferMode = bufferMode
        stateLock.unlock()
        if let savedPort = UserDefaults.standard.value(forKey: "AirSpeakerLocalListenPort") as? Int, savedPort >= 1024 {
            localListenPort = UInt16(savedPort)
        }
        if let savedTargetPort = UserDefaults.standard.value(forKey: "AirSpeakerTargetServerPort") as? Int, savedTargetPort >= 1024 {
            targetServerPort = UInt16(savedTargetPort)
            stateLock.lock()
            atomicTargetServerPort = UInt16(savedTargetPort)
            stateLock.unlock()
        }
        self.currentLocalIp = AirSpeakerEngine.getPreferredHostIp()
        setupAudioSession()
        setupAudioEngine()
        refreshAdapterIps()

        // Start Control Channel (Port 5005) & 1-second Beacon Discovery IMMEDIATELY on init
        startControlSocket()
        startBeaconTimer()
        loadEQState()
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
        stopAll()
    }

    // MARK: - Equalizer Manager Logic
    public func updateEffectiveEQ() {
        let isParty = isPartyJoined
        let modeRX = isParty ? partyJoinEQ : playEQ
        let rxEnabled = modeRX.enabled || (universalEQ.enabled && universalApplyRx)
        var rxBands: [Float] = [0, 0, 0, 0, 0]
        for i in 0..<5 {
            var sum: Float = 0
            if modeRX.enabled && i < modeRX.bands.count && modeRX.bands[i].isFinite { sum += modeRX.bands[i] }
            if universalEQ.enabled && universalApplyRx && i < universalEQ.bands.count && universalEQ.bands[i].isFinite { sum += universalEQ.bands[i] }
            rxBands[i] = sum.isFinite ? max(-12.0, min(12.0, sum)) : 0.0
        }
        rxEQDSP.setGains(enabled: rxEnabled, gains: rxBands)

        let isHost = isPartyHost
        let modeTX = isHost ? partyHostEQ : serveEQ
        let txEnabled = modeTX.enabled || (universalEQ.enabled && universalApplyTx)
        var txBands: [Float] = [0, 0, 0, 0, 0]
        for i in 0..<5 {
            var sum: Float = 0
            if modeTX.enabled && i < modeTX.bands.count && modeTX.bands[i].isFinite { sum += modeTX.bands[i] }
            if universalEQ.enabled && universalApplyTx && i < universalEQ.bands.count && universalEQ.bands[i].isFinite { sum += universalEQ.bands[i] }
            txBands[i] = sum.isFinite ? max(-12.0, min(12.0, sum)) : 0.0
        }
        txEQDSP.setGains(enabled: txEnabled, gains: txBands)
    }

    public func saveCustomEQPreset(name: String, bands: [Float]) {
        let clean = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        customEQPresets[clean] = Array((bands + [0, 0, 0, 0, 0]).prefix(5))
    }

    public func deleteCustomEQPreset(name: String) {
        customEQPresets.removeValue(forKey: name)
    }

    private func saveEQState() {
        eqSaveWorkItem?.cancel()
        let play = self.playEQ
        let serve = self.serveEQ
        let ph = self.partyHostEQ
        let pj = self.partyJoinEQ
        let univ = self.universalEQ
        let tx = self.universalApplyTx
        let rx = self.universalApplyRx
        let presets = self.customEQPresets

        let workItem = DispatchWorkItem {
            let defaults = UserDefaults.standard
            if let playData = try? JSONEncoder().encode(play) { defaults.set(playData, forKey: "ps_playEQ") }
            if let serveData = try? JSONEncoder().encode(serve) { defaults.set(serveData, forKey: "ps_serveEQ") }
            if let phData = try? JSONEncoder().encode(ph) { defaults.set(phData, forKey: "ps_partyHostEQ") }
            if let pjData = try? JSONEncoder().encode(pj) { defaults.set(pjData, forKey: "ps_partyJoinEQ") }
            if let univData = try? JSONEncoder().encode(univ) { defaults.set(univData, forKey: "ps_universalEQ") }
            defaults.set(tx, forKey: "ps_universalApplyTx")
            defaults.set(rx, forKey: "ps_universalApplyRx")
            if let customData = try? JSONEncoder().encode(presets) { defaults.set(customData, forKey: "ps_customEQPresets") }
        }
        eqSaveWorkItem = workItem
        eqSaveQueue.asyncAfter(deadline: .now() + 0.25, execute: workItem)
    }

    private func loadEQState() {
        let defaults = UserDefaults.standard
        if let d = defaults.data(forKey: "ps_playEQ"), let c = try? JSONDecoder().decode(StudioEQConfig.self, from: d) { playEQ = c }
        if let d = defaults.data(forKey: "ps_serveEQ"), let c = try? JSONDecoder().decode(StudioEQConfig.self, from: d) { serveEQ = c }
        if let d = defaults.data(forKey: "ps_partyHostEQ"), let c = try? JSONDecoder().decode(StudioEQConfig.self, from: d) { partyHostEQ = c }
        if let d = defaults.data(forKey: "ps_partyJoinEQ"), let c = try? JSONDecoder().decode(StudioEQConfig.self, from: d) { partyJoinEQ = c }
        if let d = defaults.data(forKey: "ps_universalEQ"), let c = try? JSONDecoder().decode(StudioEQConfig.self, from: d) { universalEQ = c }
        universalApplyTx = defaults.bool(forKey: "ps_universalApplyTx")
        universalApplyRx = defaults.bool(forKey: "ps_universalApplyRx")
        if let d = defaults.data(forKey: "ps_customEQPresets"), let c = try? JSONDecoder().decode([String: [Float]].self, from: d) { customEQPresets = c }
        updateEffectiveEQ()
    }

    private func syncRelayFlags() {
        let active = (isPartyHost && isPartyHostBroadcasting) || isPartyExtending
        stateLock.lock()
        atomicRelayActive = active
        stateLock.unlock()
    }

    public func scheduleConfigSync(delaySeconds: Double = 0.05) {
        configSyncDebounceWorkItem?.cancel()
        let workItem = DispatchWorkItem { [weak self] in
            self?.sendConfigSync()
        }
        configSyncDebounceWorkItem = workItem
        DispatchQueue.main.asyncAfter(deadline: .now() + delaySeconds, execute: workItem)
    }

    private func flashSyncFeedback(_ source: String) {
        let trimmed = source.trimmingCharacters(in: .whitespacesAndNewlines)
        let text = trimmed.isEmpty ? "✓ Synced" : "✓ Synced from \(trimmed)"
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.syncFeedbackWorkItem?.cancel()
            self.syncFeedbackText = text
            let item = DispatchWorkItem { [weak self] in
                self?.syncFeedbackText = ""
            }
            self.syncFeedbackWorkItem = item
            DispatchQueue.main.asyncAfter(deadline: .now() + 2.2, execute: item)
        }
    }

    public func updateServeTargetIp(_ ip: String) {
        stateLock.lock()
        atomicServeTargetIp = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        atomicConnectedServerIp = atomicServeTargetIp
        stateLock.unlock()
        DispatchQueue.main.async {
            self.connectedServerIp = self.atomicServeTargetIp
        }
    }

    public func clearPartyPeers() {
        peersLock.lock()
        let peersToKick = Array(partyPeerIps)
        partyPeerIps.removeAll()
        peersLock.unlock()
        for p in peersToKick {
            sendControlMessage(["type": "PARTY_KICK", "target_ip": p, "reason": "Host stopped party mode"], toIp: p)
        }
        DispatchQueue.main.async {
            self.partyMembers.removeAll()
        }
    }

    public func applyAudioSessionMode() {
        setupAudioSession()
    }

    private func updateServerIp(_ ip: String) {
        connectedServerIp = ip
        stateLock.lock()
        atomicConnectedServerIp = ip
        stateLock.unlock()
    }

    // MARK: - Audio Session & Engine Setup
    private func isCurrentRouteBluetooth() -> Bool {
        let outputs = AVAudioSession.sharedInstance().currentRoute.outputs
        return outputs.contains { out in
            out.portType == .bluetoothA2DP ||
            out.portType == .bluetoothLE ||
            out.portType == .bluetoothHFP
        }
    }

    private func preferredIOBufferDuration(btActive: Bool) -> TimeInterval {
        if outputEngineMode == "AUDIOTRACK_STANDARD" {
            return btActive ? 0.040 : 0.020
        }
        return btActive ? 0.020 : 0.005
    }

    private func updateActiveRouteName() {
        let portName = AVAudioSession.sharedInstance().currentRoute.outputs.first?.portName ?? "System Output"
        DispatchQueue.main.async {
            self.activeAudioRouteName = portName
        }
    }

    private func setupAudioSession() {
        let session = AVAudioSession.sharedInstance()
        do {
            let btActive = isCurrentRouteBluetooth()
            stateLock.lock()
            atomicBluetoothRoute = btActive
            stateLock.unlock()

            if isInternalAudioServing {
                var options: AVAudioSession.CategoryOptions = [.defaultToSpeaker, .allowBluetoothA2DP]
                if exclusiveAudioMode == "MIX_WITH_OTHERS" {
                    options.insert(.mixWithOthers)
                }
                try session.setCategory(.playAndRecord, mode: .default, options: options)
            } else {
                var options: AVAudioSession.CategoryOptions = []
                if exclusiveAudioMode == "MIX_WITH_OTHERS" {
                    options.insert(.mixWithOthers)
                }
                try session.setCategory(.playback, mode: .default, options: options)
            }
            try session.setPreferredSampleRate(48000)
            try session.setPreferredIOBufferDuration(preferredIOBufferDuration(btActive: btActive))
            try session.setActive(true)
            updateActiveRouteName()
        } catch {
            print("AudioSession setup error: \(error)")
        }
        NotificationCenter.default.removeObserver(self, name: AVAudioSession.routeChangeNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(handleRouteChange), name: AVAudioSession.routeChangeNotification, object: nil)
        NotificationCenter.default.removeObserver(self, name: AVAudioSession.interruptionNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(handleAudioInterruption), name: AVAudioSession.interruptionNotification, object: nil)
        NotificationCenter.default.removeObserver(self, name: NSNotification.Name.AVAudioEngineConfigurationChange, object: audioEngine)
        NotificationCenter.default.addObserver(self, selector: #selector(handleEngineConfigChange), name: NSNotification.Name.AVAudioEngineConfigurationChange, object: audioEngine)
    }

    @objc private func handleEngineConfigChange(notification: Notification) {
        updateActiveRouteName()
        stateLock.lock()
        atomicRouteGeneration &+= 1
        stateLock.unlock()
        DispatchQueue.main.async { [weak self] in
            guard let self = self, self.isAudioPlaying else { return }
            self.audioControlQueue.async { [weak self] in
                guard let self = self else { return }
                self.playbackSessionId &+= 1
                self.playerNode.stop()
                self.playerNode.volume = self.atomicMuted ? 0.0 : 1.0
                self.audioBufferQueueCount.reset()
                self.atomicLastScheduleUptime = 0
                self.isPrebufferingAudio = true
                if !self.audioEngine.isRunning {
                    self.audioEngine.prepare()
                    try? self.audioEngine.start()
                }
            }
        }
    }

    @objc private func handleAudioInterruption(notification: Notification) {
        guard let userInfo = notification.userInfo,
              let typeVal = userInfo[AVAudioSessionInterruptionTypeKey] as? UInt,
              let type = AVAudioSession.InterruptionType(rawValue: typeVal) else { return }

        if type == .began {
            rxEQDSP.reset()
            audioControlQueue.async { [weak self] in
                guard let self = self else { return }
                self.playbackSessionId &+= 1
                self.playerNode.stop()
                self.playerNode.volume = self.atomicMuted ? 0.0 : 1.0
                self.audioBufferQueueCount.reset()
                self.isPrebufferingAudio = true
                self.hasPlayedAudioInSession = false
            }
        } else if type == .ended {
            guard isAudioPlaying else { return }
            do {
                try AVAudioSession.sharedInstance().setActive(true)
            } catch {
                print("AudioSession reactivation error: \(error)")
            }
            rxEQDSP.reset()
            audioControlQueue.async { [weak self] in
                guard let self = self else { return }
                self.playbackSessionId &+= 1
                self.playerNode.stop()
                self.playerNode.volume = self.atomicMuted ? 0.0 : 1.0
                self.audioBufferQueueCount.reset()
                self.isPrebufferingAudio = true
                self.hasPlayedAudioInSession = false
                if !self.audioEngine.isRunning {
                    try? self.audioEngine.start()
                }
            }
        }
    }

    @objc private func handleRouteChange(notification: Notification) {
        guard let userInfo = notification.userInfo,
              let reasonValue = userInfo[AVAudioSessionRouteChangeReasonKey] as? UInt,
              let reason = AVAudioSession.RouteChangeReason(rawValue: reasonValue) else { return }

        let btActive = isCurrentRouteBluetooth()
        stateLock.lock()
        let prevBt = atomicBluetoothRoute
        atomicBluetoothRoute = btActive
        stateLock.unlock()

        if reason == .oldDeviceUnavailable && stopOnHeadsetDisconnect && isAudioPlaying {
            DispatchQueue.main.async {
                self.isMuted = true
                self.statusMessage = "Headset disconnected — Paused"
            }
        }

        updateActiveRouteName()
        if isAudioPlaying && (reason == .newDeviceAvailable || reason == .oldDeviceUnavailable || prevBt != btActive) {
            try? AVAudioSession.sharedInstance().setPreferredIOBufferDuration(preferredIOBufferDuration(btActive: btActive))
            rxEQDSP.reset()
            stateLock.lock()
            atomicRouteGeneration &+= 1
            stateLock.unlock()
            audioControlQueue.async { [weak self] in
                guard let self = self else { return }
                self.playbackSessionId &+= 1
                self.playerNode.stop()
                self.playerNode.volume = self.atomicMuted ? 0.0 : 1.0
                self.audioBufferQueueCount.reset()
                self.atomicLastScheduleUptime = 0
                self.isPrebufferingAudio = true
                if !self.audioEngine.isRunning {
                    try? self.audioEngine.start()
                }
            }
        }
    }

    private func setupAudioEngine() {
        audioControlQueue.sync {
            audioEngine.attach(playerNode)
            audioEngine.connect(playerNode, to: audioEngine.mainMixerNode, format: audioFormat)
            playerNode.volume = isMuted ? 0.0 : 1.0
            do {
                try audioEngine.start()
            } catch {
                print("AVAudioEngine start error: \(error)")
            }
        }
    }

    // MARK: - Start / Stop Speaker Player (UDP Listen Port)
    public func startSpeakerPlayer(port: Int? = nil, manualHost: String = "") {
        guard !isAudioPlaying else { return }
        let actualPort = (port != nil && port! >= 1024 && port! <= 65535) ? port! : Int(localListenPort)
        setupAudioSession()
        if !isPartyJoined && !manualHost.isEmpty {
            selectServer(ip: manualHost, manual: true)
        }
        if !isPartyJoined && !(isPartyHost && isPartyHostBroadcasting) && (selectedServerIp == nil || selectedServerIp!.isEmpty) {
            DispatchQueue.main.async {
                self.statusMessage = "Select a server from Available Servers first"
            }
            return
        }

        stateLock.lock()
        packetsReceived = 0
        packetsLost = 0
        lastRxPpsCount = 0
        receivedOpusPacket = false
        atomicFrameDurationMs = 5.0
        stateLock.unlock()

        atomicUnderruns.reset()

        DispatchQueue.main.async {
            self.delayHistory = Array(repeating: 0.0, count: 60)
            self.packetLossPercent = 0.0
            self.packetsLostCount = 0
            self.rxPps = 0
            self.underrunCount = 0
        }

        rxEQDSP.reset()
        audioControlQueue.sync {
            self.playbackSessionId &+= 1
            self.audioBufferQueueCount.reset()
            self.isPrebufferingAudio = true
            self.hasPlayedAudioInSession = false
            self.playerNode.stop()
            self.playerNode.volume = self.atomicMuted ? 0.0 : 1.0
            if !self.audioEngine.isRunning {
                try? self.audioEngine.start()
            }
        }

        rxStateLock.lock()
        isRunningAudio = true
        rxStateLock.unlock()

        guard startAudioRxSocket(port: actualPort) else {
            rxStateLock.lock()
            isRunningAudio = false
            rxStateLock.unlock()
            audioControlQueue.sync {
                self.playerNode.stop()
            }
            DispatchQueue.main.async {
                self.isAudioPlaying = false
                self.statusMessage = "Failed to bind UDP port \(actualPort)"
            }
            return
        }

        startStatsTimer()
        DispatchQueue.main.async {
            self.isAudioPlaying = true
            self.statusMessage = "Speaker active (UDP \(actualPort))"
        }
    }

    public func stopSpeakerPlayer() {
        guard isAudioPlaying else { return }
        rxEQDSP.reset()
        rxStateLock.lock()
        rxSessionId &+= 1
        isRunningAudio = false
        let fdToUnblock = activeAudioRxFd
        activeAudioRxFd = -1
        rxStateLock.unlock()

        if fdToUnblock >= 0 {
            Darwin.shutdown(fdToUnblock, SHUT_RDWR)
        }

        stateLock.lock()
        receivedOpusPacket = false
        audioRxSocket = -1
        stateLock.unlock()

        audioControlQueue.sync {
            self.playbackSessionId &+= 1
            self.playerNode.stop()
            if self.audioEngine.isRunning {
                self.audioEngine.pause()
            }
            self.audioBufferQueueCount.reset()
        }

        if !isInternalAudioServing {
            stopStatsTimer()
        }

        DispatchQueue.main.async {
            self.isAudioPlaying = false
            self.statusMessage = "Speaker stopped"
        }
    }

    // MARK: - Exact 12-Byte Little-Endian Audio Receiver (UDP 5004)
    @discardableResult
    private func startAudioRxSocket(port: Int = 5004) -> Bool {
        audioRxSocket = socket(AF_INET, SOCK_DGRAM, 0)
        guard audioRxSocket >= 0 else { return false }

        var opt: Int32 = 1
        setsockopt(audioRxSocket, SOL_SOCKET, SO_REUSEADDR, &opt, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(audioRxSocket, SOL_SOCKET, SO_REUSEPORT, &opt, socklen_t(MemoryLayout<Int32>.size))

        var rcvBuf: Int32 = 1048576 // 1MB buffer
        setsockopt(audioRxSocket, SOL_SOCKET, SO_RCVBUF, &rcvBuf, socklen_t(MemoryLayout<Int32>.size))

        var tv = timeval(tv_sec: 0, tv_usec: 500_000)
        setsockopt(audioRxSocket, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))

        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(port).bigEndian
        addr.sin_addr.s_addr = in_addr_t(0) // INADDR_ANY

        let bindResult = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                bind(audioRxSocket, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }

        if bindResult < 0 {
            print("Failed to bind UDP port \(port)")
            closeSocket(&audioRxSocket)
            return false
        }

        rxStateLock.lock()
        rxSessionId &+= 1
        let sessionId = rxSessionId
        activeAudioRxFd = audioRxSocket
        isRunningAudio = true
        rxStateLock.unlock()

        let sock = audioRxSocket
        rxThread = Thread { [weak self] in
            self?.runAudioRxLoop(fd: sock, sessionId: sessionId)
        }
        rxThread?.qualityOfService = .userInteractive
        rxThread?.start()
        return true
    }

    private func runAudioRxLoop(fd: Int32, sessionId: UInt64) {
        defer {
            Darwin.close(fd)
        }
        var buffer = [UInt8](repeating: 0, count: 4096)
        var senderAddr = sockaddr_in()
        var senderLen = socklen_t(MemoryLayout<sockaddr_in>.size)
        var hasSeqInitialized = false
        var expectedSeq64: UInt64 = 0
        var highestSeq64: UInt64 = 0
        var lastPacketArrivalUptime: TimeInterval = 0
        var reorderMap: [UInt64: (channels: Int, payload: [UInt8])] = [:]
        reorderMap.reserveCapacity(32)
        var localLastSyncReq: TimeInterval = -10.0
        var cachedMyIps: [String] = AirSpeakerEngine.getLocalIpv4Addresses()
        var lastIpRefresh: TimeInterval = ProcessInfo.processInfo.systemUptime
        var btCoalesceL: [Float] = []
        var btCoalesceR: [Float] = []
        btCoalesceL.reserveCapacity(960)
        btCoalesceR.reserveCapacity(960)
        var scratchL: [Float] = [Float](repeating: 0, count: 960)
        var scratchR: [Float] = [Float](repeating: 0, count: 960)
        var lastSeenRouteGen: UInt64 = 0

        while isRxSessionActive(sessionId) {
            let bytesRead = withUnsafeMutablePointer(to: &senderAddr) { addrPtr in
                addrPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                    recvfrom(fd, &buffer, buffer.count, 0, sa, &senderLen)
                }
            }

            if bytesRead <= 0 {
                if !isRxSessionActive(sessionId) { break }
                continue
            }

            // Exact 12-byte header requirement
            guard bytesRead > 12 else { continue }

            var senderIpStr = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
            inet_ntop(AF_INET, &senderAddr.sin_addr, &senderIpStr, socklen_t(INET_ADDRSTRLEN))
            let senderIp = String(cString: senderIpStr)

            let nowIpTs = ProcessInfo.processInfo.systemUptime
            if nowIpTs - lastIpRefresh > 2.0 {
                cachedMyIps = AirSpeakerEngine.getLocalIpv4Addresses()
                lastIpRefresh = nowIpTs
            }
            if senderIp == "127.0.0.1" || cachedMyIps.contains(senderIp) {
                continue
            }

            let allowedIps = atomicAllowedSenderIps
            stateLock.lock()
            let isParty = atomicRelayActive
            if !allowedIps.isEmpty {
                if !allowedIps.contains(senderIp) {
                    stateLock.unlock()
                    continue
                }
            } else if !isParty {
                stateLock.unlock()
                continue
            }

            let ipChanged = (!senderIp.isEmpty && senderIp != atomicConnectedServerIp && !isParty)
            if ipChanged {
                atomicConnectedServerIp = senderIp
            }
            stateLock.unlock()
            if ipChanged {
                DispatchQueue.main.async { [weak self] in
                    guard let self = self else { return }
                    if !self.isPartyJoined && self.connectedServerIp != senderIp && self.selectedServerIp == senderIp {
                        self.connectedServerIp = senderIp
                    }
                }
            }

            // Parse Little-Endian 12-Byte Header:
            // bytes[0..3]: seq (UInt32 LE)
            // bytes[4..7]: timestamp_ms (UInt32 LE)
            // bytes[8]: rawCodec (codec = rawCodec & 0x0F, hopCount = (rawCodec >> 4) & 0x07)
            // bytes[9]: channels (1 or 2)
            // bytes[10..11]: sampleRateDiv100 (UInt16 LE, 480 = 48000 Hz)
            let seq = UInt32(buffer[0]) | (UInt32(buffer[1]) << 8) | (UInt32(buffer[2]) << 16) | (UInt32(buffer[3]) << 24)
            let rawCodec = buffer[8]
            let codec = rawCodec & 0x0F
            let hopCount = (rawCodec >> 4) & 0x07
            let channels = Int(buffer[9] == 1 ? 1 : 2)
            let srDiv100 = UInt16(buffer[10]) | (UInt16(buffer[11]) << 8)

            if (codec != 0 && codec != 1) || srDiv100 != 480 {
                continue
            }

            // Snapshot thread-safe state (packet loss is accounted after reorder window below)
            stateLock.lock()
            packetsReceived += 1
            let relayActive = atomicRelayActive
            let curVolume = atomicVolume
            let curMuted = atomicMuted
            let curTargetMs = atomicBufferTargetMs
            let curBufferMode = atomicBufferMode
            let btRoute = atomicBluetoothRoute
            let curRouteGen = atomicRouteGeneration
            stateLock.unlock()

            let effectiveTargetMs = (btRoute && curBufferMode == "AUTO") ? max(60, curTargetMs) : curTargetMs

            // Multi-Hop Party Relay (Daisy-Chain Forwarding) with thread-safe snapshot
            if relayActive && hopCount < 4 {
                var relayPkt = Array(buffer[0..<bytesRead])
                let nextHop = hopCount + 1
                relayPkt[8] = (codec & 0x0F) | (((nextHop) & 0x07) << 4)

                peersLock.lock()
                let peersSnapshot = Array(partyPeerIps)
                peersLock.unlock()

                let nowTs = ProcessInfo.processInfo.systemUptime
                if nowTs - lastIpRefresh > 2.0 {
                    cachedMyIps = AirSpeakerEngine.getLocalIpv4Addresses()
                    lastIpRefresh = nowTs
                }
                for peer in peersSnapshot {
                    if peer != senderIp && !cachedMyIps.contains(peer) {
                        sendAudioPacket(relayPkt, toIp: peer, port: 5004)
                    }
                }
            }

            // Codec Fallback: If sender sends Opus (codec == 1), auto-request Lossless PCM16
            if codec == 1 {
                stateLock.lock()
                self.receivedOpusPacket = true
                stateLock.unlock()
                let now = ProcessInfo.processInfo.systemUptime
                if now - localLastSyncReq > 2.0 {
                    localLastSyncReq = now
                    DispatchQueue.main.async { [weak self] in
                        self?.sendConfigSync(forcePcm: true, targetIp: senderIp)
                    }
                }
                continue
            }

            // Audio Playout (PCM16) with 32-bit wrap-safe reordering & accurate loss accounting
            let nowUptime = ProcessInfo.processInfo.systemUptime
            let isStreamRestart = !hasSeqInitialized
                || (nowUptime - lastPacketArrivalUptime) > 2.5
                || (seq < 15 && (highestSeq64 & 0xFFFF_FFFF) > 30 && (highestSeq64 & 0xFFFF_FFFF) < 0xFFFE_0000)
            lastPacketArrivalUptime = nowUptime

            let seq64: UInt64
            if isStreamRestart {
                reorderMap.removeAll(keepingCapacity: true)
                hasSeqInitialized = true
                seq64 = UInt64(seq)
                expectedSeq64 = seq64
                highestSeq64 = seq64
                audioControlQueue.async { [weak self] in
                    self?.hasPlayedAudioInSession = false
                }
            } else {
                let diffFromHighest = Int32(bitPattern: seq &- UInt32(truncatingIfNeeded: highestSeq64))
                let signedSeq = Int64(highestSeq64) + Int64(diffFromHighest)
                guard signedSeq >= 0 else { continue }
                seq64 = UInt64(signedSeq)

                // Drop late packets already played past expectedSeq64 without mutating highestSeq64 or double-counting loss
                if seq64 < expectedSeq64 {
                    continue
                }
                if seq64 > highestSeq64 {
                    highestSeq64 = seq64
                }
                if reorderMap[seq64] != nil {
                    continue
                }
            }

            let pcmPayloadBytes = bytesRead - 12
            guard pcmPayloadBytes >= 2 else { continue }
            reorderMap[seq64] = (channels: channels, payload: Array(buffer[12..<bytesRead]))

            // Hard bound on reorder map size (64 packets)
            while reorderMap.count > 64 {
                if let oldestKey = reorderMap.keys.min() {
                    reorderMap.removeValue(forKey: oldestKey)
                    if oldestKey >= expectedSeq64 {
                        let skipped = (oldestKey - expectedSeq64) + 1
                        stateLock.lock()
                        packetsLost += skipped
                        stateLock.unlock()
                        expectedSeq64 = oldestKey + 1
                    }
                } else {
                    break
                }
            }

            // Reorder window: hold up to 3 packets (15ms) to recover out-of-order arrivals before declaring loss
            let maxReorderWindow: UInt64 = 3
            while isRxSessionActive(sessionId) {
                if let entry = reorderMap.removeValue(forKey: expectedSeq64) {
                    expectedSeq64 &+= 1
                    let payload = entry.payload
                    let pktChannels = entry.channels
                    let sampleCount = payload.count / 2
                    let frameCount = AVAudioFrameCount(pktChannels == 1 ? sampleCount : (sampleCount / 2))
                    guard frameCount > 0 else { continue }

                    if curRouteGen != lastSeenRouteGen || !btRoute {
                        btCoalesceL.removeAll(keepingCapacity: true)
                        btCoalesceR.removeAll(keepingCapacity: true)
                        lastSeenRouteGen = curRouteGen
                    }

                    let inCount = Int(frameCount)
                    if scratchL.count < inCount {
                        scratchL = [Float](repeating: 0, count: inCount)
                        scratchR = [Float](repeating: 0, count: inCount)
                    }

                    scratchL.withUnsafeMutableBufferPointer { lBuf in
                        scratchR.withUnsafeMutableBufferPointer { rBuf in
                            guard let leftPtr = lBuf.baseAddress, let rightPtr = rBuf.baseAddress else { return }
                            if pktChannels == 1 {
                                for i in 0..<inCount {
                                    let off = i * 2
                                    let u16 = UInt16(payload[off]) | (UInt16(payload[off + 1]) << 8)
                                    let s = Float(Int16(bitPattern: u16)) / 32768.0
                                    leftPtr[i] = s
                                    rightPtr[i] = s
                                }
                            } else {
                                for i in 0..<inCount {
                                    let offL = i * 4
                                    let offR = offL + 2
                                    let uL = UInt16(payload[offL]) | (UInt16(payload[offL + 1]) << 8)
                                    let uR = UInt16(payload[offR]) | (UInt16(payload[offR + 1]) << 8)
                                    leftPtr[i] = Float(Int16(bitPattern: uL)) / 32768.0
                                    rightPtr[i] = Float(Int16(bitPattern: uR)) / 32768.0
                                }
                            }

                            let gain: Float = curMuted ? 0.0 : curVolume
                            if curMuted {
                                memset(leftPtr, 0, inCount * MemoryLayout<Float>.size)
                                memset(rightPtr, 0, inCount * MemoryLayout<Float>.size)
                                rxEQDSP.reset()
                            } else {
                                rxEQDSP.processFloatStereo(left: leftPtr, right: rightPtr, frameCount: inCount, gain: gain)
                            }
                        }
                    }

                    // Coalesce incoming 5ms PCM frames into 20ms (960-frame) blocks on Bluetooth A2DP/LE Audio
                    // so the player node is not flooded with 200 tiny buffers per second.
                    let schedFrames: AVAudioFrameCount
                    var useCoalesced = false
                    if btRoute && inCount < 960 {
                        btCoalesceL.append(contentsOf: scratchL[0..<inCount])
                        btCoalesceR.append(contentsOf: scratchR[0..<inCount])
                        if btCoalesceL.count < 960 {
                            continue
                        }
                        schedFrames = AVAudioFrameCount(btCoalesceL.count)
                        useCoalesced = true
                    } else {
                        schedFrames = frameCount
                    }

                    let schedDurMs = max(1.0, (Double(schedFrames) * 1000.0) / 48000.0)
                    stateLock.lock()
                    atomicFrameDurationMs = schedDurMs
                    stateLock.unlock()

                    let headroomMs = (btRoute && curBufferMode == "AUTO") ? 25.0 : 15.0
                    let maxQueued = max(btRoute ? 2 : 4, Int(ceil((Double(effectiveTargetMs) + headroomMs) / schedDurMs)))
                    if audioBufferQueueCount.value >= maxQueued {
                        if useCoalesced {
                            btCoalesceL.removeAll(keepingCapacity: true)
                            btCoalesceR.removeAll(keepingCapacity: true)
                        }
                        continue
                    }

                    if let pcmBuf = AVAudioPCMBuffer(pcmFormat: audioFormat, frameCapacity: schedFrames) {
                        pcmBuf.frameLength = schedFrames
                        let left = pcmBuf.floatChannelData![0]
                        let right = pcmBuf.floatChannelData![1]

                        if useCoalesced {
                            btCoalesceL.withUnsafeBufferPointer { srcL in
                                if let base = srcL.baseAddress {
                                    memcpy(left, base, Int(schedFrames) * MemoryLayout<Float>.size)
                                }
                            }
                            btCoalesceR.withUnsafeBufferPointer { srcR in
                                if let base = srcR.baseAddress {
                                    memcpy(right, base, Int(schedFrames) * MemoryLayout<Float>.size)
                                }
                            }
                            btCoalesceL.removeAll(keepingCapacity: true)
                            btCoalesceR.removeAll(keepingCapacity: true)
                        } else {
                            scratchL.withUnsafeBufferPointer { srcL in
                                if let base = srcL.baseAddress {
                                    memcpy(left, base, Int(schedFrames) * MemoryLayout<Float>.size)
                                }
                            }
                            scratchR.withUnsafeBufferPointer { srcR in
                                if let base = srcR.baseAddress {
                                    memcpy(right, base, Int(schedFrames) * MemoryLayout<Float>.size)
                                }
                            }
                        }

                        let targetDouble = Double(effectiveTargetMs)
                        let startupMinPrebuffer = max(1, Int(round(targetDouble / schedDurMs)))
                        let resumeCapMs = (btRoute && curBufferMode == "AUTO") ? 60.0 : targetDouble
                        let resumeMinPrebuffer = max(1, Int(round(min(targetDouble, resumeCapMs) / schedDurMs)))
                        guard isRxSessionActive(sessionId) else { break }
                        audioControlQueue.async { [weak self] in
                            guard let self = self, self.isRxSessionActive(sessionId) else { return }

                            let playSession = self.playbackSessionId
                            let nowSchedUptime = ProcessInfo.processInfo.systemUptime
                            if self.audioBufferQueueCount.value == 0 && !self.isPrebufferingAudio {
                                self.atomicUnderruns.increment()
                                // Only hard-pause and re-prebuffer when silence genuinely persists (> 80ms)
                                if self.atomicLastScheduleUptime > 0 && (nowSchedUptime - self.atomicLastScheduleUptime) > 0.080 {
                                    self.isPrebufferingAudio = true
                                    if self.playerNode.isPlaying {
                                        self.playerNode.pause()
                                    }
                                }
                            }
                            self.atomicLastScheduleUptime = nowSchedUptime
                            self.audioBufferQueueCount.increment()
                            self.playerNode.scheduleBuffer(pcmBuf, at: nil, options: []) { [weak self] in
                                guard let self = self else { return }
                                self.audioControlQueue.async {
                                    if self.playbackSessionId == playSession {
                                        self.audioBufferQueueCount.decrement()
                                    }
                                }
                            }
                            let neededPrebuffer = self.hasPlayedAudioInSession ? resumeMinPrebuffer : startupMinPrebuffer
                            if (self.isPrebufferingAudio && self.audioBufferQueueCount.value >= neededPrebuffer) ||
                               (!self.isPrebufferingAudio && !self.playerNode.isPlaying) {
                                self.isPrebufferingAudio = false
                                self.hasPlayedAudioInSession = true
                                if !self.audioEngine.isRunning {
                                    try? self.audioEngine.start()
                                }
                                if !self.playerNode.isPlaying {
                                    self.playerNode.play()
                                }
                            }
                        }
                    }
                } else if highestSeq64 >= expectedSeq64 && (highestSeq64 - expectedSeq64) > maxReorderWindow {
                    // Packet expectedSeq64 did not arrive within the reorder window -> count as lost once and advance
                    stateLock.lock()
                    packetsLost += 1
                    stateLock.unlock()
                    expectedSeq64 &+= 1
                } else {
                    break
                }
            }
        }
    }

    private func sendAudioPacket(_ data: [UInt8], toIp: String, port: Int) {
        var dest = sockaddr_in()
        dest.sin_family = sa_family_t(AF_INET)
        dest.sin_port = in_port_t(port).bigEndian
        guard inet_pton(AF_INET, toIp, &dest.sin_addr) == 1 else { return }

        socketLock.lock()
        defer { socketLock.unlock() }
        if relayTxSocket < 0 {
            relayTxSocket = socket(AF_INET, SOCK_DGRAM, 0)
        }
        guard relayTxSocket >= 0 else { return }

        _ = withUnsafePointer(to: &dest) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                sendto(relayTxSocket, data, data.count, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
    }

    // MARK: - Option A: Internal System Audio Capture & Streamer (UDP 5004)
    public func toggleServingInternalAudio(targetIp: String = "") {
        if isInternalAudioServing {
            stopServingInternalAudio()
        } else {
            startServingInternalAudio(targetIp: targetIp)
        }
    }

    private func extractInterleavedInt16Stereo(from sampleBuffer: CMSampleBuffer) -> [Int16]? {
        guard let formatDesc = CMSampleBufferGetFormatDescription(sampleBuffer),
              let asbdPtr = CMAudioFormatDescriptionGetStreamBasicDescription(formatDesc) else {
            return nil
        }
        let asbd = asbdPtr.pointee
        let channels = Int(asbd.mChannelsPerFrame)
        let frameCount = CMSampleBufferGetNumSamples(sampleBuffer)
        guard channels > 0, frameCount > 0 else { return nil }

        let isFloat = (asbd.mFormatFlags & kAudioFormatFlagIsFloat) != 0
        let isNonInterleaved = (asbd.mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0
        let isBigEndian = (asbd.mFormatFlags & kAudioFormatFlagIsBigEndian) != 0

        let bufferCount = isNonInterleaved ? channels : 1
        let listSize = MemoryLayout<AudioBufferList>.size + max(0, bufferCount - 1) * MemoryLayout<AudioBuffer>.size
        let rawList = UnsafeMutableRawPointer.allocate(byteCount: listSize, alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { rawList.deallocate() }
        let ablPtr = rawList.bindMemory(to: AudioBufferList.self, capacity: 1)

        var blockBuffer: CMBlockBuffer?
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer,
            bufferListSizeNeededOut: nil,
            bufferListOut: ablPtr,
            bufferListSize: listSize,
            blockBufferAllocator: nil,
            blockBufferMemoryAllocator: nil,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment,
            blockBufferOut: &blockBuffer
        )
        guard status == noErr else { return nil }

        let buffers = UnsafeMutableAudioBufferListPointer(ablPtr)
        var out = [Int16](repeating: 0, count: frameCount * 2)

        @inline(__always)
        func floatToInt16(_ v: Float) -> Int16 {
            guard v.isFinite else { return 0 }
            let clamped = max(-1.0, min(1.0, v))
            return Int16(clamped * 32767.0)
        }

        if isNonInterleaved {
            guard let leftData = buffers[0].mData else { return nil }
            let rightData = (buffers.count > 1 ? buffers[1].mData : buffers[0].mData) ?? leftData
            if isFloat {
                let lPtr = leftData.bindMemory(to: Float.self, capacity: frameCount)
                let rPtr = rightData.bindMemory(to: Float.self, capacity: frameCount)
                for i in 0..<frameCount {
                    out[i * 2] = floatToInt16(lPtr[i])
                    out[i * 2 + 1] = floatToInt16(rPtr[i])
                }
            } else {
                let lPtr = leftData.bindMemory(to: Int16.self, capacity: frameCount)
                let rPtr = rightData.bindMemory(to: Int16.self, capacity: frameCount)
                for i in 0..<frameCount {
                    out[i * 2] = isBigEndian ? Int16(bigEndian: lPtr[i]) : lPtr[i]
                    out[i * 2 + 1] = isBigEndian ? Int16(bigEndian: rPtr[i]) : rPtr[i]
                }
            }
        } else {
            guard let data = buffers[0].mData else { return nil }
            if isFloat {
                let ptr = data.bindMemory(to: Float.self, capacity: frameCount * channels)
                for i in 0..<frameCount {
                    let l = ptr[i * channels]
                    let r = (channels > 1) ? ptr[i * channels + 1] : l
                    out[i * 2] = floatToInt16(l)
                    out[i * 2 + 1] = floatToInt16(r)
                }
            } else {
                let ptr = data.bindMemory(to: Int16.self, capacity: frameCount * channels)
                for i in 0..<frameCount {
                    let rawL = ptr[i * channels]
                    let rawR = (channels > 1) ? ptr[i * channels + 1] : rawL
                    out[i * 2] = isBigEndian ? Int16(bigEndian: rawL) : rawL
                    out[i * 2 + 1] = isBigEndian ? Int16(bigEndian: rawR) : rawR
                }
            }
        }
        return out
    }

    public func startServingInternalAudio(targetIp: String = "") {
        guard !isInternalAudioServing else { return }

        let cleanTarget = targetIp.trimmingCharacters(in: .whitespacesAndNewlines)
        stateLock.lock()
        atomicServeTargetIp = cleanTarget
        if !cleanTarget.isEmpty && cleanTarget != "0.0.0.0" {
            atomicConnectedServerIp = cleanTarget
        }
        stateLock.unlock()
        txEQDSP.reset()

        let recorder = RPScreenRecorder.shared()
        guard recorder.isAvailable else {
            DispatchQueue.main.async {
                self.statusMessage = "Screen recorder unavailable for internal audio"
            }
            return
        }

        // Pre-warm subnet broadcast IP on caller thread so the real-time audio callback never calls getifaddrs()
        _ = getCachedSubnetBroadcastIp(forceRefresh: true)

        let newSock = socket(AF_INET, SOCK_DGRAM, 0)
        guard newSock >= 0 else {
            DispatchQueue.main.async {
                self.statusMessage = "Failed to open UDP transmit socket"
            }
            return
        }
        var broadcast: Int32 = 1
        setsockopt(newSock, SOL_SOCKET, SO_BROADCAST, &broadcast, socklen_t(MemoryLayout<Int32>.size))
        var sndBuf: Int32 = 65536
        setsockopt(newSock, SOL_SOCKET, SO_SNDBUF, &sndBuf, socklen_t(MemoryLayout<Int32>.size))

        socketLock.lock()
        closeSocket(&serveTxSocket)
        serveTxSocket = newSock
        socketLock.unlock()

        var seq: UInt32 = 1
        var sampleAccumulator: [Int16] = []
        let serveLock = NSLock()
        var resamplePhase: Double = 0.0
        var prevResampleL: Float = 0.0
        var prevResampleR: Float = 0.0
        var hasPrevResample: Bool = false

        recorder.startCapture(handler: { [weak self] (sampleBuffer, bufferType, error) in
            guard let self = self, error == nil, bufferType == .audioApp else { return }
            self.socketLock.lock()
            let txOpen = self.serveTxSocket >= 0
            self.socketLock.unlock()
            guard txOpen else { return }

            guard let rawStereo = self.extractInterleavedInt16Stereo(from: sampleBuffer) else { return }

            var inSampleRate: Double = 48000.0
            if let fmtDesc = CMSampleBufferGetFormatDescription(sampleBuffer),
               let asbdPtr = CMAudioFormatDescriptionGetStreamBasicDescription(fmtDesc) {
                let asbd = asbdPtr.pointee
                if asbd.mSampleRate > 8000.0 {
                    inSampleRate = asbd.mSampleRate
                }
            }

            var maxSample: Int32 = 0
            serveLock.lock()

            // Fractional phase-continuous resampler (eliminates chunk-boundary clicks at 44.1 kHz -> 48 kHz)
            let decodedStereo: [Int16]
            if abs(inSampleRate - 48000.0) > 100.0 && rawStereo.count >= 2 {
                let inFrames = rawStereo.count / 2
                let step = inSampleRate / 48000.0
                var resampled: [Int16] = []
                resampled.reserveCapacity(Int(ceil(Double(inFrames) / step)) * 2 + 4)

                let lastValidPos = Double(inFrames - 1)
                while resamplePhase < lastValidPos {
                    let l: Float
                    let r: Float
                    if resamplePhase < 0.0 {
                        let frac = Float(resamplePhase + 1.0)
                        let s0L = hasPrevResample ? prevResampleL : Float(rawStereo[0])
                        let s0R = hasPrevResample ? prevResampleR : Float(rawStereo[1])
                        l = s0L * (1.0 - frac) + Float(rawStereo[0]) * frac
                        r = s0R * (1.0 - frac) + Float(rawStereo[1]) * frac
                    } else {
                        let idx0 = Int(resamplePhase)
                        let idx1 = min(inFrames - 1, idx0 + 1)
                        let frac = Float(resamplePhase - Double(idx0))
                        l = Float(rawStereo[idx0 * 2]) * (1.0 - frac) + Float(rawStereo[idx1 * 2]) * frac
                        r = Float(rawStereo[idx0 * 2 + 1]) * (1.0 - frac) + Float(rawStereo[idx1 * 2 + 1]) * frac
                    }
                    resampled.append(Int16(max(-32768.0, min(32767.0, l.rounded()))))
                    resampled.append(Int16(max(-32768.0, min(32767.0, r.rounded()))))
                    resamplePhase += step
                }
                prevResampleL = Float(rawStereo[(inFrames - 1) * 2])
                prevResampleR = Float(rawStereo[(inFrames - 1) * 2 + 1])
                hasPrevResample = true
                resamplePhase -= Double(inFrames)
                decodedStereo = resampled
            } else {
                resamplePhase = 0.0
                hasPrevResample = false
                decodedStereo = rawStereo
            }

            sampleAccumulator.append(contentsOf: decodedStereo)

            while sampleAccumulator.count >= 480 {
                var slice = Array(sampleAccumulator.prefix(480))
                sampleAccumulator.removeFirst(480)

                self.txEQDSP.processInt16Samples(&slice, channels: 2)

                var packet = [UInt8](repeating: 0, count: 972)
                packet[0] = UInt8(seq & 0xFF)
                packet[1] = UInt8((seq >> 8) & 0xFF)
                packet[2] = UInt8((seq >> 16) & 0xFF)
                packet[3] = UInt8((seq >> 24) & 0xFF)

                let ts = UInt32(ProcessInfo.processInfo.systemUptime * 1000) & 0xFFFFFFFF
                packet[4] = UInt8(ts & 0xFF)
                packet[5] = UInt8((ts >> 8) & 0xFF)
                packet[6] = UInt8((ts >> 16) & 0xFF)
                packet[7] = UInt8((ts >> 24) & 0xFF)

                packet[8] = 0 // PCM16
                packet[9] = 2 // Stereo
                packet[10] = UInt8(480 & 0xFF)
                packet[11] = UInt8((480 >> 8) & 0xFF)

                for j in 0..<480 {
                    let s = slice[j]
                    let a = abs(Int32(s))
                    if a > maxSample { maxSample = a }
                    let u = UInt16(bitPattern: s)
                    packet[12 + j * 2] = UInt8(u & 0xFF)
                    packet[12 + j * 2 + 1] = UInt8((u >> 8) & 0xFF)
                }

                seq &+= 1
                self.stateLock.lock()
                self.servePacketsSent += 1
                self.stateLock.unlock()

                let destIp: String
                self.stateLock.lock()
                let targetServe = self.atomicServeTargetIp
                let curIp = self.atomicConnectedServerIp
                self.stateLock.unlock()
                if !targetServe.isEmpty {
                    destIp = targetServe
                } else if !targetIp.isEmpty {
                    destIp = targetIp
                } else {
                    destIp = curIp.isEmpty ? "0.0.0.0" : curIp
                }
                self.stateLock.lock()
                let relayActiveNow = self.atomicRelayActive
                self.stateLock.unlock()
                if destIp != "0.0.0.0" || relayActiveNow {
                    self.sendServePacket(packet, toIp: destIp)
                }
            }
            serveLock.unlock()

            let peak = min(1.0, Float(maxSample) / 32768.0)
            let nowPeakTs = ProcessInfo.processInfo.systemUptime
            var shouldDispatchPeak = false
            self.stateLock.lock()
            self.atomicServePeakLevel = max(self.atomicServePeakLevel, peak)
            if (nowPeakTs - self.lastServePeakDispatchUptime) >= 0.060 {
                self.lastServePeakDispatchUptime = nowPeakTs
                shouldDispatchPeak = true
            }
            let publishedPeak = self.atomicServePeakLevel
            if shouldDispatchPeak {
                self.atomicServePeakLevel = 0.0
            }
            self.stateLock.unlock()
            if shouldDispatchPeak {
                DispatchQueue.main.async { [weak self] in
                    self?.servePeakLevel = publishedPeak
                }
            }
        }) { [weak self] error in
            DispatchQueue.main.async {
                if let error = error {
                    self?.statusMessage = "Capture error: \(error.localizedDescription)"
                    self?.isInternalAudioServing = false
                    if let self = self {
                        self.socketLock.lock()
                        self.closeSocket(&self.serveTxSocket)
                        self.socketLock.unlock()
                    }
                } else {
                    self?.isInternalAudioServing = true
                    self?.statusMessage = "Serving Internal Audio"
                    self?.startStatsTimer()
                }
            }
        }
    }

    private func sendServePacket(_ packet: [UInt8], toIp: String) {
        let subnetBcast = (toIp == "255.255.255.255") ? getCachedSubnetBroadcastIp() : nil

        stateLock.lock()
        let tPort = self.atomicTargetServerPort
        let relayOn = self.atomicRelayActive
        stateLock.unlock()

        let sPort = in_port_t(tPort).bigEndian
        let partyPeerPort = in_port_t(5004).bigEndian

        let peers: [String]
        if relayOn {
            peersLock.lock()
            peers = Array(self.partyPeerIps)
            peersLock.unlock()
        } else {
            peers = []
        }

        socketLock.lock()
        defer { socketLock.unlock() }
        guard serveTxSocket >= 0 else { return }

        if toIp != "0.0.0.0" {
            var destAddr = sockaddr_in()
            destAddr.sin_family = sa_family_t(AF_INET)
            destAddr.sin_port = sPort
            if inet_pton(AF_INET, toIp, &destAddr.sin_addr) == 1 {
                withUnsafePointer(to: &destAddr) { addrPtr in
                    _ = addrPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                        sendto(self.serveTxSocket, packet, 972, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
                    }
                }
            }
        }

        if let bcast = subnetBcast {
            var bcastAddr = sockaddr_in()
            bcastAddr.sin_family = sa_family_t(AF_INET)
            bcastAddr.sin_port = sPort
            if inet_pton(AF_INET, bcast, &bcastAddr.sin_addr) == 1 {
                withUnsafePointer(to: &bcastAddr) { addrPtr in
                    _ = addrPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                        sendto(self.serveTxSocket, packet, 972, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
                    }
                }
            }
        }

        for peer in peers where peer != toIp {
            var peerAddr = sockaddr_in()
            peerAddr.sin_family = sa_family_t(AF_INET)
            peerAddr.sin_port = partyPeerPort
            if inet_pton(AF_INET, peer, &peerAddr.sin_addr) == 1 {
                withUnsafePointer(to: &peerAddr) { addrPtr in
                    _ = addrPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                        sendto(self.serveTxSocket, packet, 972, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
                    }
                }
            }
        }
    }

    public func stopServingInternalAudio() {
        guard isInternalAudioServing else { return }
        RPScreenRecorder.shared().stopCapture { [weak self] _ in
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.txEQDSP.reset()
                self.isInternalAudioServing = false
                self.statusMessage = "Internal Audio Sender Stopped"
                self.servePeakLevel = 0.0
                self.serveTxPps = 0
                self.stateLock.lock()
                self.atomicServePeakLevel = 0.0
                self.lastServePeakDispatchUptime = 0
                self.stateLock.unlock()
                self.socketLock.lock()
                self.closeSocket(&self.serveTxSocket)
                self.socketLock.unlock()
                if !self.isAudioPlaying {
                    self.stopStatsTimer()
                }
            }
        }
    }

    // MARK: - Exact Port 5005 Control Protocol
    private func startControlSocket() {
        controlSocket = socket(AF_INET, SOCK_DGRAM, 0)
        guard controlSocket >= 0 else { return }

        var opt: Int32 = 1
        setsockopt(controlSocket, SOL_SOCKET, SO_REUSEADDR, &opt, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(controlSocket, SOL_SOCKET, SO_REUSEPORT, &opt, socklen_t(MemoryLayout<Int32>.size))
        setsockopt(controlSocket, SOL_SOCKET, SO_BROADCAST, &opt, socklen_t(MemoryLayout<Int32>.size))

        var tv = timeval(tv_sec: 0, tv_usec: 500_000)
        setsockopt(controlSocket, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))

        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = in_port_t(5005).bigEndian
        addr.sin_addr.s_addr = in_addr_t(0)

        let bindRes = withUnsafePointer(to: &addr) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                bind(controlSocket, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }

        if bindRes < 0 {
            print("Failed to bind UDP port 5005")
            closeSocket(&controlSocket)
            return
        }

        isRunningControl = true
        controlThread = Thread { [weak self] in
            self?.runControlRxLoop()
        }
        controlThread?.qualityOfService = .utility
        controlThread?.start()
    }

    private func runControlRxLoop() {
        var buffer = [UInt8](repeating: 0, count: 4096)
        var senderAddr = sockaddr_in()
        var senderLen = socklen_t(MemoryLayout<sockaddr_in>.size)

        while isRunningControl && controlSocket >= 0 {
            let bytesRead = withUnsafeMutablePointer(to: &senderAddr) { addrPtr in
                addrPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                    recvfrom(controlSocket, &buffer, buffer.count, 0, sa, &senderLen)
                }
            }

            guard bytesRead > 0 else { continue }

            var senderIpStr = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
            inet_ntop(AF_INET, &senderAddr.sin_addr, &senderIpStr, socklen_t(INET_ADDRSTRLEN))
            let senderIp = String(cString: senderIpStr)

            let myIps = AirSpeakerEngine.getLocalIpv4Addresses()
            if myIps.contains(senderIp) { continue }

            let data = Data(buffer[0..<bytesRead])
            guard let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                  let type = json["type"] as? String else { continue }

            DispatchQueue.main.async { [weak self] in
                self?.handleControlMessage(type: type, payload: json, senderIp: senderIp)
            }
        }
    }

    private func handleControlMessage(type: String, payload: [String: Any], senderIp: String) {
        switch type {
        case "PC_ANNOUNCE":
            let pcName = payload["pc_name"] as? String ?? (payload["device"] as? String ?? "PC Server")
            let aPort = (payload["audio_port"] as? NSNumber)?.intValue ?? ((payload["port"] as? NSNumber)?.intValue ?? 5004)
            let isServing = payload["serving"] as? Bool ?? false
            let platform = payload["platform"] as? String ?? "pc"
            let isExt = payload["is_extended_host"] as? Bool ?? false
            let isHost = (payload["is_party_host"] as? Bool ?? (payload["party_mode"] as? Bool ?? false)) || isExt

            if isHost {
                discoveredServers.removeAll { $0.ip == senderIp }
                if isPartyJoinScreenActive || isPartyJoined {
                    updateDiscoveredPartyHost(name: pcName, ip: senderIp, port: 5004, isExtended: isExt)
                }
            } else {
                let extraIps = payload["ips"] as? [String] ?? []
                updateDiscoveredServer(ip: senderIp, hostname: pcName, port: aPort, serving: isServing, platform: platform, extraIps: extraIps)
                discoveredPartyHosts.removeAll { $0.ip == senderIp }
            }

            if !isHost {
                let pcTargetSrvIp = (payload["target_server_ip"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if isInternalAudioServing && !isPartyHost &&
                    (payload["playing"] as? Bool == true) &&
                    !pcTargetSrvIp.isEmpty && AirSpeakerEngine.getLocalIpv4Addresses().contains(pcTargetSrvIp) {
                    stateLock.lock()
                    atomicServeTargetIp = senderIp
                    if aPort >= 1024 && aPort <= 65535 {
                        atomicTargetServerPort = UInt16(aPort)
                    }
                    stateLock.unlock()
                    connectedServerIp = senderIp
                    if aPort >= 1024 && aPort <= 65535 {
                        targetServerPort = UInt16(aPort)
                    }
                }

                let discSrvIp = (payload["disconnected_server_ip"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                if isInternalAudioServing && !isPartyHost &&
                    !discSrvIp.isEmpty && AirSpeakerEngine.getLocalIpv4Addresses().contains(discSrvIp) {
                    stateLock.lock()
                    if atomicServeTargetIp == senderIp {
                        atomicServeTargetIp = ""
                        atomicConnectedServerIp = ""
                    }
                    stateLock.unlock()
                    if connectedServerIp == senderIp {
                        connectedServerIp = ""
                    }
                }

                if !isPartyJoined && selectedServerIp != nil && senderIp == selectedServerIp! {
                    updateServerIp(senderIp)
                    connectedServerName = pcName
                }
            }

        case "BEACON":
            if (payload["party_discover"] as? Bool == true) && ((isPartyHost && isPartyHostBroadcasting) || isPartyExtending) {
                broadcastBeacon()
            }
            let dev = payload["device"] as? String ?? (payload["device_name"] as? String ?? "Device")
            let isHost = payload["is_party_host"] as? Bool ?? false
            let isExt = payload["is_extended_host"] as? Bool ?? false
            let isPartyHostBeacon = isHost || isExt || (payload["party_mode"] as? Bool ?? false)
            let isPartyJoin = payload["party_join"] as? Bool
            let bPort = (payload["audio_port"] as? NSNumber)?.intValue ?? 5004

            if isPartyHostBeacon {
                discoveredServers.removeAll { $0.ip == senderIp }
                if isPartyJoinScreenActive || isPartyJoined {
                    updateDiscoveredPartyHost(name: dev, ip: senderIp, port: 5004, isExtended: isExt)
                }
            } else {
                if payload["is_party_host"] != nil || payload["is_extended_host"] != nil || (payload["party_leave"] as? Bool == true) {
                    discoveredPartyHosts.removeAll { $0.ip == senderIp }
                }
                let isServingBeacon = payload["serving"] as? Bool ?? false
                if isServingBeacon {
                    let platform = payload["platform"] as? String ?? "android"
                    let extraIps = payload["ips"] as? [String] ?? []
                    updateDiscoveredServer(ip: senderIp, hostname: dev, port: bPort, serving: true, platform: platform, extraIps: extraIps)
                } else {
                    discoveredServers.removeAll { $0.ip == senderIp && $0.platform != "pc" }
                }
            }

            let targetSrvIp = (payload["target_server_ip"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if isInternalAudioServing && !isPartyHost &&
                !targetSrvIp.isEmpty && AirSpeakerEngine.getLocalIpv4Addresses().contains(targetSrvIp) {
                stateLock.lock()
                atomicServeTargetIp = senderIp
                if bPort >= 1024 && bPort <= 65535 {
                    atomicTargetServerPort = UInt16(bPort)
                }
                stateLock.unlock()
                connectedServerIp = senderIp
                if bPort >= 1024 && bPort <= 65535 {
                    targetServerPort = UInt16(bPort)
                }
            }

            let discSrvIp = (payload["disconnected_server_ip"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if isInternalAudioServing && !isPartyHost &&
                !discSrvIp.isEmpty && AirSpeakerEngine.getLocalIpv4Addresses().contains(discSrvIp) {
                stateLock.lock()
                if atomicServeTargetIp == senderIp {
                    atomicServeTargetIp = ""
                    atomicConnectedServerIp = ""
                }
                stateLock.unlock()
                if connectedServerIp == senderIp {
                    connectedServerIp = ""
                }
            }

            // Downstream peer discovery (verify party_host_ip target)
            if (isPartyHost || isPartyExtending) {
                let targetHost = (payload["party_host_ip"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                let isForThisHost = targetHost.isEmpty || targetHost == "255.255.255.255" || AirSpeakerEngine.getLocalIpv4Addresses().contains(targetHost)
                if isForThisHost {
                    let isPartyLeave = payload["party_leave"] as? Bool ?? false
                    if isPartyJoin == true && !isHost {
                        peersLock.lock()
                        let isNewPeer = partyPeerIps.insert(senderIp).inserted
                        peersLock.unlock()
                        updatePartyMember(name: dev, ip: senderIp)
                        if isNewPeer && isPartyHost && isPartyHostBroadcasting {
                            sendConfigSync(targetIp: senderIp)
                        }
                    } else if isPartyLeave {
                        peersLock.lock()
                        partyPeerIps.remove(senderIp)
                        peersLock.unlock()
                        partyMembers.removeAll { $0.ip == senderIp }
                    }
                }
            }

        case "CONFIG_REQUEST":
            let targetServerIp = (payload["target_server_ip"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if targetServerIp.isEmpty || AirSpeakerEngine.getLocalIpv4Addresses().contains(targetServerIp) {
                sendConfigSync(forcePcm: isInternalAudioServing, targetIp: senderIp, forceSync: true)
            }

        case "CONFIG_SYNC":
            let targetServerIp = (payload["target_server_ip"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if !targetServerIp.isEmpty && !AirSpeakerEngine.getLocalIpv4Addresses().contains(targetServerIp) {
                return
            }
            let targetedUs = !targetServerIp.isEmpty && AirSpeakerEngine.getLocalIpv4Addresses().contains(targetServerIp)
            if !isPartyJoined {
                let matchesPlay = (selectedServerIp != nil && (senderIp == selectedServerIp! || atomicAllowedSenderIps.contains(senderIp)))
                stateLock.lock()
                let serveTarget = atomicServeTargetIp
                stateLock.unlock()
                let matchesServe = isInternalAudioServing && (targetedUs || (!serveTarget.isEmpty && senderIp == serveTarget))
                if !matchesPlay && !matchesServe {
                    return
                }
            }
            // Party Host Authority: ignore CONFIG_SYNC from party joiners
            if isPartyHost && isPartyHostBroadcasting {
                peersLock.lock()
                let isKnownPeer = partyPeerIps.contains(senderIp)
                peersLock.unlock()
                let fromHost = payload["is_party_host"] as? Bool ?? false
                if isKnownPeer || (payload["party_join"] as? Bool == true) || !fromHost {
                    return
                }
            }
            // Party Joiner Authority: only accept CONFIG_SYNC from joined Party Host
            if isPartyJoined && !currentPartyHostIp.isEmpty && senderIp != currentPartyHostIp {
                return
            }

            let inSyncId = (payload["sync_id"] as? NSNumber)?.intValue
            let inSessionId = (payload["session_id"] as? NSNumber)?.intValue
            let inRev = (payload["rev"] as? NSNumber)?.intValue ?? 0
            let forceSync = payload["force_sync"] as? Bool ?? false

            if let sid = inSyncId, seenSyncIds.contains(sid) {
                return
            }
            if let sessId = inSessionId {
                let lastSessRev = lastAppliedRevBySession[sessId] ?? 0
                if inRev <= lastSessRev && !forceSync { return }
                lastAppliedRevBySession[sessId] = inRev
            } else if let _ = inSyncId {
                if inRev < localRev && !forceSync { return }
            } else if inRev <= localRev && !forceSync {
                return
            }
            if let sid = inSyncId {
                if seenSyncIds.count >= 32 { seenSyncIds.removeFirst() }
                seenSyncIds.append(sid)
            }

            localRev = max(localRev, inRev)
            localSyncRev = localRev
            suppressSync = true
            defer { suppressSync = false }

            let isHostSync = (payload["party_host_sync"] as? Bool ?? false) || (payload["is_party_host"] as? Bool ?? false)
            let sliderProtected = !isPartyJoined && (
                isUserDraggingSlider || (ProcessInfo.processInfo.systemUptime - lastLocalSliderReleaseTime) < 0.35
            )

            if !sliderProtected {
                if !(isPartyJoined && isHostSync) {
                    if let vol = (payload["volume_gain"] as? NSNumber)?.floatValue {
                        volume = min(2.0, max(0.0, vol))
                    }
                    if let mute = payload["muted"] as? Bool {
                        isMuted = mute
                    }
                }
                if let profile = payload["audio_profile"] as? String {
                    soundMode = profile
                }
                if let bMode = payload["buffer_mode"] as? String {
                    bufferMode = bMode
                    if payload["custom_buffer_ms"] == nil {
                        if bMode == "LOW" { bufferTargetMs = 20 }
                        else if bMode == "MEDIUM" { bufferTargetMs = 40 }
                        else if bMode == "HIGH" { bufferTargetMs = 80 }
                    }
                } else if payload["auto_buffer"] as? Bool == true {
                    bufferMode = "AUTO"
                }
                if let targetMs = (payload["custom_buffer_ms"] as? NSNumber)?.intValue {
                    bufferTargetMs = min(200, max(10, targetMs))
                }
            }
            if let c = (payload["codec"] as? NSNumber)?.intValue {
                activeCodecName = (c == 1) ? "Opus" : "PCM16"
            }
            if let bRate = (payload["opus_bitrate_kbps"] as? NSNumber)?.intValue {
                opusBitrateKbps = String(bRate)
            }
            if let pcStreaming = payload["pc_streaming"] as? Bool, pcStreaming && !isAudioPlaying {
                statusMessage = "PC is streaming — Tap Start Speaker Player"
            }
            let pcName = (payload["pc_name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let devName = (payload["device"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            flashSyncFeedback(!pcName.isEmpty ? pcName : (!devName.isEmpty ? devName : senderIp))

        case "PARTY_KICK":
            let targetIp = payload["target_ip"] as? String ?? ""
            if targetIp.isEmpty || AirSpeakerEngine.getLocalIpv4Addresses().contains(targetIp) {
                leaveParty()
            }

        default:
            break
        }
    }

    public func sendConfigRequest(targetIp: String) {
        let clean = targetIp.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty, clean != "0.0.0.0", clean != "127.0.0.1", clean != "255.255.255.255" else { return }
        let req: [String: Any] = [
            "type": "CONFIG_REQUEST",
            "app": "AirSpeaker",
            "device": deviceName,
            "target_server_ip": clean
        ]
        sendControlMessage(req, toIp: clean)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) { [weak self] in
            self?.sendControlMessage(req, toIp: clean)
        }
    }

    public func sendConfigSync(forcePcm: Bool = false, targetIp: String? = nil, forceSync: Bool = false) {
        // Party Joiners cannot override Host bitrate, buffer size, or target delay
        if isPartyJoined && !forcePcm {
            return
        }
        if forcePcm {
            localRev += 1
        } else {
            guard !suppressSync else { return }
            localRev += 1
        }
        localSyncRev = localRev
        let syncId = ((Int(Date().timeIntervalSince1970 * 1000) ^ (localRev << 12) ^ localSessionId) & 0x7FFFFFFF)
        let isHost = isPartyHost && isPartyHostBroadcasting
        var cfg: [String: Any] = [
            "type": "CONFIG_SYNC",
            "session_id": localSessionId,
            "rev": localRev,
            "sync_id": syncId,
            "direction": isInternalAudioServing && isAudioPlaying ? "FULL_DUPLEX" : (isInternalAudioServing ? "PHONE_TO_PC" : "PC_TO_PHONE"),
            "audio_profile": soundMode,
            "codec": 0,
            "force_pcm": true,
            "platform": "ios",
            "opus_bitrate_kbps": Int(opusBitrateKbps) ?? 192,
            "frame_ms": 5,
            "buffer_mode": bufferMode,
            "custom_buffer_ms": Double(bufferTargetMs),
            "auto_buffer": (bufferMode == "AUTO"),
            "volume_gain": Double(volume),
            "muted": isMuted,
            "device": deviceName,
            "party_mode": isHost || isPartyExtending,
            "is_party_host": isHost,
            "party_host_sync": isHost,
            "audio_output_engine": outputEngineMode,
            "enable_audio_effects": enableAudioEffects,
            "exclusive_audio_mode": exclusiveAudioMode,
            "stop_on_headset_disconnect": stopOnHeadsetDisconnect
        ]
        if forceSync {
            cfg["force_sync"] = true
        }
        if !forceSync && !isHost && !isPartyJoined && !isInternalAudioServing, let sel = selectedServerIp, !sel.isEmpty {
            cfg["target_server_ip"] = sel
        }

        let sendOnce = { [weak self] in
            guard let self = self else { return }
            if let explicit = targetIp, !explicit.isEmpty, explicit != "255.255.255.255" {
                self.sendControlMessage(cfg, toIp: explicit)
                return
            }
            if isHost {
                self.peersLock.lock()
                let peers = Array(self.partyPeerIps)
                self.peersLock.unlock()
                for peer in peers {
                    self.sendControlMessage(cfg, toIp: peer)
                }
                return
            }
            var dests: [String] = []
            let localIps = AirSpeakerEngine.getLocalIpv4Addresses()
            if let sel = self.selectedServerIp, !sel.isEmpty, sel != "0.0.0.0", sel != "255.255.255.255", !localIps.contains(sel) {
                dests.append(sel)
            }
            if self.isInternalAudioServing {
                self.stateLock.lock()
                let serveTarget = self.atomicServeTargetIp
                self.stateLock.unlock()
                for cand in [serveTarget, self.connectedServerIp] {
                    let clean = cand.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !clean.isEmpty && clean != "0.0.0.0" && clean != "255.255.255.255" && !localIps.contains(clean) && !dests.contains(clean) {
                        dests.append(clean)
                    }
                }
            }
            for d in dests {
                self.sendControlMessage(cfg, toIp: d)
            }
        }

        sendOnce()
        // Redundant 80ms retry with identical sync_id/rev for 100% first-try Wi-Fi reliability
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08) {
            sendOnce()
        }
    }

    private func updateDiscoveredPartyHost(name: String, ip: String, port: Int, isExtended: Bool) {
        if let idx = discoveredPartyHosts.firstIndex(where: { $0.ip == ip }) {
            discoveredPartyHosts[idx].lastSeen = Date()
            discoveredPartyHosts[idx].isExtended = isExtended
        } else {
            discoveredPartyHosts.append(DiscoveredHost(name: name, ip: ip, port: port, isExtended: isExtended))
        }
    }

    private func updatePartyMember(name: String, ip: String, isManual: Bool = false) {
        if let idx = partyMembers.firstIndex(where: { $0.ip == ip }) {
            partyMembers[idx].lastSeen = Date()
            if isManual {
                partyMembers[idx].isManual = true
            }
        } else {
            partyMembers.append(PartyMember(name: name, ip: ip, isManual: isManual))
        }
    }

    public func addManualPeer(ip: String) {
        let trimmed = ip.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        peersLock.lock()
        partyPeerIps.insert(trimmed)
        peersLock.unlock()
        updatePartyMember(name: "Peer (\(trimmed))", ip: trimmed, isManual: true)
    }

    public func kickMember(ip: String) {
        peersLock.lock()
        partyPeerIps.remove(ip)
        peersLock.unlock()
        partyMembers.removeAll { $0.ip == ip }
        sendControlMessage(["type": "PARTY_KICK", "target_ip": ip], toIp: ip)
    }

    // MARK: - Party Mode Lifecycle & QR Code URIs
    public func hostParty() {
        partyScreen = "HOST"
        isPartyHost = false
        isPartyHostBroadcasting = false
        isPartyJoined = false
        isPartyExtending = false
        updateEffectiveEQ()
        partyMembers.removeAll()
        peersLock.lock()
        partyPeerIps.removeAll()
        peersLock.unlock()
    }

    public func startPartyHostBroadcast() {
        isPartyHost = true
        isPartyHostBroadcasting = true
        syncRelayFlags()
        if partyBroadcastInternal {
            stateLock.lock()
            atomicServeTargetIp = "0.0.0.0"
            stateLock.unlock()
            startServingInternalAudio(targetIp: "0.0.0.0")
        } else {
            atomicAllowedSenderIp = ""
            startSpeakerPlayer()
        }
        broadcastBeacon()
    }

    public func stopPartyHostBroadcast() {
        isPartyHost = false
        isPartyHostBroadcasting = false
        syncRelayFlags()
        atomicAllowedSenderIp = selectedServerIp ?? ""
        sendPartyHostStopAnnouncement()
        if partyBroadcastInternal {
            stopServingInternalAudio()
        } else {
            stopSpeakerPlayer()
        }
    }

    public func sendPartyHostStopAnnouncement() {
        let stopBeacon: [String: Any] = [
            "type": "BEACON",
            "app": "AirSpeaker",
            "version": 1,
            "ips": AirSpeakerEngine.getLocalIpv4Addresses(),
            "audio_port": 5004,
            "device": self.deviceName,
            "party_join": false,
            "party_leave": true,
            "is_party_host": false,
            "is_extended_host": false,
            "serving": self.isInternalAudioServing,
            "playing": false,
            "platform": "ios"
        ]
        broadcastControlMessage(stopBeacon)
    }

    public func joinParty(hostIp: String, port: Int = 5004) {
        let (ip, p) = AirSpeakerEngine.parseHostIpFromUri(hostIp)
        let actualIp = ip.isEmpty ? hostIp : ip
        let actualPort = p > 0 ? p : port

        partyScreen = "JOIN"
        isPartyHost = false
        isPartyHostBroadcasting = false
        isPartyJoined = true
        currentPartyHostIp = actualIp
        updateServerIp(actualIp)
        atomicAllowedSenderIp = actualIp
        updateEffectiveEQ()

        startSpeakerPlayer(port: actualPort, manualHost: actualIp)
        sendPartyJoinAnnouncement(hostIp: actualIp)
        startPartyKeepAliveTimer()
    }

    public func toggleExtendParty() {
        isPartyExtending.toggle()
        if isPartyExtending {
            socketLock.lock()
            if relayTxSocket < 0 {
                relayTxSocket = socket(AF_INET, SOCK_DGRAM, 0)
                var broadcast: Int32 = 1
                setsockopt(relayTxSocket, SOL_SOCKET, SO_BROADCAST, &broadcast, socklen_t(MemoryLayout<Int32>.size))
            }
            socketLock.unlock()
            statusMessage = "Extending Party (Daisy-chain repeater active)"
        } else {
            socketLock.lock()
            closeSocket(&relayTxSocket)
            socketLock.unlock()
            statusMessage = "Party extension stopped"
        }
        broadcastBeacon()
    }

    public func leaveParty() {
        if isPartyHostBroadcasting {
            stopPartyHostBroadcast()
        }
        if isPartyJoined && !currentPartyHostIp.isEmpty {
            sendControlMessage([
                "type": "BEACON",
                "app": "AirSpeaker",
                "version": 1,
                "device": deviceName,
                "party_join": false,
                "party_leave": true,
                "party_host_ip": currentPartyHostIp,
                "is_party_host": false,
                "is_extended_host": false,
                "audio_port": 5004
            ], toIp: currentPartyHostIp)
        }
        broadcastBeacon(explicitLeave: true)
        stopPartyKeepAliveTimer()
        stopSpeakerPlayer()
        socketLock.lock()
        closeSocket(&relayTxSocket)
        socketLock.unlock()
        partyScreen = "CHOOSER"
        isPartyHost = false
        isPartyHostBroadcasting = false
        isPartyJoined = false
        isPartyExtending = false
        currentPartyHostIp = ""
        atomicAllowedSenderIp = selectedServerIp ?? ""
        updateEffectiveEQ()
        partyMembers.removeAll()
        peersLock.lock()
        partyPeerIps.removeAll()
        peersLock.unlock()
    }

    // MARK: - QR URI Generator & Parser
    public func makePartyQrUri(isExtended: Bool) -> String {
        let baseName = isExtended ? "\(deviceName) (Extended)" : deviceName
        let encodedName = baseName.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "Phone"
        return "airspeaker://join?host=\(localIpAddress)&port=5004&name=\(encodedName)"
    }

    public static func parseHostIpFromUri(_ raw: String) -> (String, Int) {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)

        // 1. airspeaker://join?host=... or http://...
        if trimmed.hasPrefix("airspeaker://") || trimmed.hasPrefix("http://") || trimmed.hasPrefix("https://") {
            if let components = URLComponents(string: trimmed) {
                let hostParam = components.queryItems?.first(where: { $0.name == "host" })?.value
                let portParam = components.queryItems?.first(where: { $0.name == "port" })?.value
                let host = hostParam ?? components.host ?? ""
                let port = Int(portParam ?? "") ?? (components.port ?? 5004)
                if !host.isEmpty {
                    return (host, port)
                }
            }
        }

        // 2. AIRSPEAKER_PARTY:<ip>[:port]
        if trimmed.hasPrefix("AIRSPEAKER_PARTY:") {
            let after = String(trimmed.dropFirst("AIRSPEAKER_PARTY:".count))
            let parts = after.split(separator: ":")
            let host = String(parts[0])
            let port = parts.count > 1 ? (Int(parts[1]) ?? 5004) : 5004
            return (host, port)
        }

        // 3. Raw host:port or host
        let parts = trimmed.split(separator: ":")
        if !parts.isEmpty {
            let host = String(parts[0])
            let port = parts.count > 1 ? (Int(parts[1]) ?? 5004) : 5004
            return (host, port)
        }

        return (trimmed, 5004)
    }

    // MARK: - Periodic Beacons & Stats
    private func startBeaconTimer() {
        DispatchQueue.main.async {
            self.beaconTimer?.invalidate()
            self.beaconTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
                guard let self = self else { return }
                self.broadcastBeacon()
                self.reconcileServerSelection()
                let now = Date()
                self.discoveredPartyHosts.removeAll { now.timeIntervalSince($0.lastSeen) > 6.0 }
                self.partyMembers.removeAll { member in
                    if !member.isManual && now.timeIntervalSince(member.lastSeen) > 10.0 {
                        self.peersLock.lock()
                        self.partyPeerIps.remove(member.ip)
                        self.peersLock.unlock()
                        return true
                    }
                    return false
                }
            }
        }
    }

    public func broadcastBeacon(explicitLeave: Bool = false) {
        let isHostActive = self.isPartyHost && self.isPartyHostBroadcasting && !self.isPartyExtending
        let isExtActive = self.isPartyExtending && self.isPartyJoined
        let localIps = AirSpeakerEngine.getLocalIpv4Addresses()
        let preferredIp = AirSpeakerEngine.getPreferredHostIp()
        DispatchQueue.main.async {
            if self.currentLocalIp != preferredIp {
                self.currentLocalIp = preferredIp
            }
        }
        var beacon: [String: Any] = [
            "type": "BEACON",
            "app": "AirSpeaker",
            "version": 1,
            "ips": localIps,
            "audio_port": Int(self.localListenPort),
            "device": self.deviceName,
            "party_join": self.isPartyJoined && !explicitLeave,
            "is_party_host": isHostActive,
            "is_extended_host": isExtActive,
            "serving": self.isInternalAudioServing && !isHostActive && !isExtActive,
            "playing": self.isAudioPlaying,
            "platform": "ios",
            "force_pcm": self.isAudioPlaying && self.receivedOpusPacket
        ]
        if !self.isPartyJoined && !isHostActive && !explicitLeave {
            if let sel = self.selectedServerIp, !sel.isEmpty {
                beacon["target_server_ip"] = sel
            }
        }
        if self.isPartyJoined && !explicitLeave && !self.currentPartyHostIp.isEmpty {
            beacon["party_host_ip"] = self.currentPartyHostIp
        }
        if explicitLeave {
            beacon["party_leave"] = true
        }
        broadcastControlMessage(beacon)
    }

    private func sendPartyJoinAnnouncement(hostIp: String) {
        let joinBeacon: [String: Any] = [
            "type": "BEACON",
            "app": "AirSpeaker",
            "version": 1,
            "device": self.deviceName,
            "party_join": true,
            "party_host_ip": hostIp,
            "is_party_host": false,
            "is_extended_host": self.isPartyExtending,
            "audio_port": Int(self.localListenPort)
        ]
        sendControlMessage(joinBeacon, toIp: hostIp)
    }

    private func startPartyKeepAliveTimer() {
        DispatchQueue.main.async {
            self.partyKeepAliveTimer?.invalidate()
            self.partyKeepAliveTimer = Timer.scheduledTimer(withTimeInterval: 3.0, repeats: true) { [weak self] _ in
                guard let self = self, self.isPartyJoined, !self.currentPartyHostIp.isEmpty else { return }
                self.sendPartyJoinAnnouncement(hostIp: self.currentPartyHostIp)
            }
        }
    }

    private func stopPartyKeepAliveTimer() {
        DispatchQueue.main.async {
            self.partyKeepAliveTimer?.invalidate()
            self.partyKeepAliveTimer = nil
        }
    }

    private func startStatsTimer() {
        DispatchQueue.main.async {
            self.statsTimer?.invalidate()
            self.statsTimer = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: true) { [weak self] _ in
                guard let self = self else { return }
                self.stateLock.lock()
                let curRx = self.packetsReceived
                let curLost = self.packetsLost
                let curServeTx = self.servePacketsSent
                self.stateLock.unlock()

                let total = curRx + curLost
                self.packetLossPercent = total > 0 ? (Double(curLost) / Double(total)) * 100.0 : 0.0
                self.stateLock.lock()
                let curFrameDurMs = self.atomicFrameDurationMs
                self.stateLock.unlock()
                let queueBufMs = Double(self.audioBufferQueueCount.value) * curFrameDurMs
                let curBufMs: Double
                if queueBufMs > 0 {
                    curBufMs = queueBufMs
                } else if self.isInternalAudioServing && self.serveTxPps > 0 {
                    curBufMs = Double(self.bufferTargetMs) + Double(self.servePeakLevel * 5.0)
                } else {
                    curBufMs = 0.0
                }
                self.latencyMs = curBufMs

                self.delayHistory.append(curBufMs)
                if self.delayHistory.count > 60 {
                    self.delayHistory.removeFirst(self.delayHistory.count - 60)
                }

                let now = Date()
                let dt = max(0.001, now.timeIntervalSince(self.lastStatsCalcTime))
                self.lastStatsCalcTime = now
                let rxDelta = curRx >= self.lastRxPpsCount ? Double(curRx - self.lastRxPpsCount) : 0.0
                self.rxPps = Int(round(rxDelta / dt))
                self.lastRxPpsCount = curRx

                let serveDelta = curServeTx >= self.lastServePacketsCount ? Double(curServeTx - self.lastServePacketsCount) : 0.0
                self.serveTxPps = Int(round(serveDelta / dt))
                self.lastServePacketsCount = curServeTx

                self.packetsLostCount = curLost

                // Sync atomic underruns to published property
                self.underrunCount = self.atomicUnderruns.value
                self.reconcileServerSelection()

                let statsTarget = self.isPartyJoined ? self.currentPartyHostIp : (self.selectedServerIp ?? "")
                if !statsTarget.isEmpty && !AirSpeakerEngine.getLocalIpv4Addresses().contains(statsTarget) {
                    var stats: [String: Any] = [
                        "type": "STATS",
                        "buffer_ms": curBufMs,
                        "target_ms": Double(self.bufferTargetMs),
                        "underruns": self.underrunCount,
                        "lost_packets": curLost,
                        "packet_loss_pct": self.packetLossPercent,
                        "late_packets": 0,
                        "auto_mode": (self.bufferMode == "AUTO"),
                        "rx_pps": self.rxPps,
                        "active_codec": 0,
                        "codec": "PCM16",
                        "device": self.deviceName,
                        "serving": self.isInternalAudioServing,
                        "playing": self.isAudioPlaying,
                        "serve_pps": self.serveTxPps,
                        "platform": "ios",
                        "force_pcm": true
                    ]
                    if !self.isPartyJoined, let sel = self.selectedServerIp, !sel.isEmpty {
                        stats["target_server_ip"] = sel
                    }
                    self.sendControlMessage(stats, toIp: statsTarget)
                }
            }
        }
    }

    private func stopStatsTimer() {
        DispatchQueue.main.async {
            self.statsTimer?.invalidate()
            self.statsTimer = nil
        }
    }

    // MARK: - Control Message Sending
    public func broadcastControlMessage(_ dict: [String: Any]) {
        sendControlMessage(dict, toIp: "255.255.255.255")

        if let sel = selectedServerIp, !sel.isEmpty {
            sendControlMessage(dict, toIp: sel)
        }
        if !connectedServerIp.isEmpty && connectedServerIp != selectedServerIp {
            sendControlMessage(dict, toIp: connectedServerIp)
        }
        if !currentPartyHostIp.isEmpty {
            sendControlMessage(dict, toIp: currentPartyHostIp)
        }

        let localIp = localIpAddress
        let parts = localIp.split(separator: ".")
        if parts.count == 4 && parts[0] != "127" {
            let subnetBcast = "\(parts[0]).\(parts[1]).\(parts[2]).255"
            sendControlMessage(dict, toIp: subnetBcast)
            let gatewayIp = "\(parts[0]).\(parts[1]).\(parts[2]).1"
            sendControlMessage(dict, toIp: gatewayIp)
        }
    }

    public func sendControlMessage(_ dict: [String: Any], toIp: String) {
        guard let data = try? JSONSerialization.data(withJSONObject: dict) else { return }

        var dest = sockaddr_in()
        dest.sin_family = sa_family_t(AF_INET)
        dest.sin_port = in_port_t(5005).bigEndian
        guard inet_pton(AF_INET, toIp, &dest.sin_addr) == 1 else { return }

        controlSocketLock.lock()
        defer { controlSocketLock.unlock() }
        guard controlSocket >= 0 else { return }

        data.withUnsafeBytes { ptr in
            withUnsafePointer(to: &dest) { addrPtr in
                _ = addrPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                    sendto(self.controlSocket, ptr.baseAddress, ptr.count, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
                }
            }
        }
    }

    private func closeSocket(_ sock: inout Int32) {
        if sock >= 0 {
            shutdown(sock, SHUT_RDWR)
            close(sock)
            sock = -1
        }
    }

    public func stopAll() {
        stopSpeakerPlayer()
        stopServingInternalAudio()
        stopPartyKeepAliveTimer()
        beaconTimer?.invalidate()
        beaconTimer = nil
        socketLock.lock()
        closeSocket(&relayTxSocket)
        closeSocket(&serveTxSocket)
        socketLock.unlock()
        isRunningControl = false
        controlSocketLock.lock()
        closeSocket(&controlSocket)
        controlSocketLock.unlock()
    }

    // MARK: - Adapter Enumeration
    public func refreshAdapterIps() {
        var lines: [String] = []
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddr) == 0, let firstAddr = ifaddr else {
            availableIpListText = "en0        : 127.0.0.1"
            return
        }

        for ptr in sequence(first: firstAddr, next: { $0.pointee.ifa_next }) {
            let interface = ptr.pointee
            if interface.ifa_addr.pointee.sa_family == UInt8(AF_INET) {
                let name = String(cString: interface.ifa_name)
                if name.hasPrefix("lo") { continue }
                var hostname = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                getnameinfo(interface.ifa_addr, socklen_t(interface.ifa_addr.pointee.sa_len),
                            &hostname, socklen_t(hostname.count),
                            nil, socklen_t(0), NI_NUMERICHOST)
                let ip = String(cString: hostname)
                if ip != "127.0.0.1" {
                    let paddedName = name.padding(toLength: 10, withPad: " ", startingAt: 0)
                    lines.append("\(paddedName): \(ip)")
                }
            }
        }
        freeifaddrs(ifaddr)
        if lines.isEmpty {
            lines.append("en0        : 127.0.0.1")
        }
        availableIpListText = lines.joined(separator: "\n")
        let preferredIp = AirSpeakerEngine.getPreferredHostIp()
        if self.currentLocalIp != preferredIp {
            self.currentLocalIp = preferredIp
        }
    }

    // MARK: - Hotspot-First Local IPv4 Address Discovery
    public static func getLocalIpv4Addresses() -> [String] {
        var ips: [String] = []
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddr) == 0, let firstAddr = ifaddr else { return ["127.0.0.1"] }

        for ptr in sequence(first: firstAddr, next: { $0.pointee.ifa_next }) {
            let interface = ptr.pointee
            if interface.ifa_addr.pointee.sa_family == UInt8(AF_INET) {
                let name = String(cString: interface.ifa_name)
                if name.hasPrefix("lo") || name.hasPrefix("pdp_ip") || name.hasPrefix("utun") || name.hasPrefix("llw") || name.hasPrefix("awdl") {
                    continue
                }
                var hostname = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                getnameinfo(interface.ifa_addr, socklen_t(interface.ifa_addr.pointee.sa_len),
                            &hostname, socklen_t(hostname.count),
                            nil, socklen_t(0), NI_NUMERICHOST)
                let ip = String(cString: hostname)
                if !ips.contains(ip) && ip != "127.0.0.1" {
                    ips.append(ip)
                }
            }
        }
        freeifaddrs(ifaddr)
        return ips.isEmpty ? ["127.0.0.1"] : ips
    }

    public static func getPreferredHostIp() -> String {
        let allIps = getLocalIpv4Addresses()
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddr) == 0, let firstAddr = ifaddr else { return allIps.first ?? "127.0.0.1" }

        var bridgeIp: String?
        var wifiIp: String?

        for ptr in sequence(first: firstAddr, next: { $0.pointee.ifa_next }) {
            let interface = ptr.pointee
            if interface.ifa_addr.pointee.sa_family == UInt8(AF_INET) {
                let name = String(cString: interface.ifa_name)
                var hostname = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                getnameinfo(interface.ifa_addr, socklen_t(interface.ifa_addr.pointee.sa_len),
                            &hostname, socklen_t(hostname.count),
                            nil, socklen_t(0), NI_NUMERICHOST)
                let ip = String(cString: hostname)
                if ip == "127.0.0.1" { continue }

                // Check iPhone Personal Hotspot interfaces (bridge100 / ap1) first!
                if name.hasPrefix("bridge") || name.hasPrefix("ap") {
                    bridgeIp = ip
                } else if name.hasPrefix("en0") || name.hasPrefix("en1") {
                    if wifiIp == nil { wifiIp = ip }
                }
            }
        }
        freeifaddrs(ifaddr)
        return bridgeIp ?? wifiIp ?? allIps.first ?? "127.0.0.1"
    }

    // MARK: - Automatic GitHub Update Checker
    public func dismissUpdateBanner(skip: Bool = false) {
        if skip && !updateId.isEmpty {
            UserDefaults.standard.set(updateId, forKey: "skipped_update_id")
        }
        showUpdateBanner = false
    }

    public func checkForUpdates(manual: Bool = false) {
        if manual {
            updateStatusMessage = "Checking for updates..."
        }
        let localVersion = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "1.6.5"
        let localBuildSha = (Bundle.main.infoDictionary?["AirSpeakerBuildSHA"] as? String ?? "dev").trimmingCharacters(in: .whitespacesAndNewlines)

        let processReleaseJson: ([String: Any]) -> Void = { [weak self] json in
            guard let self = self,
                  let tagName = json["tag_name"] as? String else {
                if manual {
                    DispatchQueue.main.async {
                        self?.updateStatusMessage = "Could not check for updates (offline)."
                    }
                }
                return
            }

            let body = json["body"] as? String ?? ""
            let htmlUrl = json["html_url"] as? String ?? "https://github.com/HSAdib/AirSpeaker/releases/latest"

            // Extract remote build sha: <!-- build: a1b2c3d -->
            var remoteSha: String? = nil
            if let regex = try? NSRegularExpression(pattern: "<!--\\s*build:\\s*([a-fA-F0-9]+)\\s*-->", options: .caseInsensitive),
               let match = regex.firstMatch(in: body, options: [], range: NSRange(location: 0, length: body.utf16.count)),
               let range = Range(match.range(at: 1), in: body) {
                remoteSha = String(body[range]).trimmingCharacters(in: .whitespacesAndNewlines)
            }

            // Exact build SHA short-circuit
            if let rSha = remoteSha, localBuildSha != "dev",
               String(rSha.prefix(7)).lowercased() == String(localBuildSha.prefix(7)).lowercased() {
                if manual {
                    DispatchQueue.main.async {
                        self.updateStatusMessage = "AirSpeaker v\(localVersion) is up to date."
                    }
                }
                return
            }

            func parseSemver(_ v: String) -> (Int, Int, Int) {
                let cleaned = v.trimmingCharacters(in: CharacterSet(charactersIn: "vV \t\r\n"))
                let parts = cleaned.components(separatedBy: ".")
                let n0 = parts.count > 0 ? Int(parts[0].filter { $0.isNumber }) ?? 0 : 0
                let n1 = parts.count > 1 ? Int(parts[1].filter { $0.isNumber }) ?? 0 : 0
                let n2 = parts.count > 2 ? Int(parts[2].filter { $0.isNumber }) ?? 0 : 0
                return (n0, n1, n2)
            }

            let remoteSem = parseSemver(tagName)
            let localSem = parseSemver(localVersion)

            var isNewerSemver = false
            if remoteSem.0 > localSem.0 { isNewerSemver = true }
            else if remoteSem.0 == localSem.0 && remoteSem.1 > localSem.1 { isNewerSemver = true }
            else if remoteSem.0 == localSem.0 && remoteSem.1 == localSem.1 && remoteSem.2 > localSem.2 { isNewerSemver = true }

            var isNewerRebuild = false
            if remoteSem.0 == localSem.0 && remoteSem.1 == localSem.1 && remoteSem.2 == localSem.2 {
                if let rSha = remoteSha, localBuildSha != "dev",
                   String(rSha.prefix(7)).lowercased() != String(localBuildSha.prefix(7)).lowercased() {
                    isNewerRebuild = true
                }
            }

            guard isNewerSemver || isNewerRebuild else {
                if manual {
                    DispatchQueue.main.async {
                        self.updateStatusMessage = "AirSpeaker v\(localVersion) is up to date."
                    }
                }
                return
            }

            let newUpdateId = remoteSha != nil ? "\(tagName)_\(remoteSha!)" : tagName
            let skippedId = UserDefaults.standard.string(forKey: "skipped_update_id") ?? ""
            if !manual && skippedId == newUpdateId {
                return
            }

            var downloadUrl = htmlUrl
            var assetName = "AirSpeaker-\(tagName).ipa"
            if let assets = json["assets"] as? [[String: Any]] {
                for asset in assets {
                    let name = asset["name"] as? String ?? ""
                    if name.hasSuffix(".ipa") || name.contains("iOS") {
                        if let browserUrl = asset["browser_download_url"] as? String {
                            downloadUrl = browserUrl
                            assetName = name
                            break
                        }
                    }
                }
            }

            let displayVersion = (isNewerRebuild && remoteSha != nil) ? "\(tagName) (\(String(remoteSha!.prefix(7))))" : tagName

            DispatchQueue.main.async {
                self.updateId = newUpdateId
                self.updateAvailableVersion = displayVersion
                self.updateDownloadUrl = downloadUrl
                self.updateAssetName = assetName
                self.showUpdateBanner = true
                self.updateStatusMessage = "Update available: \(displayVersion)"
            }
        }

        let runWebFallback: (String?) -> Void = { [weak self] fallbackErrMsg in
            guard let self = self,
                  let webUrl = URL(string: "https://github.com/HSAdib/AirSpeaker/releases/latest") else {
                if manual, let msg = fallbackErrMsg {
                    DispatchQueue.main.async { self?.updateStatusMessage = msg }
                }
                return
            }
            var webReq = URLRequest(url: webUrl)
            webReq.timeoutInterval = 6.0
            webReq.setValue("AirSpeaker-iOS/\(localVersion)", forHTTPHeaderField: "User-Agent")
            URLSession.shared.dataTask(with: webReq) { _, webResp, webErr in
                guard webErr == nil,
                      let finalUrl = webResp?.url?.absoluteString,
                      let tagRange = finalUrl.range(of: "/releases/tag/") else {
                    if manual, let msg = fallbackErrMsg {
                        DispatchQueue.main.async { self.updateStatusMessage = msg }
                    }
                    return
                }
                let rawTag = String(finalUrl[tagRange.upperBound...])
                    .components(separatedBy: CharacterSet(charactersIn: "?#"))
                    .first ?? ""
                let tagName = rawTag.removingPercentEncoding ?? rawTag
                guard !tagName.isEmpty else {
                    if manual, let msg = fallbackErrMsg {
                        DispatchQueue.main.async { self.updateStatusMessage = msg }
                    }
                    return
                }
                let ipaUrl = "https://github.com/HSAdib/AirSpeaker/releases/download/\(tagName)/AirSpeaker-iOS.ipa"
                let htmlUrl = "https://github.com/HSAdib/AirSpeaker/releases/tag/\(tagName)"
                processReleaseJson([
                    "tag_name": tagName,
                    "html_url": htmlUrl,
                    "body": "",
                    "assets": [["name": "AirSpeaker-iOS.ipa", "browser_download_url": ipaUrl]]
                ])
            }.resume()
        }

        guard let url = URL(string: "https://api.github.com/repos/HSAdib/AirSpeaker/releases/latest") else { return }
        var request = URLRequest(url: url)
        request.timeoutInterval = 6.0
        request.setValue("AirSpeaker-iOS/\(localVersion)", forHTTPHeaderField: "User-Agent")
        request.setValue("application/vnd.github.v3+json", forHTTPHeaderField: "Accept")

        URLSession.shared.dataTask(with: request) { data, response, error in
            if let httpResp = response as? HTTPURLResponse, httpResp.statusCode != 200 {
                let msg: String
                if httpResp.statusCode == 404 {
                    msg = "No published release found yet on GitHub."
                } else if httpResp.statusCode == 403 {
                    msg = "GitHub API rate limit exceeded — try again in a few minutes."
                } else {
                    msg = "Update check failed (HTTP \(httpResp.statusCode))."
                }
                runWebFallback(msg)
                return
            }
            guard let data = data, error == nil,
                  let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                runWebFallback("Could not check for updates (offline).")
                return
            }
            processReleaseJson(json)
        }.resume()
    }

    public func startUpdateDownload() {
        guard !updateDownloadUrl.isEmpty, let url = URL(string: updateDownloadUrl) else { return }
        isDownloadingUpdate = true
        updateDownloadProgress = 0.0
        updateDownloadDetailText = "Starting download..."
        downloadedUpdateFileUrl = nil
        updateDownloadLastTime = CACurrentMediaTime()
        updateDownloadLastBytes = 0
        updateDownloadEmaSpeed = 0

        let config = URLSessionConfiguration.default
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 600
        config.waitsForConnectivity = true
        config.httpMaximumConnectionsPerHost = 6
        let session = URLSession(configuration: config, delegate: self, delegateQueue: nil)
        self.updateDownloadSession = session
        let task = session.downloadTask(with: url)
        self.updateDownloadTask = task
        task.resume()
    }

    @discardableResult
    public func openDownloadsInFilesApp() -> Bool {
        let fileManager = FileManager.default
        let docs = fileManager.urls(for: .documentDirectory, in: .userDomainMask).first!
        let targetDir = docs
            .appendingPathComponent("Downloads", isDirectory: true)
            .appendingPathComponent("AirSpeaker", isDirectory: true)
        try? fileManager.createDirectory(at: targetDir, withIntermediateDirectories: true, attributes: nil)
        if var comps = URLComponents(url: targetDir, resolvingAgainstBaseURL: false) {
            comps.scheme = "shareddocuments"
            if let sharedUrl = comps.url, UIApplication.shared.canOpenURL(sharedUrl) {
                UIApplication.shared.open(sharedUrl, options: [:], completionHandler: nil)
                return true
            }
        }
        return false
    }

    public func cancelUpdateDownload() {
        updateDownloadTask?.cancel()
        updateDownloadTask = nil
        updateDownloadSession?.invalidateAndCancel()
        updateDownloadSession = nil
        isDownloadingUpdate = false
        updateDownloadDetailText = "Download cancelled."
    }
}




// MARK: - URLSessionDownloadDelegate
extension AirSpeakerEngine: URLSessionDownloadDelegate {
    public func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didWriteData bytesWritten: Int64, totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        let now = CACurrentMediaTime()
        let dt = now - updateDownloadLastTime
        if dt >= 0.10 || updateDownloadLastTime == 0 || (totalBytesExpectedToWrite > 0 && totalBytesWritten >= totalBytesExpectedToWrite) {
            let instSpeed = dt > 0 ? Double(totalBytesWritten - updateDownloadLastBytes) / dt : 0
            updateDownloadEmaSpeed = updateDownloadEmaSpeed <= 0 ? instSpeed : (0.7 * updateDownloadEmaSpeed + 0.3 * instSpeed)
            updateDownloadLastTime = now
            updateDownloadLastBytes = totalBytesWritten

            let pct = totalBytesExpectedToWrite > 0 ? Double(totalBytesWritten) / Double(totalBytesExpectedToWrite) : 0
            let mbWritten = Double(totalBytesWritten) / (1024.0 * 1024.0)
            let mbTotal = totalBytesExpectedToWrite > 0 ? Double(totalBytesExpectedToWrite) / (1024.0 * 1024.0) : 0
            let speedMb = updateDownloadEmaSpeed / (1024.0 * 1024.0)

            let speedStr = speedMb >= 0.1 ? String(format: "%.1f MB/s", speedMb) : String(format: "%.0f KB/s", updateDownloadEmaSpeed / 1024.0)
            let detail = totalBytesExpectedToWrite > 0
                ? String(format: "%.1f MB / %.1f MB (%d%%) • %@", mbWritten, mbTotal, Int(pct * 100), speedStr)
                : String(format: "%.1f MB • %@", mbWritten, speedStr)

            DispatchQueue.main.async {
                self.updateDownloadProgress = pct
                self.updateDownloadDetailText = detail
            }
        }
    }

    public func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        let fileManager = FileManager.default
        let docs = fileManager.urls(for: .documentDirectory, in: .userDomainMask).first!
        let downloadsDir = docs
            .appendingPathComponent("Downloads", isDirectory: true)
            .appendingPathComponent("AirSpeaker", isDirectory: true)

        do {
            try fileManager.createDirectory(at: downloadsDir, withIntermediateDirectories: true, attributes: nil)
            let destUrl = downloadsDir.appendingPathComponent(self.updateAssetName)
            if fileManager.fileExists(atPath: destUrl.path) {
                try fileManager.removeItem(at: destUrl)
            }
            try fileManager.moveItem(at: location, to: destUrl)

            DispatchQueue.main.async {
                self.isDownloadingUpdate = false
                self.updateDownloadProgress = 1.0
                self.downloadedUpdateFileUrl = destUrl
                self.updateDownloadDetailText = "✔ Saved to Downloads/AirSpeaker"
                self.updateStatusMessage = "Saved to Files → AirSpeaker → Downloads/AirSpeaker/\(self.updateAssetName)"
            }
        } catch {
            DispatchQueue.main.async {
                self.isDownloadingUpdate = false
                self.updateDownloadDetailText = "File error: \(error.localizedDescription)"
                self.updateStatusMessage = "Download move failed: \(error.localizedDescription)"
            }
        }
    }

    public func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if let err = error {
            DispatchQueue.main.async {
                if (err as NSError).code == NSURLErrorCancelled {
                    self.updateDownloadDetailText = "Download cancelled."
                } else {
                    self.updateDownloadDetailText = "Download failed: \(err.localizedDescription)"
                    self.updateStatusMessage = "Download failed: \(err.localizedDescription)"
                }
                self.isDownloadingUpdate = false
            }
        }
    }
}
