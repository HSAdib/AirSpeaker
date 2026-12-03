//
//  ContentView.swift
//  AirSpeaker
//
//  Unified Dark Studio SwiftUI Interface for iOS.
//

import AVKit
import SwiftUI
import UIKit

struct AudioRoutePickerView: UIViewRepresentable {
    func makeUIView(context: Context) -> AVRoutePickerView {
        let picker = AVRoutePickerView()
        picker.activeTintColor = UIColor(red: 0.239, green: 0.839, blue: 0.549, alpha: 1.0)
        picker.tintColor = UIColor(red: 0.357, green: 0.612, blue: 0.965, alpha: 1.0)
        picker.prioritizesVideoDevices = false
        return picker
    }
    func updateUIView(_ uiView: AVRoutePickerView, context: Context) {}
}

struct DocumentExportPicker: UIViewControllerRepresentable {
    let url: URL

    func makeUIViewController(context: Context) -> UIDocumentPickerViewController {
        let picker = UIDocumentPickerViewController(forExporting: [url], asCopy: true)
        return picker
    }

    func updateUIViewController(_ uiViewController: UIDocumentPickerViewController, context: Context) {}
}

struct ShareSheet: UIViewControllerRepresentable {
    let items: [Any]

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: items, applicationActivities: nil)
    }

    func updateUIViewController(_ uiViewController: UIActivityViewController, context: Context) {}
}


private enum M3 {
    static let bg = Color(red: 0.059, green: 0.075, blue: 0.102)               // #0F131A
    static let surfaceLow = Color(red: 0.078, green: 0.098, blue: 0.133)       // #141922
    static let surface = Color(red: 0.090, green: 0.110, blue: 0.149)          // #171C26
    static let surfaceHigh = Color(red: 0.118, green: 0.145, blue: 0.200)      // #1E2533
    static let outline = Color(red: 0.149, green: 0.184, blue: 0.247)          // #262F3F
    static let primary = Color(red: 0.357, green: 0.612, blue: 0.965)          // #5B9CF6
    static let onPrimary = Color(red: 0.043, green: 0.067, blue: 0.102)        // #0B111A
    static let primaryContainer = Color(red: 0.106, green: 0.200, blue: 0.345) // #1B3358
    static let onPrimaryContainer = Color(red: 0.863, green: 0.918, blue: 1.0) // #DCEAFF
    static let secondaryContainer = Color(red: 0.118, green: 0.145, blue: 0.200)
    static let onSecondaryContainer = Color(red: 0.933, green: 0.949, blue: 0.973)
    static let tertiary = Color(red: 0.239, green: 0.839, blue: 0.549)         // #3DD68C
    static let tertiaryContainer = Color(red: 0.071, green: 0.220, blue: 0.157)// #123828
    static let onTertiaryContainer = Color(red: 0.612, green: 0.941, blue: 0.769)// #9CF0C4
    static let errorRed = Color(red: 0.949, green: 0.427, blue: 0.427)         // #F26D6D
    static let errorContainer = Color(red: 0.243, green: 0.106, blue: 0.125)   // #3E1B20
    static let onErrorContainer = Color(red: 0.949, green: 0.427, blue: 0.427) // #F26D6D
    static let warning = Color(red: 0.961, green: 0.722, blue: 0.286)          // #F5B849
    static let onSurface = Color(red: 0.933, green: 0.949, blue: 0.973)        // #EEF2F8
    static let onSurfaceVariant = Color(red: 0.557, green: 0.608, blue: 0.690) // #8E9BB0
}

private struct DarkStudioCard<Content: View>: View {
    let padding: CGFloat
    let content: Content

    init(padding: CGFloat = 14, @ViewBuilder content: () -> Content) {
        self.padding = padding
        self.content = content()
    }

    var body: some View {
        content
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(padding)
            .background(M3.surface)
            .cornerRadius(16)
            .overlay(RoundedRectangle(cornerRadius: 16).stroke(M3.outline, lineWidth: 1))
    }
}

public struct ContentView: View {
    @StateObject private var engine = AirSpeakerEngine.shared
    @State private var showExportPicker = false
    @State private var showInstallShareSheet = false
    @State private var selectedTab: Int = 0
    @State private var showHelpModal: Bool = false

    public var body: some View {
        ZStack {
            M3.bg.ignoresSafeArea()

            VStack(spacing: 0) {
                // Dark Studio Header + Single-Line Connection Status Pill
                HStack(spacing: 10) {
                    Text("AirSpeaker")
                        .font(.system(size: 20, weight: .bold))
                        .foregroundColor(M3.onSurface)

                    Spacer()

                    let isLive = engine.isAudioPlaying || engine.isInternalAudioServing
                    let statusText: String = {
                        if engine.isAudioPlaying && engine.isInternalAudioServing {
                            return "Play Live • Serve Live"
                        } else if engine.isAudioPlaying {
                            return "Play Live (:\(engine.localListenPort))"
                        } else if engine.isInternalAudioServing {
                            return "Serving Audio (:\(engine.targetServerPort))"
                        } else {
                            return "Ready • Port \(engine.localListenPort)"
                        }
                    }()

                    HStack(spacing: 6) {
                        Circle()
                            .fill(isLive ? M3.tertiary : M3.onSurfaceVariant)
                            .frame(width: 7, height: 7)
                        Text(statusText)
                            .font(.system(size: 11, weight: .medium))
                            .foregroundColor(isLive ? M3.onSurface : M3.onSurfaceVariant)
                            .lineLimit(1)
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(M3.surface)
                    .clipShape(Capsule())
                    .overlay(Capsule().stroke(M3.outline, lineWidth: 1))

                    Button(action: {
                        showHelpModal = true
                    }) {
                        Text("?")
                            .font(.system(size: 13, weight: .bold))
                            .foregroundColor(M3.onSurfaceVariant)
                            .frame(width: 32, height: 32)
                            .background(M3.surface)
                            .clipShape(Circle())
                            .overlay(Circle().stroke(M3.outline, lineWidth: 1))
                    }
                }
                .padding(.horizontal, 14)
                .padding(.top, 10)
                .padding(.bottom, 8)

                // Top Update Available Banner
                if engine.showUpdateBanner {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 8) {
                            Text("⬆ Update Available (\(engine.updateAvailableVersion))")
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundColor(Color(red: 0.0, green: 0.95, blue: 0.95))
                            Spacer()
                            if !engine.isDownloadingUpdate && engine.downloadedUpdateFileUrl == nil {
                                Button("Download") {
                                    engine.startUpdateDownload()
                                }
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundColor(M3.tertiary)
                            }
                            Button("Skip") {
                                engine.dismissUpdateBanner(skip: true)
                            }
                            .font(.system(size: 11, weight: .medium))
                            .foregroundColor(M3.onSurfaceVariant)
                        }

                        if engine.isDownloadingUpdate {
                            ProgressView(value: engine.updateDownloadProgress)
                                .progressViewStyle(LinearProgressViewStyle(tint: M3.tertiary))
                            HStack {
                                Text(engine.updateDownloadDetailText)
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundColor(M3.primary)
                                Spacer()
                                Button("Cancel") {
                                    engine.cancelUpdateDownload()
                                }
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundColor(M3.errorRed)
                            }
                        } else if let fileUrl = engine.downloadedUpdateFileUrl {
                            VStack(alignment: .leading, spacing: 6) {
                                Text("✔ Saved to Files → AirSpeaker → Downloads/AirSpeaker/\(engine.updateAssetName)")
                                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                                    .foregroundColor(M3.tertiary)
                                HStack(spacing: 8) {
                                    Button(action: {
                                        showInstallShareSheet = true
                                    }) {
                                        Text("⚡ INSTALL NOW")
                                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                                            .foregroundColor(M3.onTertiaryContainer)
                                            .frame(maxWidth: .infinity, minHeight: 36)
                                            .background(M3.tertiaryContainer)
                                            .cornerRadius(14)
                                    }
                                    .sheet(isPresented: $showInstallShareSheet) {
                                        ShareSheet(items: [fileUrl])
                                    }

                                    Button(action: {
                                        if !engine.openDownloadsInFilesApp() {
                                            showExportPicker = true
                                        }
                                    }) {
                                        Text("📂 SEE IN FILES")
                                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                                            .foregroundColor(M3.onSecondaryContainer)
                                            .frame(maxWidth: .infinity, minHeight: 36)
                                            .background(M3.secondaryContainer)
                                            .cornerRadius(14)
                                    }
                                    .sheet(isPresented: $showExportPicker) {
                                        DocumentExportPicker(url: fileUrl)
                                    }
                                }
                            }
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 6)
                    .background(M3.surface)
                    .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(red: 0.0, green: 0.8, blue: 0.5), lineWidth: 1))
                    .padding(.horizontal, 14)
                    .padding(.bottom, 4)
                }

                // 4-Button Top Outlined Tab Bar: PLAY | SERVE | PARTY | SETTINGS
                HStack(spacing: 4) {
                    StudioTabButton(title: "Play", isSelected: selectedTab == 0) { selectedTab = 0 }
                    StudioTabButton(title: "Serve", isSelected: selectedTab == 1) { selectedTab = 1 }
                    StudioTabButton(title: "Party", isSelected: selectedTab == 2) { selectedTab = 2 }
                    StudioTabButton(title: "Settings", isSelected: selectedTab == 3) { selectedTab = 3 }
                }
                .padding(4)
                .background(M3.surfaceLow)
                .clipShape(Capsule())
                .overlay(Capsule().stroke(M3.outline, lineWidth: 1))
                .padding(.horizontal, 14)
                .padding(.vertical, 8)

                // Tab Content
                Group {
                    switch selectedTab {
                    case 0:
                        PlayerStudioTab(engine: engine)
                    case 1:
                        ServeStudioTab(engine: engine)
                    case 2:
                        PartyStudioTab(engine: engine)
                    default:
                        SettingsStudioTab(engine: engine)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .sheet(isPresented: $showHelpModal) {
            StudioHelpModal(isPresented: $showHelpModal)
        }
        .onAppear {
            engine.checkForUpdates(manual: false)
        }
        .onChange(of: selectedTab) { newTab in
            engine.setPartyJoinScreenActive(newTab == 2 && engine.partyScreen == "JOIN")
        }
        .onChange(of: engine.partyScreen) { newScreen in
            engine.setPartyJoinScreenActive(selectedTab == 2 && newScreen == "JOIN")
        }
    }
}

// MARK: - Segmented Pill Tab Button
struct StudioTabButton: View {
    let title: String
    let isSelected: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12, weight: .semibold))
                .foregroundColor(isSelected ? M3.onPrimary : M3.onSurfaceVariant)
                .frame(maxWidth: .infinity, minHeight: 36)
                .background(isSelected ? M3.primary : Color.clear)
                .clipShape(Capsule())
        }
    }
}

struct StudioEQCornerButton: View {
    let enabled: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(enabled ? "EQ On" : "EQ")
                .font(.system(size: 11, weight: .semibold))
                .foregroundColor(enabled ? M3.onTertiaryContainer : M3.onSecondaryContainer)
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(enabled ? M3.tertiaryContainer : M3.secondaryContainer)
                .clipShape(Capsule())
        }
    }
}

// MARK: - Tab 1: PLAYER STUDIO TAB
struct PlayerStudioTab: View {
    @ObservedObject var engine: AirSpeakerEngine
    @State private var pcIpInput: String = ""
    @State private var pcPortInput: String = ""
    @State private var showEQSheet: Bool = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                // Connections Card
                DarkStudioCard(padding: 14) {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack(alignment: .top) {
                            VStack(alignment: .leading, spacing: 4) {
                                let isConn = (engine.selectedServerIp != nil && !engine.selectedServerIp!.isEmpty)
                                let hostDisplay = isConn ? "\(engine.connectedServerName) (\(engine.selectedServerIp!):\(engine.targetServerPort))" : "Not connected — select a sender"
                                Text(isConn ? "Connected: \(hostDisplay)" : hostDisplay)
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundColor(isConn ? M3.onSurface : M3.onSurfaceVariant)

                                HStack(spacing: 8) {
                                    Text("This iPhone: \(engine.currentLocalIp):\(engine.localListenPort)")
                                        .font(.system(size: 11, design: .monospaced))
                                        .foregroundColor(M3.onSurfaceVariant)

                                    Button(action: {
                                        UIPasteboard.general.string = "\(engine.currentLocalIp):\(engine.localListenPort)"
                                    }) {
                                        Text("Copy IP")
                                            .font(.system(size: 10, weight: .semibold))
                                            .foregroundColor(M3.primary)
                                            .padding(.horizontal, 8)
                                            .padding(.vertical, 3)
                                            .background(M3.surfaceHigh)
                                            .cornerRadius(8)
                                    }
                                }
                            }
                            Spacer()
                            StudioEQCornerButton(enabled: engine.playEQ.enabled) {
                                showEQSheet = true
                            }
                            .sheet(isPresented: $showEQSheet) {
                                StudioEqualizerSheetView(title: "Play Equalizer", config: $engine.playEQ, engine: engine)
                            }
                        }

                        // Target PC IP Row
                        HStack(spacing: 8) {
                            TextField(engine.connectedServerIp.isEmpty ? "Direct sender IP (optional)" : engine.connectedServerIp, text: $pcIpInput)
                                .font(.system(size: 12, design: .monospaced))
                                .padding(.horizontal, 10)
                                .padding(.vertical, 8)
                                .background(M3.surfaceHigh)
                                .foregroundColor(M3.onSurface)
                                .cornerRadius(10)
                                .overlay(RoundedRectangle(cornerRadius: 10).stroke(M3.outline, lineWidth: 1))

                            TextField("\(engine.targetServerPort)", text: $pcPortInput)
                                .font(.system(size: 12, design: .monospaced))
                                .keyboardType(.numberPad)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 8)
                                .frame(width: 64)
                                .background(M3.surfaceHigh)
                                .foregroundColor(M3.onSurface)
                                .cornerRadius(10)
                                .overlay(RoundedRectangle(cornerRadius: 10).stroke(M3.outline, lineWidth: 1))

                            Button(action: {
                                let trimmed = pcIpInput.trimmingCharacters(in: .whitespacesAndNewlines)
                                if let portVal = UInt16(pcPortInput.trimmingCharacters(in: .whitespacesAndNewlines)), portVal >= 1024 {
                                    pcPortInput = "\(portVal)"
                                    engine.applyTargetServerPort(portVal)
                                } else if !pcPortInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                    pcPortInput = "\(engine.targetServerPort)"
                                }
                                if !trimmed.isEmpty {
                                    engine.selectServer(ip: trimmed, manual: true)
                                } else {
                                    engine.clearSelectedServer()
                                }
                            }) {
                                Text("Connect")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundColor(M3.onPrimaryContainer)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 8)
                                    .background(M3.primaryContainer)
                                    .cornerRadius(10)
                            }
                        }
                    }
                }

                // Multi-User Discovered Server Picker Card
                ServerPickerCardView(engine: engine)

                // Main Action Button
                Button(action: {
                    if engine.isAudioPlaying {
                        if engine.isPartyJoined {
                            engine.leaveParty()
                        } else {
                            engine.stopSpeakerPlayer()
                        }
                    } else {
                        let manual = pcIpInput.trimmingCharacters(in: .whitespacesAndNewlines)
                        engine.startSpeakerPlayer(manualHost: manual)
                    }
                }) {
                    Text(engine.isAudioPlaying ? "Stop Audio Player" : "Start Audio Player")
                        .font(.system(size: 14, weight: .bold))
                        .foregroundColor(engine.isAudioPlaying ? M3.errorRed : M3.tertiary)
                        .frame(maxWidth: .infinity, minHeight: 50)
                        .background(engine.isAudioPlaying ? M3.errorContainer : M3.tertiaryContainer)
                        .cornerRadius(16)
                }

                // Sound Mode
                VStack(alignment: .leading, spacing: 4) {
                    Text("SOUND MODE (QUALITY vs LOW DELAY):")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(.white)

                    HStack(spacing: 4) {
                        RadioChip(title: "Balanced (Auto)", isSelected: engine.soundMode == "BALANCED") {
                            engine.soundMode = "BALANCED"
                            engine.bufferMode = "AUTO"
                            engine.bufferTargetMs = 30
                            engine.sendConfigSync()
                        }
                        RadioChip(title: "Gaming", isSelected: engine.soundMode == "GAMING") {
                            engine.soundMode = "GAMING"
                            engine.bufferMode = "LOW"
                            engine.bufferTargetMs = 20
                            engine.sendConfigSync()
                        }
                        RadioChip(title: "Quality", isSelected: engine.soundMode == "QUALITY") {
                            engine.soundMode = "QUALITY"
                            engine.bufferMode = "HIGH"
                            engine.bufferTargetMs = 80
                            engine.sendConfigSync()
                        }
                        RadioChip(title: "Custom", isSelected: engine.soundMode == "CUSTOM") {
                            engine.soundMode = "CUSTOM"
                            engine.sendConfigSync()
                        }
                    }
                }

                // Codec & Bitrate
                VStack(alignment: .leading, spacing: 4) {
                    Text("CODEC & BITRATE:")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(.white)

                    HStack(spacing: 8) {
                        RadioChip(title: "Opus (PC/Android)", isSelected: false) {
                            engine.sendConfigSync(forcePcm: true)
                        }
                        RadioChip(title: "Lossless PCM16 (iOS Active)", isSelected: true) {
                            engine.sendConfigSync(forcePcm: true)
                        }
                    }

                    HStack {
                        Text("BITRATE: 192 kbps (Lossless 48kHz PCM16)")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(Color(white: 0.6))
                        Spacer()
                    }

                    let expDelay = (engine.isAudioPlaying && engine.latencyMs > 0.1) ? Int(engine.latencyMs + 25.0) : (engine.bufferTargetMs + 25)
                    Text("Expected Delay: ~\(expDelay) ms")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(M3.primary)
                }

                // Stability / Delay Buffer
                TargetBufferControlSection(engine: engine)

                // Stream Volume (Relative to Phone)
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text("STREAM VOLUME (RELATIVE TO PHONE):")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(Color(white: 0.6))
                        Spacer()
                        Text("\(Int(engine.volume * 100))%")
                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                            .foregroundColor(.white)
                    }

                    HStack(spacing: 8) {
                        Slider(
                            value: Binding(
                                get: { Double(engine.volume) },
                                set: { newVal in
                                    engine.volume = Float(newVal)
                                    engine.scheduleConfigSync(delaySeconds: 0.05)
                                }
                            ),
                            in: 0.0...2.0,
                            onEditingChanged: { isEditing in
                                engine.markSliderEditingChanged(isEditing)
                            }
                        )
                        .accentColor(.white)

                        Button(action: {
                            engine.isMuted.toggle()
                            engine.sendConfigSync()
                        }) {
                            Text(engine.isMuted ? "MUTED" : "MUTE")
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundColor(engine.isMuted ? Color(red: 1.0, green: 0.27, blue: 0.27) : .white)
                                .frame(width: 60, height: 32)
                                .overlay(RoundedRectangle(cornerRadius: 14).stroke(engine.isMuted ? Color(red: 1.0, green: 0.27, blue: 0.27) : .white, lineWidth: 1))
                        }
                    }
                }

                // Live Delay Graph Canvas
                VStack(alignment: .leading, spacing: 4) {
                    Text("LIVE DELAY GRAPH")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(.white)

                    LiveDelayGraphView(
                        history: engine.delayHistory,
                        targetMs: Double(engine.bufferTargetMs),
                        currentBufMs: engine.latencyMs
                    )
                }

                // Live Telemetry (5 Hz) Table
                VStack(alignment: .leading, spacing: 4) {
                    Text("LIVE TELEMETRY (5 Hz)")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(.white)

                    VStack(spacing: 2) {
                        TelemetryRow(label: "BUFFER LEVEL:", value: String(format: "%.1f ms", engine.latencyMs))
                        TelemetryRow(label: "ACTIVE TARGET:", value: "\(engine.bufferTargetMs).0 ms")
                        TelemetryRow(label: "CODEC:", value: "PCM16 (48kHz Stereo)")
                        TelemetryRow(label: "RX PACKETS / SEC:", value: "\(engine.rxPps) pps")
                        TelemetryRow(label: "UNDERRUNS:", value: "\(engine.underrunCount)")
                        TelemetryRow(label: "LOST PACKETS:", value: String(format: "%llu (%.1f%%)", engine.packetsLostCount, engine.packetLossPercent))
                        TelemetryRow(label: "LATE PACKETS:", value: "0")
                    }
                    .padding(8)
                    .background(M3.surface)
                    .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(white: 0.15), lineWidth: 1))
                }
            }
            .padding(14)
        }
    }
}

// MARK: - Tab 2: SERVE STUDIO TAB (Internal System Audio Streamer)
struct ServeStudioTab: View {
    @ObservedObject var engine: AirSpeakerEngine
    @State private var targetIpInput: String = ""
    @State private var targetPortInput: String = ""
    @State private var showEQSheet: Bool = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                // Header & Target IP card
                VStack(alignment: .leading, spacing: 6) {
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("📡 IN-APP AUDIO CAPTURE (REPLAYKIT — PORT \(engine.targetServerPort))")
                                .font(.system(size: 12, weight: .bold, design: .monospaced))
                                .foregroundColor(M3.primary)

                            Text("Captures audio from this device using ReplayKit in real-time and streams to PC, Mac, Linux, or another phone.")
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundColor(Color(white: 0.6))

                            Text("📱 This Phone: \(engine.currentLocalIp):\(engine.localListenPort)")
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundColor(Color(red: 0.60, green: 0.73, blue: 0.80))
                        }
                        Spacer()
                        StudioEQCornerButton(enabled: engine.serveEQ.enabled) {
                            showEQSheet = true
                        }
                        .sheet(isPresented: $showEQSheet) {
                            StudioEqualizerSheetView(title: "SERVE EQUALIZER", config: $engine.serveEQ, engine: engine)
                        }
                    }

                    HStack(spacing: 6) {
                        Text("TARGET IP:")
                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                            .foregroundColor(M3.primary)

                        TextField(engine.connectedServerIp.isEmpty ? "Waiting for player (or enter IP)" : engine.connectedServerIp, text: $targetIpInput)
                            .font(.system(size: 11, design: .monospaced))
                            .padding(.horizontal, 8)
                            .padding(.vertical, 6)
                            .background(M3.surfaceHigh)
                            .foregroundColor(.white)
                            .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(white: 0.2), lineWidth: 1))

                        TextField("\(engine.targetServerPort)", text: $targetPortInput)
                            .font(.system(size: 11, design: .monospaced))
                            .keyboardType(.numberPad)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 6)
                            .frame(width: 60)
                            .background(M3.surfaceHigh)
                            .foregroundColor(.white)
                            .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(white: 0.2), lineWidth: 1))

                        Button(action: {
                            let trimmed = targetIpInput.trimmingCharacters(in: .whitespacesAndNewlines)
                            if let portVal = UInt16(targetPortInput.trimmingCharacters(in: .whitespacesAndNewlines)), portVal >= 1024 {
                                targetPortInput = "\(portVal)"
                                engine.applyTargetServerPort(portVal)
                            } else if !targetPortInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                targetPortInput = "\(engine.targetServerPort)"
                            }
                            if !trimmed.isEmpty {
                                engine.updateServeTargetIp(trimmed)
                            }
                        }) {
                            Text("SET")
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundColor(M3.primary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .overlay(RoundedRectangle(cornerRadius: 14).stroke(M3.primary, lineWidth: 1))
                        }
                    }
                    .padding(.top, 4)
                }
                .padding(10)
                .background(M3.surface)
                .overlay(RoundedRectangle(cornerRadius: 20).stroke(Color(white: 0.2), lineWidth: 1))

                // Big Action Button
                Button(action: {
                    let target = targetIpInput.trimmingCharacters(in: .whitespacesAndNewlines)
                    engine.toggleServingInternalAudio(targetIp: target)
                }) {
                    Text(engine.isInternalAudioServing ? "Stop In-App Audio Capture" : "Start In-App Audio Capture")
                        .font(.system(size: 14, weight: .bold))
                        .foregroundColor(engine.isInternalAudioServing ? M3.errorRed : M3.tertiary)
                        .frame(maxWidth: .infinity, minHeight: 50)
                        .background(engine.isInternalAudioServing ? M3.errorContainer : M3.tertiaryContainer)
                        .cornerRadius(16)
                }

                // Sound Mode Chips
                VStack(alignment: .leading, spacing: 4) {
                    Text("STREAM PROFILE:")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(.white)

                    HStack(spacing: 4) {
                        RadioChip(title: "Balanced", isSelected: engine.soundMode == "BALANCED") {
                            engine.soundMode = "BALANCED"
                            engine.bufferMode = "AUTO"
                            engine.bufferTargetMs = 30
                            engine.sendConfigSync()
                        }
                        RadioChip(title: "Gaming", isSelected: engine.soundMode == "GAMING") {
                            engine.soundMode = "GAMING"
                            engine.bufferMode = "LOW"
                            engine.bufferTargetMs = 20
                            engine.sendConfigSync()
                        }
                        RadioChip(title: "Quality", isSelected: engine.soundMode == "QUALITY") {
                            engine.soundMode = "QUALITY"
                            engine.bufferMode = "HIGH"
                            engine.bufferTargetMs = 80
                            engine.sendConfigSync()
                        }
                        RadioChip(title: "Custom", isSelected: engine.soundMode == "CUSTOM") {
                            engine.soundMode = "CUSTOM"
                            engine.sendConfigSync()
                        }
                    }
                }

                // Codec Locked to PCM16
                VStack(alignment: .leading, spacing: 4) {
                    Text("STREAM CODEC:")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(.white)

                    HStack(spacing: 8) {
                        RadioChip(title: "Lossless PCM16 [Locked]", isSelected: true) {
                            engine.activeCodecName = "PCM16"
                        }
                    }
                }

                // Target Buffer Control
                TargetBufferControlSection(engine: engine)

                // Live Audio Level & Telemetry
                VStack(alignment: .leading, spacing: 6) {
                    Text("LIVE AUDIO STREAM METERS:")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(.white)

                    HStack {
                        Text("PEAK LEVEL:")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(Color(white: 0.6))
                        Spacer()
                        Text(String(format: "%.1f dB", 20.0 * log10(max(0.0001, Double(engine.servePeakLevel)))))
                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                            .foregroundColor(M3.primary)
                    }

                    GeometryReader { geo in
                        ZStack(alignment: .leading) {
                            RoundedRectangle(cornerRadius: 14)
                                .fill(Color(white: 0.15))
                            RoundedRectangle(cornerRadius: 14)
                                .fill(engine.servePeakLevel > 0.9 ? Color.red : M3.tertiary)
                                .frame(width: max(0, min(geo.size.width, geo.size.width * CGFloat(engine.servePeakLevel))))
                        }
                    }
                    .frame(height: 10)

                    HStack {
                        Text("TX PACKETS / SEC:")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(Color(white: 0.6))
                        Spacer()
                        Text("\(engine.serveTxPps) pps")
                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                            .foregroundColor(.white)
                    }

                    HStack {
                        Text("DESTINATION:")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(Color(white: 0.6))
                        Spacer()
                        Text(engine.connectedServerIp.isEmpty ? "Waiting for player..." : "\(engine.connectedServerIp):\(engine.targetServerPort)")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundColor(M3.primary)
                    }
                }
                .padding(10)
                .background(M3.surface)
                .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(white: 0.15), lineWidth: 1))

                VStack(alignment: .leading, spacing: 4) {
                    Text("LIVE DELAY GRAPH")
                        .font(.system(size: 11, weight: .bold, design: .monospaced))
                        .foregroundColor(.white)

                    LiveDelayGraphView(
                        history: engine.delayHistory,
                        targetMs: Double(engine.bufferTargetMs),
                        currentBufMs: engine.latencyMs
                    )
                }
            }
            .padding(14)
        }
    }
}

// MARK: - Tab 3: PARTY STUDIO TAB
struct PartyStudioTab: View {
    @ObservedObject var engine: AirSpeakerEngine
    @State private var showScanner: Bool = false
    @State private var manualJoinIp: String = ""
    @State private var manualPeerInput: String = ""
    @State private var showHostEQSheet: Bool = false
    @State private var showJoinEQSheet: Bool = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if engine.partyScreen == "CHOOSER" {
                    // STEP 1: CHOOSER (2 Clean Elevated Cards)
                    VStack(spacing: 14) {
                        VStack(spacing: 4) {
                            Text("Party Mode")
                                .font(.system(size: 18, weight: .bold))
                                .foregroundColor(M3.onSurface)
                            Text("Stream synced multi-device audio over Wi-Fi or Hotspot.")
                                .font(.system(size: 12))
                                .foregroundColor(M3.onSurfaceVariant)
                                .multilineTextAlignment(.center)
                        }
                        .padding(.top, 6)

                        DarkStudioCard(padding: 16) {
                            VStack(alignment: .leading, spacing: 10) {
                                Text("Host a Party")
                                    .font(.system(size: 15, weight: .bold))
                                    .foregroundColor(M3.onSurface)
                                Text("Broadcast audio to multiple devices with a scannable QR code and live joiner control.")
                                    .font(.system(size: 12))
                                    .foregroundColor(M3.onSurfaceVariant)
                                Button(action: { engine.hostParty() }) {
                                    Text("Host a Party")
                                        .font(.system(size: 13, weight: .semibold))
                                        .foregroundColor(M3.tertiary)
                                        .frame(maxWidth: .infinity, minHeight: 44)
                                        .background(M3.tertiaryContainer)
                                        .cornerRadius(12)
                                }
                            }
                        }

                        DarkStudioCard(padding: 16) {
                            VStack(alignment: .leading, spacing: 10) {
                                Text("Join a Party")
                                    .font(.system(size: 15, weight: .bold))
                                    .foregroundColor(M3.onSurface)
                                Text("Listen to a nearby host by scanning a QR code or selecting an active host.")
                                    .font(.system(size: 12))
                                    .foregroundColor(M3.onSurfaceVariant)
                                Button(action: { engine.partyScreen = "JOIN" }) {
                                    Text("Join a Party")
                                        .font(.system(size: 13, weight: .semibold))
                                        .foregroundColor(M3.onPrimaryContainer)
                                        .frame(maxWidth: .infinity, minHeight: 44)
                                        .background(M3.primaryContainer)
                                        .cornerRadius(12)
                                }
                            }
                        }
                    }

                } else if engine.partyScreen == "HOST" {
                    // STEP 2A: HOST VIEW
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Button(action: { engine.leaveParty() }) {
                                HStack(spacing: 4) {
                                    Image(systemName: "chevron.left")
                                    Text("Back")
                                }
                                .font(.system(size: 12, weight: .medium))
                                .foregroundColor(M3.onSurfaceVariant)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(M3.surface)
                                .cornerRadius(10)
                                .overlay(RoundedRectangle(cornerRadius: 10).stroke(M3.outline, lineWidth: 1))
                            }
                            Spacer()
                            Text("Host Party")
                                .font(.system(size: 15, weight: .bold))
                                .foregroundColor(M3.onSurface)
                            Spacer()
                            StudioEQCornerButton(enabled: engine.partyHostEQ.enabled) {
                                showHostEQSheet = true
                            }
                            .sheet(isPresented: $showHostEQSheet) {
                                StudioEqualizerSheetView(title: "Party Host Equalizer", config: $engine.partyHostEQ, engine: engine)
                            }
                        }

                        Button(action: {
                            if engine.isPartyHostBroadcasting {
                                engine.stopPartyHostBroadcast()
                            } else {
                                engine.startPartyHostBroadcast()
                            }
                        }) {
                            Text(engine.isPartyHostBroadcasting ? "Stop Party Broadcast" : "Start Party Broadcast")
                                .font(.system(size: 14, weight: .bold))
                                .foregroundColor(engine.isPartyHostBroadcasting ? M3.errorRed : M3.tertiary)
                                .frame(maxWidth: .infinity, minHeight: 48)
                                .background(engine.isPartyHostBroadcasting ? M3.errorContainer : M3.tertiaryContainer)
                                .cornerRadius(14)
                        }

                        // Compact Side-by-Side Host IP + Scannable QR Code Card
                        let hostQrUri = engine.makePartyQrUri(isExtended: false)
                        DarkStudioCard(padding: 12) {
                            HStack(alignment: .center, spacing: 12) {
                                VStack(alignment: .leading, spacing: 6) {
                                    Text("HOST ADDRESS")
                                        .font(.system(size: 10, weight: .bold))
                                        .foregroundColor(M3.primary)
                                    Text(engine.localIpAddress)
                                        .font(.system(size: 13, weight: .bold, design: .monospaced))
                                        .foregroundColor(M3.tertiary)
                                        .padding(.horizontal, 8)
                                        .padding(.vertical, 6)
                                        .background(M3.surfaceLow)
                                        .cornerRadius(8)
                                    Text("Tap QR to copy join link")
                                        .font(.system(size: 11))
                                        .foregroundColor(M3.onSurfaceVariant)
                                    Button("↻ Refresh IP") {
                                        engine.broadcastBeacon()
                                    }
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundColor(M3.primary)
                                }
                                Spacer()
                                if let qrImg = QRCodeHelper.generateQRCode(from: hostQrUri) {
                                    Button(action: {
                                        UIPasteboard.general.string = hostQrUri
                                    }) {
                                        Image(uiImage: qrImg)
                                            .interpolation(.none)
                                            .resizable()
                                            .scaledToFit()
                                            .frame(width: 108, height: 108)
                                            .padding(4)
                                            .background(Color.white)
                                            .cornerRadius(8)
                                    }
                                }
                            }
                        }

                        DarkStudioCard(padding: 12) {
                            VStack(alignment: .leading, spacing: 8) {
                                Toggle(isOn: $engine.partyBroadcastInternal) {
                                    Text("Broadcast this iPhone's audio (ReplayKit)")
                                        .font(.system(size: 12))
                                        .foregroundColor(M3.onSurface)
                                }
                                .toggleStyle(SwitchToggleStyle(tint: M3.tertiary))

                                Text("Codec: Lossless PCM16 (48 kHz Stereo)")
                                    .font(.system(size: 11, weight: .medium))
                                    .foregroundColor(M3.tertiary)

                                TargetBufferControlSection(engine: engine)
                            }
                        }

                        // Connected Joiners List with 1-Click Kick
                        DarkStudioCard(padding: 12) {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Text("CONNECTED JOINERS (\(engine.partyMembers.count))")
                                        .font(.system(size: 10, weight: .bold))
                                        .foregroundColor(M3.primary)
                                    Spacer()
                                    if !engine.partyMembers.isEmpty {
                                        Button("Clear All") {
                                            engine.clearPartyPeers()
                                        }
                                        .font(.system(size: 11, weight: .semibold))
                                        .foregroundColor(M3.errorRed)
                                    }
                                }

                                if engine.partyMembers.isEmpty {
                                    Text("No connected joiners yet")
                                        .font(.system(size: 12))
                                        .foregroundColor(M3.onSurfaceVariant)
                                        .padding(.vertical, 4)
                                } else {
                                    ForEach(engine.partyMembers) { member in
                                        HStack {
                                            Text("\(member.name) • \(member.ip)")
                                                .font(.system(size: 12, design: .monospaced))
                                                .foregroundColor(M3.onSurface)
                                            Spacer()
                                            Button("Kick") {
                                                engine.kickMember(ip: member.ip)
                                            }
                                            .font(.system(size: 11, weight: .semibold))
                                            .foregroundColor(M3.errorRed)
                                            .padding(.horizontal, 10)
                                            .padding(.vertical, 4)
                                            .background(M3.errorContainer)
                                            .cornerRadius(8)
                                        }
                                        .padding(8)
                                        .background(M3.surfaceLow)
                                        .cornerRadius(10)
                                    }
                                }

                                HStack(spacing: 8) {
                                    TextField("Add peer IP", text: $manualPeerInput)
                                        .font(.system(size: 12, design: .monospaced))
                                        .padding(8)
                                        .background(M3.surfaceHigh)
                                        .foregroundColor(M3.onSurface)
                                        .cornerRadius(10)
                                    Button("Add") {
                                        if !manualPeerInput.isEmpty {
                                            engine.addManualPeer(ip: manualPeerInput)
                                            manualPeerInput = ""
                                        }
                                    }
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundColor(M3.primary)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 8)
                                    .background(M3.primaryContainer)
                                    .cornerRadius(10)
                                }
                            }
                        }

                        LiveDelayGraphView(
                            history: engine.delayHistory,
                            targetMs: Double(engine.bufferTargetMs),
                            currentBufMs: engine.latencyMs
                        )
                    }

                } else if engine.partyScreen == "JOIN" {
                    // STEP 2B: JOIN VIEW
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Button(action: { engine.leaveParty() }) {
                                HStack(spacing: 4) {
                                    Image(systemName: "chevron.left")
                                    Text("Back")
                                }
                                .font(.system(size: 12, weight: .medium))
                                .foregroundColor(M3.onSurfaceVariant)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(M3.surface)
                                .cornerRadius(10)
                                .overlay(RoundedRectangle(cornerRadius: 10).stroke(M3.outline, lineWidth: 1))
                            }
                            Spacer()
                            Text("Join Party")
                                .font(.system(size: 15, weight: .bold))
                                .foregroundColor(M3.onSurface)
                            Spacer()
                            StudioEQCornerButton(enabled: engine.partyJoinEQ.enabled) {
                                showJoinEQSheet = true
                            }
                            .sheet(isPresented: $showJoinEQSheet) {
                                StudioEqualizerSheetView(title: "Party Join Equalizer", config: $engine.partyJoinEQ, engine: engine)
                            }
                        }

                        // One-Tap Scan QR Code Button
                        Button(action: { showScanner = true }) {
                            HStack(spacing: 8) {
                                Image(systemName: "qrcode.viewfinder")
                                    .font(.system(size: 16, weight: .semibold))
                                Text("Scan QR Code")
                                    .font(.system(size: 14, weight: .bold))
                            }
                            .foregroundColor(M3.onPrimaryContainer)
                            .frame(maxWidth: .infinity, minHeight: 48)
                            .background(M3.primaryContainer)
                            .cornerRadius(14)
                        }

                        // Active Party Hosts Card
                        DarkStudioCard(padding: 12) {
                            VStack(alignment: .leading, spacing: 8) {
                                HStack {
                                    Text("ACTIVE PARTY HOSTS")
                                        .font(.system(size: 10, weight: .bold))
                                        .foregroundColor(M3.primary)
                                    Spacer()
                                    Button("↻ Rescan") {
                                        engine.sendPartyDiscoverProbe()
                                    }
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundColor(M3.primary)
                                }

                                if engine.discoveredPartyHosts.isEmpty {
                                    Text("Scanning Wi-Fi / Hotspot for nearby hosts...")
                                        .font(.system(size: 12))
                                        .foregroundColor(M3.onSurfaceVariant)
                                        .padding(.vertical, 4)
                                } else {
                                    ForEach(engine.discoveredPartyHosts) { host in
                                        HStack {
                                            VStack(alignment: .leading, spacing: 2) {
                                                Text(host.name)
                                                    .font(.system(size: 13, weight: .semibold))
                                                    .foregroundColor(M3.onSurface)
                                                Text("\(host.ip):\(host.port)\(host.isExtended ? " • Repeater" : "")")
                                                    .font(.system(size: 11, design: .monospaced))
                                                    .foregroundColor(M3.onSurfaceVariant)
                                            }
                                            Spacer()
                                            Button(action: {
                                                engine.joinParty(hostIp: host.ip, port: host.port)
                                            }) {
                                                Text("Join")
                                                    .font(.system(size: 12, weight: .semibold))
                                                    .foregroundColor(M3.tertiary)
                                                    .padding(.horizontal, 14)
                                                    .padding(.vertical, 6)
                                                    .background(M3.tertiaryContainer)
                                                    .cornerRadius(10)
                                            }
                                        }
                                        .padding(10)
                                        .background(M3.surfaceLow)
                                        .cornerRadius(12)
                                    }
                                }

                                HStack(spacing: 8) {
                                    TextField("Manual host IP", text: $manualJoinIp)
                                        .font(.system(size: 12, design: .monospaced))
                                        .padding(8)
                                        .background(M3.surfaceHigh)
                                        .foregroundColor(M3.onSurface)
                                        .cornerRadius(10)
                                    Button("Join") {
                                        let trimmed = manualJoinIp.trimmingCharacters(in: .whitespacesAndNewlines)
                                        if !trimmed.isEmpty {
                                            engine.joinParty(hostIp: trimmed, port: 5004)
                                        }
                                    }
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundColor(M3.tertiary)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 8)
                                    .background(M3.tertiaryContainer)
                                    .cornerRadius(10)
                                }
                            }
                        }

                        if engine.isPartyJoined {
                            DarkStudioCard(padding: 12) {
                                HStack {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text("Connected to Host")
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundColor(M3.tertiary)
                                        Text("\(engine.currentPartyHostIp):5004")
                                            .font(.system(size: 12, design: .monospaced))
                                            .foregroundColor(M3.onSurfaceVariant)
                                    }
                                    Spacer()
                                    Button(action: { engine.leaveParty() }) {
                                        Text("Leave Party")
                                            .font(.system(size: 12, weight: .bold))
                                            .foregroundColor(M3.errorRed)
                                            .padding(.horizontal, 14)
                                            .padding(.vertical, 8)
                                            .background(M3.errorContainer)
                                            .cornerRadius(10)
                                    }
                                }
                            }
                        }

                        // Read-Only Host Stream Badge
                        DarkStudioCard(padding: 12) {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("HOST STREAM")
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundColor(M3.onSurfaceVariant)
                                Text("\(engine.activeCodecName) • \(engine.opusBitrateKbps) kbps  |  Buffer \(engine.bufferMode) (\(engine.bufferTargetMs) ms)")
                                    .font(.system(size: 12, weight: .medium, design: .monospaced))
                                    .foregroundColor(M3.primary)
                            }
                        }

                        LiveDelayGraphView(
                            history: engine.delayHistory,
                            targetMs: Double(engine.bufferTargetMs),
                            currentBufMs: engine.latencyMs
                        )

                        // Collapsible Extend Party (Hotspot Repeater) Toggle
                        if engine.isPartyJoined {
                            DarkStudioCard(padding: 12) {
                                VStack(alignment: .leading, spacing: 10) {
                                    Toggle(isOn: Binding(
                                        get: { engine.isPartyExtending },
                                        set: { _ in engine.toggleExtendParty() }
                                    )) {
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text("Extend Party (Hotspot Repeater)")
                                                .font(.system(size: 13, weight: .semibold))
                                                .foregroundColor(M3.onSurface)
                                            Text("Reveal repeater IP & QR to share over your hotspot")
                                                .font(.system(size: 11))
                                                .foregroundColor(M3.onSurfaceVariant)
                                        }
                                    }
                                    .toggleStyle(SwitchToggleStyle(tint: M3.primary))

                                    if engine.isPartyExtending {
                                        let extQrUri = engine.makePartyQrUri(isExtended: true)
                                        VStack(spacing: 6) {
                                            if let repQr = QRCodeHelper.generateQRCode(from: extQrUri) {
                                                Image(uiImage: repQr)
                                                    .interpolation(.none)
                                                    .resizable()
                                                    .scaledToFit()
                                                    .frame(width: 128, height: 128)
                                                    .padding(4)
                                                    .background(Color.white)
                                                    .cornerRadius(8)
                                            }
                                            Text("Repeater IP: \(engine.localIpAddress)")
                                                .font(.system(size: 12, weight: .bold, design: .monospaced))
                                                .foregroundColor(M3.tertiary)
                                        }
                                        .frame(maxWidth: .infinity)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            .padding(14)
        }
        .sheet(isPresented: $showScanner) {
            QRScannerView { code in
                let (hostIp, port) = AirSpeakerEngine.parseHostIpFromUri(code)
                if !hostIp.isEmpty {
                    engine.joinParty(hostIp: hostIp, port: port)
                }
            }
        }
    }
}

// MARK: - Tab 4: SETTINGS STUDIO TAB
struct SettingsStudioTab: View {
    @ObservedObject var engine: AirSpeakerEngine
    @State private var showUniversalEQSheet: Bool = false
    @State private var showExportPicker: Bool = false
    @State private var showInstallShareSheet: Bool = false
    @State private var showAdvanced: Bool = false
    @State private var listenPortInput: String = ""

    private var appVersion: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.6.0"
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                // 1. UPDATES & VERSION
                DarkStudioCard(padding: 14) {
                    VStack(alignment: .leading, spacing: 8) {
                        let buildSha = (Bundle.main.infoDictionary?["AirSpeakerBuildSHA"] as? String ?? "dev").trimmingCharacters(in: .whitespacesAndNewlines)
                        let buildStr = buildSha != "dev" ? " (\(buildSha.prefix(7)))" : ""
                        Text("AirSpeaker v\(appVersion)\(buildStr)")
                            .font(.system(size: 14, weight: .bold))
                            .foregroundColor(M3.onSurface)

                        Button(action: { engine.checkForUpdates(manual: true) }) {
                            Text("Check for Updates")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundColor(M3.onPrimaryContainer)
                                .frame(maxWidth: .infinity, minHeight: 40)
                                .background(M3.primaryContainer)
                                .cornerRadius(12)
                        }

                        if engine.isDownloadingUpdate {
                            VStack(alignment: .leading, spacing: 4) {
                                ProgressView(value: engine.updateDownloadProgress)
                                    .progressViewStyle(LinearProgressViewStyle(tint: M3.tertiary))
                                HStack {
                                    Text(engine.updateDownloadDetailText)
                                        .font(.system(size: 10, design: .monospaced))
                                        .foregroundColor(M3.primary)
                                    Spacer()
                                    Button("Cancel") { engine.cancelUpdateDownload() }
                                        .font(.system(size: 10, weight: .semibold))
                                        .foregroundColor(M3.errorRed)
                                }
                            }
                        } else if let fileUrl = engine.downloadedUpdateFileUrl {
                            VStack(alignment: .leading, spacing: 6) {
                                Text("Saved to Downloads/AirSpeaker/\(engine.updateAssetName)")
                                    .font(.system(size: 11, weight: .medium))
                                    .foregroundColor(M3.tertiary)
                                HStack(spacing: 8) {
                                    Button(action: { showInstallShareSheet = true }) {
                                        Text("Install Now")
                                            .font(.system(size: 11, weight: .bold))
                                            .foregroundColor(M3.onTertiaryContainer)
                                            .frame(maxWidth: .infinity, minHeight: 36)
                                            .background(M3.tertiaryContainer)
                                            .cornerRadius(12)
                                    }
                                    .sheet(isPresented: $showInstallShareSheet) {
                                        ShareSheet(items: [fileUrl])
                                    }

                                    Button(action: {
                                        if !engine.openDownloadsInFilesApp() { showExportPicker = true }
                                    }) {
                                        Text("Show in Files")
                                            .font(.system(size: 11, weight: .bold))
                                            .foregroundColor(M3.onSecondaryContainer)
                                            .frame(maxWidth: .infinity, minHeight: 36)
                                            .background(M3.secondaryContainer)
                                            .cornerRadius(12)
                                    }
                                    .sheet(isPresented: $showExportPicker) {
                                        DocumentExportPicker(url: fileUrl)
                                    }
                                }
                            }
                        } else if !engine.updateDownloadUrl.isEmpty && engine.updateDownloadUrl != "https://github.com/HSAdib/AirSpeaker/releases/latest" {
                            Button(action: { engine.startUpdateDownload() }) {
                                Text("Download Update (\(engine.updateAvailableVersion))")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundColor(M3.tertiary)
                                    .frame(maxWidth: .infinity, minHeight: 38)
                                    .background(M3.tertiaryContainer)
                                    .cornerRadius(12)
                            }
                        }

                        if !engine.updateStatusMessage.isEmpty {
                            Text(engine.updateStatusMessage)
                                .font(.system(size: 11))
                                .foregroundColor(M3.onSurfaceVariant)
                        }
                    }
                }

                // 1b. BUFFER SIZE (STABILITY / DELAY)
                DarkStudioCard(padding: 14) {
                    TargetBufferControlSection(engine: engine)
                }

                // 2. UNIVERSAL MASTER EQUALIZER
                DarkStudioCard(padding: 14) {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("UNIVERSAL MASTER EQUALIZER")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundColor(M3.primary)
                            Spacer()
                            StudioEQCornerButton(enabled: engine.universalEQ.enabled) {
                                showUniversalEQSheet = true
                            }
                            .sheet(isPresented: $showUniversalEQSheet) {
                                StudioEqualizerSheetView(title: "Universal Equalizer", config: $engine.universalEQ, engine: engine, isUniversal: true)
                            }
                        }

                        Toggle(isOn: $engine.universalApplyTx) {
                            Text("Apply to Outbound Audio (Serve & Host)")
                                .font(.system(size: 12))
                                .foregroundColor(M3.onSurface)
                        }
                        .toggleStyle(SwitchToggleStyle(tint: M3.tertiary))

                        Toggle(isOn: $engine.universalApplyRx) {
                            Text("Apply to Inbound Audio (Play & Join)")
                                .font(.system(size: 12))
                                .foregroundColor(M3.onSurface)
                        }
                        .toggleStyle(SwitchToggleStyle(tint: M3.tertiary))
                    }
                }

                // 3. COLLAPSIBLE ADVANCED DRAWER (Collapsed by default)
                DarkStudioCard(padding: 14) {
                    DisclosureGroup(isExpanded: $showAdvanced) {
                        VStack(alignment: .leading, spacing: 10) {
                            // Listen Port Override
                            HStack(spacing: 8) {
                                Text("Listen Port")
                                    .font(.system(size: 12))
                                    .foregroundColor(M3.onSurfaceVariant)
                                Spacer()
                                TextField("\(engine.localListenPort)", text: $listenPortInput)
                                    .font(.system(size: 12, design: .monospaced))
                                    .keyboardType(.numberPad)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 6)
                                    .frame(width: 72)
                                    .background(M3.surfaceHigh)
                                    .foregroundColor(M3.onSurface)
                                    .cornerRadius(8)
                                Button("Apply") {
                                    if let p = UInt16(listenPortInput.trimmingCharacters(in: .whitespacesAndNewlines)), p >= 1024 {
                                        listenPortInput = "\(p)"
                                        engine.applyLocalListenPort(p)
                                    } else {
                                        listenPortInput = "\(engine.localListenPort)"
                                    }
                                }
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundColor(M3.primary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(M3.surfaceHigh)
                                .cornerRadius(8)
                            }
                            .onAppear {
                                if listenPortInput.isEmpty {
                                    listenPortInput = "\(engine.localListenPort)"
                                }
                            }

                            Divider().background(M3.outline)

                            Text("AUDIO ENGINE")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundColor(M3.onSurfaceVariant)
                            RadioLine(title: "AVAudioEngine Low-Latency", isSelected: engine.outputEngineMode == "OBOE_LOW_LATENCY") {
                                engine.outputEngineMode = "OBOE_LOW_LATENCY"
                                engine.applyAudioSessionMode()
                                engine.sendConfigSync()
                            }
                            RadioLine(title: "Standard AudioUnit Output", isSelected: engine.outputEngineMode == "AUDIOTRACK_STANDARD") {
                                engine.outputEngineMode = "AUDIOTRACK_STANDARD"
                                engine.applyAudioSessionMode()
                                engine.sendConfigSync()
                            }

                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Output Route")
                                        .font(.system(size: 11))
                                        .foregroundColor(M3.onSurfaceVariant)
                                    Text(engine.activeAudioRouteName)
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundColor(M3.tertiary)
                                }
                                Spacer()
                                AudioRoutePickerView()
                                    .frame(width: 34, height: 34)
                            }

                            Divider().background(M3.outline)

                            Text("AUDIO FOCUS")
                                .font(.system(size: 10, weight: .bold))
                                .foregroundColor(M3.onSurfaceVariant)
                            RadioLine(title: "Mix With Others", isSelected: engine.exclusiveAudioMode == "MIX_WITH_OTHERS") {
                                engine.exclusiveAudioMode = "MIX_WITH_OTHERS"
                                engine.applyAudioSessionMode()
                                engine.sendConfigSync()
                            }
                            RadioLine(title: "Exclusive (Mute on other apps)", isSelected: engine.exclusiveAudioMode == "EXCLUSIVE") {
                                engine.exclusiveAudioMode = "EXCLUSIVE"
                                engine.applyAudioSessionMode()
                                engine.sendConfigSync()
                            }
                            RadioLine(title: "Always Play", isSelected: engine.exclusiveAudioMode == "ALWAYS_PLAY") {
                                engine.exclusiveAudioMode = "ALWAYS_PLAY"
                                engine.applyAudioSessionMode()
                                engine.sendConfigSync()
                            }

                            Toggle(isOn: Binding(
                                get: { engine.stopOnHeadsetDisconnect },
                                set: { engine.stopOnHeadsetDisconnect = $0; engine.sendConfigSync() }
                            )) {
                                Text("Pause stream on headset disconnection")
                                    .font(.system(size: 12))
                                    .foregroundColor(M3.onSurface)
                            }
                            .toggleStyle(SwitchToggleStyle(tint: M3.tertiary))

                            Toggle(isOn: $engine.keepScreenAwake) {
                                Text("Keep screen awake while open")
                                    .font(.system(size: 12))
                                    .foregroundColor(M3.onSurface)
                            }
                            .toggleStyle(SwitchToggleStyle(tint: M3.tertiary))

                            Divider().background(M3.outline)

                            HStack {
                                Text("NETWORK INTERFACES")
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundColor(M3.onSurfaceVariant)
                                Spacer()
                                Button("Refresh") { engine.refreshAdapterIps() }
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundColor(M3.primary)
                            }

                            Text(engine.availableIpListText.isEmpty ? "en0: 127.0.0.1" : engine.availableIpListText)
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundColor(M3.tertiary)
                                .padding(8)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .background(M3.surfaceLow)
                                .cornerRadius(10)

                            HStack {
                                Button(action: {
                                    if let url = URL(string: UIApplication.openSettingsURLString) {
                                        UIApplication.shared.open(url)
                                    }
                                }) {
                                    Text("iOS App Permissions")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundColor(M3.primary)
                                }
                                Spacer()
                                Text("Sync Rev: \(engine.localSyncRev)")
                                    .font(.system(size: 11, design: .monospaced))
                                    .foregroundColor(M3.onSurfaceVariant)
                            }
                        }
                        .padding(.top, 10)
                    } label: {
                        Text("Advanced (Engine, Ports, Network)")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundColor(M3.primary)
                    }
                    .accentColor(M3.primary)
                }
            }
            .padding(14)
        }
    }
}

struct ServerPickerCardView: View {
    @ObservedObject var engine: AirSpeakerEngine

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("AVAILABLE SERVERS")
                    .font(.system(size: 11, weight: .bold, design: .monospaced))
                    .foregroundColor(M3.primary)
                Spacer()
                let isConn = (engine.selectedServerIp != nil && !engine.selectedServerIp!.isEmpty)
                let hintText: String = {
                    if isConn {
                        return "✔ Connected: \(engine.connectedServerName) (\(engine.selectedServerIp!))"
                    } else if engine.discoveredServers.count == 1 {
                        return "1 server found on Wi-Fi — tap Connect"
                    } else if engine.discoveredServers.count > 1 {
                        return "\(engine.discoveredServers.count) servers on Wi-Fi — tap Connect"
                    } else {
                        return "Scanning Wi-Fi for available servers..."
                    }
                }()
                Text(hintText)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundColor(isConn ? M3.primary : M3.onSurfaceVariant)
                if isConn {
                    Button(action: {
                        engine.clearSelectedServer()
                    }) {
                        Text("DISCONNECT")
                            .font(.system(size: 10, weight: .bold, design: .monospaced))
                            .foregroundColor(Color(red: 1.0, green: 0.45, blue: 0.45))
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Color(white: 0.15))
                            .cornerRadius(10)
                    }
                }
                Button(action: {
                    engine.broadcastBeacon()
                }) {
                    Text("↻ SCAN")
                        .font(.system(size: 10, weight: .bold, design: .monospaced))
                        .foregroundColor(M3.primary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color(white: 0.15))
                        .cornerRadius(10)
                }
            }

            if engine.discoveredServers.isEmpty {
                Text("No servers detected yet on Wi-Fi")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundColor(M3.onSurfaceVariant)
                    .padding(.vertical, 4)
            } else {
                ForEach(engine.discoveredServers) { server in
                    let isCurrent = (server.ip == engine.selectedServerIp)
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("\(server.hostname) (\(server.ip))")
                                .font(.system(size: 12, weight: isCurrent ? .bold : .regular, design: .monospaced))
                                .foregroundColor(isCurrent ? M3.primary : M3.onSurface)
                            Text("Port \(server.port) • \(server.serving ? "Streaming Audio" : "Idle")")
                                .font(.system(size: 10, design: .monospaced))
                                .foregroundColor(M3.onSurfaceVariant)
                        }
                        Spacer()
                        Button(action: {
                            engine.selectServer(ip: server.ip, manual: true)
                        }) {
                            Text(isCurrent ? "CONNECTED" : "CONNECT")
                                .font(.system(size: 10, weight: .bold, design: .monospaced))
                                .foregroundColor(isCurrent ? M3.onSurfaceVariant : M3.primary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 4)
                                .overlay(RoundedRectangle(cornerRadius: 12).stroke(isCurrent ? Color.gray : M3.primary, lineWidth: 1))
                        }
                        .disabled(isCurrent)
                    }
                    .padding(.vertical, 2)
                }
            }
        }
        .padding(10)
        .background(M3.surface)
        .overlay(RoundedRectangle(cornerRadius: 16).stroke(Color(white: 0.2), lineWidth: 1))
    }
}

// MARK: - Live Delay Graph View (Canvas)
struct LiveDelayGraphView: View {
    let history: [Double]
    let targetMs: Double
    let currentBufMs: Double

    var body: some View {
        VStack(spacing: 2) {
            HStack {
                let estTotal = Int(currentBufMs + 35.0)
                Text(String(format: "BUF: %.1f ms | EST: ~%d ms | TGT: %.0f ms", currentBufMs, estTotal, targetMs))
                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                    .foregroundColor(M3.primary)
                Spacer()
            }
            .padding(.horizontal, 4)

            GeometryReader { geo in
                let w = geo.size.width
                let h = geo.size.height
                let maxMs: Double = max(160.0, targetMs + 40.0)

                ZStack {
                    M3.surfaceLow

                    // Grid lines at 40, 80, 120 ms
                    Path { path in
                        let gridSteps = maxMs > 160.0 ? [40.0, 80.0, 120.0, 160.0, 200.0] : [40.0, 80.0, 120.0]
                        for ms in gridSteps where ms < maxMs {
                            let y = CGFloat(h - (ms / maxMs) * h)
                            path.move(to: CGPoint(x: 0, y: y))
                            path.addLine(to: CGPoint(x: w, y: y))
                        }
                    }
                    .stroke(Color(white: 0.15), lineWidth: 1)

                    // Dashed target line
                    Path { path in
                        let targetY = CGFloat(h - (min(targetMs, maxMs) / maxMs) * h)
                        path.move(to: CGPoint(x: 0, y: targetY))
                        path.addLine(to: CGPoint(x: w, y: targetY))
                    }
                    .stroke(Color(white: 0.4), style: StrokeStyle(lineWidth: 1, dash: [4, 4]))

                    // Buffer curve
                    if history.count > 1 {
                        Path { path in
                            let step = w / CGFloat(max(1, history.count - 1))
                            for (idx, val) in history.enumerated() {
                                let x = CGFloat(idx) * step
                                let clamped = min(max(val, 0.0), maxMs)
                                let y = CGFloat(h - (clamped / maxMs) * h)
                                if idx == 0 {
                                    path.move(to: CGPoint(x: x, y: y))
                                } else {
                                    path.addLine(to: CGPoint(x: x, y: y))
                                }
                            }
                        }
                        .stroke(currentBufMs > targetMs + 20.0 ? Color(red: 1.0, green: 0.53, blue: 0.0) : M3.tertiary, lineWidth: 2)
                    }
                }
                .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(white: 0.2), lineWidth: 1))
            }
            .frame(height: 80)
        }
    }
}

// MARK: - Reusable Monospace UI Components
struct RadioChip: View {
    let title: String
    let isSelected: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 11, weight: isSelected ? .semibold : .regular))
                .foregroundColor(isSelected ? M3.tertiary : M3.onSurfaceVariant)
                .padding(.horizontal, 9)
                .padding(.vertical, 5)
                .background(isSelected ? M3.tertiaryContainer : M3.surfaceHigh)
                .cornerRadius(10)
        }
    }
}

struct RadioLine: View {
    let title: String
    let isSelected: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: isSelected ? "largecircle.fill.circle" : "circle")
                    .font(.system(size: 13))
                    .foregroundColor(isSelected ? M3.primary : M3.onSurfaceVariant)

                Text(title)
                    .font(.system(size: 12))
                    .foregroundColor(isSelected ? M3.onSurface : M3.onSurfaceVariant)
                Spacer()
            }
        }
    }
}

struct TelemetryRow: View {
    let label: String
    let value: String

    var body: some View {
        HStack {
            Text(label)
                .font(.system(size: 11))
                .foregroundColor(M3.onSurfaceVariant)
            Spacer()
            Text(value)
                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                .foregroundColor(M3.onSurface)
        }
    }
}

// MARK: - Target Buffer Control Section (Reusable across tabs)
struct TargetBufferControlSection: View {
    @ObservedObject var engine: AirSpeakerEngine

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text("STABILITY / DELAY BUFFER:")
                    .font(.system(size: 11, weight: .bold, design: .monospaced))
                    .foregroundColor(.white)
                Spacer()
                if !engine.syncFeedbackText.isEmpty {
                    Text(engine.syncFeedbackText)
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundColor(M3.tertiary)
                }
            }
            .animation(.easeInOut(duration: 0.2), value: engine.syncFeedbackText)

            HStack(spacing: 4) {
                RadioChip(title: "20 ms (Low)", isSelected: engine.bufferMode == "LOW") {
                    engine.soundMode = "CUSTOM"
                    engine.bufferMode = "LOW"
                    engine.bufferTargetMs = 20
                    engine.sendConfigSync()
                }
                RadioChip(title: "40 ms (Med)", isSelected: engine.bufferMode == "MEDIUM") {
                    engine.soundMode = "CUSTOM"
                    engine.bufferMode = "MEDIUM"
                    engine.bufferTargetMs = 40
                    engine.sendConfigSync()
                }
                RadioChip(title: "80 ms (High)", isSelected: engine.bufferMode == "HIGH") {
                    engine.soundMode = "CUSTOM"
                    engine.bufferMode = "HIGH"
                    engine.bufferTargetMs = 80
                    engine.sendConfigSync()
                }
                RadioChip(title: "Auto", isSelected: engine.bufferMode == "AUTO") {
                    engine.soundMode = "CUSTOM"
                    engine.bufferMode = "AUTO"
                    engine.sendConfigSync()
                }
                RadioChip(title: "Custom", isSelected: engine.bufferMode == "CUSTOM") {
                    engine.soundMode = "CUSTOM"
                    engine.bufferMode = "CUSTOM"
                    engine.sendConfigSync()
                }
            }

            HStack {
                Text("TARGET BUFFER:")
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundColor(Color(white: 0.6))
                Spacer()
                Text("\(engine.bufferTargetMs) ms")
                    .font(.system(size: 11, weight: .bold, design: .monospaced))
                    .foregroundColor(.white)
            }

            Slider(
                value: Binding(
                    get: { Double(engine.bufferTargetMs) },
                    set: { newVal in
                        engine.bufferTargetMs = Int(round(newVal))
                        engine.soundMode = "CUSTOM"
                        engine.bufferMode = "CUSTOM"
                        engine.scheduleConfigSync(delaySeconds: 0.05)
                    }
                ),
                in: 10.0...200.0,
                step: 5.0,
                onEditingChanged: { isEditing in
                    engine.markSliderEditingChanged(isEditing)
                }
            )
            .accentColor(.white)
        }
    }
}


// MARK: - Studio 5-Band Equalizer Sheet View
struct StudioEqualizerSheetView: View {
    let title: String
    @Binding var config: StudioEQConfig
    @ObservedObject var engine: AirSpeakerEngine
    var isUniversal: Bool = false
    @Environment(\.presentationMode) var presentationMode
    @State private var newPresetName: String = ""

    private let bandLabels = ["60 Hz", "230 Hz", "910 Hz", "3.6 kHz", "14 kHz"]

    var body: some View {
        ZStack {
            M3.bg.ignoresSafeArea()

            VStack(alignment: .leading, spacing: 12) {
                // Header
                HStack {
                    Text("🎛️ \(title)")
                        .font(.system(size: 13, weight: .bold, design: .monospaced))
                        .foregroundColor(M3.tertiary)
                    Spacer()
                    Button("✕ CLOSE") {
                        presentationMode.wrappedValue.dismiss()
                    }
                    .font(.system(size: 11, weight: .bold, design: .monospaced))
                    .foregroundColor(.white)
                }

                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        // Enable Toggle
                        Toggle(isOn: $config.enabled) {
                            Text("Enable Equalizer")
                                .font(.system(size: 12, weight: .bold, design: .monospaced))
                                .foregroundColor(.white)
                        }
                        .toggleStyle(SwitchToggleStyle(tint: M3.tertiary))

                        if isUniversal {
                            Toggle(isOn: $engine.universalApplyTx) {
                                Text("Apply to Outbound (SERVE / HOST)")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundColor(Color(white: 0.85))
                            }
                            .toggleStyle(SwitchToggleStyle(tint: M3.tertiary))

                            Toggle(isOn: $engine.universalApplyRx) {
                                Text("Apply to Inbound (PLAYER / JOIN)")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundColor(Color(white: 0.85))
                            }
                            .toggleStyle(SwitchToggleStyle(tint: M3.tertiary))
                        }

                        // Presets
                        VStack(alignment: .leading, spacing: 6) {
                            Text("PRESETS:")
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundColor(Color(white: 0.6))

                            // Built-in presets
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(Array(AirSpeakerEngine.builtinEQPresets.keys.sorted()), id: \.self) { pName in
                                        Button(action: {
                                            if let pGains = AirSpeakerEngine.builtinEQPresets[pName] {
                                                config.presetName = pName
                                                config.bands = pGains
                                                config.enabled = true
                                            }
                                        }) {
                                            Text(pName)
                                                .font(.system(size: 10, weight: config.presetName == pName ? .bold : .regular, design: .monospaced))
                                                .foregroundColor(config.presetName == pName ? M3.tertiary : Color(white: 0.7))
                                                .padding(.horizontal, 8)
                                                .padding(.vertical, 4)
                                                .background(config.presetName == pName ? Color(red: 0.06, green: 0.13, blue: 0.06) : Color(white: 0.06))
                                                .overlay(RoundedRectangle(cornerRadius: 14).stroke(config.presetName == pName ? M3.tertiary : Color(white: 0.2), lineWidth: 1))
                                        }
                                    }
                                }
                            }

                            // Custom presets if any
                            if !engine.customEQPresets.isEmpty {
                                Text("CUSTOM PRESETS:")
                                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                                    .foregroundColor(Color(white: 0.5))
                                    .padding(.top, 4)

                                ScrollView(.horizontal, showsIndicators: false) {
                                    HStack(spacing: 6) {
                                        ForEach(Array(engine.customEQPresets.keys.sorted()), id: \.self) { cName in
                                            HStack(spacing: 2) {
                                                Button(action: {
                                                    if let cGains = engine.customEQPresets[cName] {
                                                        config.presetName = cName
                                                        config.bands = cGains
                                                        config.enabled = true
                                                    }
                                                }) {
                                                    Text(cName)
                                                        .font(.system(size: 10, weight: config.presetName == cName ? .bold : .regular, design: .monospaced))
                                                        .foregroundColor(config.presetName == cName ? M3.primary : Color(white: 0.7))
                                                }
                                                Button(action: {
                                                    engine.deleteCustomEQPreset(name: cName)
                                                }) {
                                                    Text("×")
                                                        .font(.system(size: 12, weight: .bold))
                                                        .foregroundColor(Color(red: 1.0, green: 0.27, blue: 0.27))
                                                }
                                            }
                                            .padding(.horizontal, 6)
                                            .padding(.vertical, 3)
                                            .background(Color(white: 0.06))
                                            .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(white: 0.2), lineWidth: 1))
                                        }
                                    }
                                }
                            }

                            // Save new preset
                            HStack(spacing: 6) {
                                TextField("New Preset Name", text: $newPresetName)
                                    .font(.system(size: 11, design: .monospaced))
                                    .padding(6)
                                    .background(Color(white: 0.08))
                                    .foregroundColor(.white)
                                    .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(white: 0.2), lineWidth: 1))

                                Button("SAVE") {
                                    let trimmed = newPresetName.trimmingCharacters(in: .whitespacesAndNewlines)
                                    if !trimmed.isEmpty {
                                        engine.saveCustomEQPreset(name: trimmed, bands: config.bands)
                                        config.presetName = trimmed
                                        newPresetName = ""
                                    }
                                }
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundColor(M3.primary)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .overlay(RoundedRectangle(cornerRadius: 14).stroke(M3.primary, lineWidth: 1))

                                Button("FLAT RESET") {
                                    config.bands = [0.0, 0.0, 0.0, 0.0, 0.0]
                                    config.presetName = "Flat"
                                }
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundColor(Color(white: 0.7))
                                .padding(.horizontal, 8)
                                .padding(.vertical, 6)
                                .overlay(RoundedRectangle(cornerRadius: 14).stroke(Color(white: 0.3), lineWidth: 1))
                            }
                            .padding(.top, 4)
                        }

                        // 5 Sliders
                        VStack(alignment: .leading, spacing: 8) {
                            Text("FREQUENCY BANDS (-12 dB to +12 dB):")
                                .font(.system(size: 11, weight: .bold, design: .monospaced))
                                .foregroundColor(.white)

                            ForEach(0..<5, id: \.self) { idx in
                                VStack(alignment: .leading, spacing: 2) {
                                    HStack {
                                        Text(bandLabels[idx])
                                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                                            .foregroundColor(M3.primary)
                                        Spacer()
                                        Text(String(format: "%+.1f dB", idx < config.bands.count ? config.bands[idx] : 0.0))
                                            .font(.system(size: 11, design: .monospaced))
                                            .foregroundColor(.white)
                                    }
                                    Slider(
                                        value: Binding(
                                            get: { Double(idx < config.bands.count ? config.bands[idx] : 0.0) },
                                            set: { newVal in
                                                while config.bands.count < 5 { config.bands.append(0.0) }
                                                config.bands[idx] = Float(newVal)
                                                config.presetName = "Custom"
                                                config.enabled = true
                                            }
                                        ),
                                        in: -12.0...12.0,
                                        step: 0.5
                                    )
                                    .accentColor(M3.tertiary)
                                }
                            }
                        }
                    }
                    .padding(.top, 4)
                }
            }
            .padding(14)
        }
    }
}

// MARK: - Studio Help Modal
struct StudioHelpModal: View {
    @Binding var isPresented: Bool

    var body: some View {
        ZStack {
            M3.bg.ignoresSafeArea()

            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text("AirSpeaker Guide")
                        .font(.system(size: 17, weight: .bold))
                        .foregroundColor(M3.onSurface)
                    Spacer()
                    Button("Close") {
                        isPresented = false
                    }
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundColor(M3.primary)
                }
                .padding(.bottom, 4)

                ScrollView {
                    Text("""
AirSpeaker — Cross-Platform Low-Latency Wireless Audio

Platforms:
• iOS 16–18+ (AVAudioEngine low-latency player & ReplayKit capture)
• Android 7–15+ (Oboe C++ AAudio & internal audio capture)
• Windows, macOS & Linux desktop host & player

Tabs:
1. Play: Connect to a PC, Mac, Linux, or Peer sender over UDP 5004 with lossless PCM16 or Opus audio.
2. Serve: Stream in-app audio via ReplayKit to any AirSpeaker receiver.
3. Party: Host a multi-device broadcast with QR code or Join an active host and extend over Personal Hotspot.
4. Settings: Updates, Master 5-band Equalizer, and Advanced engine/port/network options.
""")
                    .font(.system(size: 13))
                    .foregroundColor(M3.onSurfaceVariant)
                }
            }
            .padding(16)
        }
    }
}
