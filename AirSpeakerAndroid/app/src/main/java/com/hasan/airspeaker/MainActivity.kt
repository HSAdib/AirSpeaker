package com.hasan.airspeaker

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.media.AudioManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import android.view.KeyEvent
import android.view.View
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import com.google.android.material.button.MaterialButton
import android.content.ClipData
import android.content.ClipboardManager
import android.content.res.ColorStateList
import android.graphics.Bitmap
import android.graphics.Color
import android.widget.Toast
import com.google.zxing.BarcodeFormat
import com.google.zxing.qrcode.QRCodeWriter
import android.media.projection.MediaProjectionManager
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.hasan.airspeaker.databinding.ActivityMainBinding
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.materialswitch.MaterialSwitch
import org.json.JSONObject
import java.net.Inet4Address
import java.net.NetworkInterface

class MainActivity : AppCompatActivity() {

    private val TAG = "MainActivity"
    private lateinit var binding: ActivityMainBinding
    private var preStreamDiscoveryChannel: ControlChannel? = null
    private var lastServiceStartTimeMs = 0L
    private val handler = Handler(Looper.getMainLooper())

    private var mediaProjectionManager: MediaProjectionManager? = null
    private var awaitingMediaProjectionResult = false

    private fun resetPendingPartyHostIfIdle() {
        if (isPartyHostBroadcastActive && !AudioStreamService.isStreaming && !AudioStreamService.isServing) {
            isPartyHostBroadcastActive = false
            ControlChannel.isHostingOrExtendingParty = false
            ControlChannel.isExtendingParty = false
            AudioNative.safeSetPartyRelay(false)
            ControlChannel.sendPartyHostStopAnnouncement()
            applyEffectiveEqualizerState()
        }
    }

    private val screenCaptureLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        awaitingMediaProjectionResult = false
        if (result.resultCode == RESULT_OK && result.data != null) {
            lastServiceStartTimeMs = SystemClock.elapsedRealtime()
            val targetIp = if (isPartyHostBroadcastActive) {
                "0.0.0.0" // Party Host internal mode: stream strictly to joined partyPeerIps
            } else {
                binding.etServeTargetIp.text.toString().trim().ifBlank {
                    binding.etPcIp.text.toString().trim().ifBlank { "0.0.0.0" }
                }
            }
            val targetPort = binding.etServeTargetPort.text.toString().trim().toIntOrNull() ?: 5004
            stopPreStreamDiscovery()
            val intent = Intent(this, AudioStreamService::class.java).apply {
                action = AudioStreamService.ACTION_START_SERVE
                putExtra(AudioStreamService.EXTRA_RESULT_CODE, result.resultCode)
                putExtra(AudioStreamService.EXTRA_RESULT_DATA, result.data)
                putExtra(AudioStreamService.EXTRA_TARGET_IP, targetIp)
                putExtra(AudioStreamService.EXTRA_TARGET_PORT, targetPort)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(intent)
            } else {
                startService(intent)
            }
        } else {
            resetPendingPartyHostIfIdle()
            Toast.makeText(this, "Internal audio capture permission denied", Toast.LENGTH_SHORT).show()
        }
        handler.postDelayed({ refreshServiceButtonState() }, 200L)
    }

    private val recordAudioPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            launchMediaProjectionCapture()
        } else {
            awaitingMediaProjectionResult = false
            resetPendingPartyHostIfIdle()
            Toast.makeText(this, "Audio permission is required by Android to capture internal system audio", Toast.LENGTH_LONG).show()
            refreshServiceButtonState()
        }
    }

    private fun launchMediaProjectionCapture() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            if (mediaProjectionManager == null) {
                mediaProjectionManager = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
            }
            val captureIntent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                mediaProjectionManager!!.createScreenCaptureIntent(
                    android.media.projection.MediaProjectionConfig.createConfigForDefaultDisplay()
                )
            } else {
                mediaProjectionManager!!.createScreenCaptureIntent()
            }
            awaitingMediaProjectionResult = true
            Toast.makeText(this, "Android requires Screen Capture for internal audio (audio only — select Entire Screen)", Toast.LENGTH_LONG).show()
            try {
                screenCaptureLauncher.launch(captureIntent)
            } catch (e: Exception) {
                Log.e(TAG, "Failed to launch screen capture intent: ${e.message}")
                awaitingMediaProjectionResult = false
                resetPendingPartyHostIfIdle()
                Toast.makeText(this, "Could not start internal audio capture", Toast.LENGTH_SHORT).show()
                refreshServiceButtonState()
            }
        } else {
            awaitingMediaProjectionResult = false
            resetPendingPartyHostIfIdle()
            Toast.makeText(this, "Internal system audio capture requires Android 10+", Toast.LENGTH_LONG).show()
            refreshServiceButtonState()
        }
    }

    private var partyModeScreen: String = "CHOOSER" // "CHOOSER", "HOST", "JOIN"
    private var currentTabIndex: Int = 0
    private var isPartyJoinedActive: Boolean = false
    private var isPartyExtendedActive: Boolean = false
    private var isPartyHostBroadcastActive: Boolean = false
    private var joinedHostIp: String = ""
    private var joinedHostPort: Int = 5004
    private var lastDiscoveredHostsKey: String = ""
    private var lastDiscoveredServersKey: String = ""
    private var lastPartyJoinerKey: String = ""
    private var settingsAdvancedExpanded: Boolean = false
    private val cancelUpdateDownloadFlag = java.util.concurrent.atomic.AtomicBoolean(false)
    private var latestUpdateInfo: UpdateChecker.UpdateInfo? = null
    private var downloadedUpdateUri: Uri? = null
    private var lastJoinKeepAliveMs: Long = 0L

    private val cameraPermissionLauncher =
        registerForActivityResult(androidx.activity.result.contract.ActivityResultContracts.RequestPermission()) { isGranted ->
            if (isGranted) {
                val intent = Intent(this, QrScannerActivity::class.java)
                qrScannerLauncher.launch(intent)
            } else {
                Toast.makeText(this, "Camera permission is required to scan QR code", Toast.LENGTH_SHORT).show()
            }
        }

    private fun joinPartyHost(ip: String, port: Int, hostLabel: String = ip) {
        val cleanIp = ip.trim()
        if (cleanIp.isEmpty()) return
        showPartyScreen("JOIN")
        joinedHostIp = cleanIp
        joinedHostPort = port
        ControlChannel.partyPeerIps.clear()
        ControlChannel.partyPeerLastSeen.clear()
        AudioNative.safeSetPartyPeers(emptyArray())
        AudioNative.safeSetAllowedSenderIp(cleanIp, requireMatch = true)
        ControlChannel.isPartyJoinerActive = true
        ControlChannel.sendPartyJoinAnnouncement(cleanIp, port)
        lastJoinKeepAliveMs = SystemClock.elapsedRealtime()

        isPartyJoinedActive = true
        val isExtend = isPartyExtendedActive
        ControlChannel.isExtendingParty = isExtend
        ControlChannel.isHostingOrExtendingParty = isExtend
        AudioNative.safeSetPartyRelay(isExtend)
        if (isExtend) {
            AudioNative.safeSetPartyPeers(ControlChannel.partyPeerIps.toTypedArray())
        }

        binding.layoutPartyExtendCard.visibility = View.VISIBLE
        binding.btnTogglePartyJoin.visibility = View.VISIBLE
        binding.btnTogglePartyJoin.text = "Leave Party"
        binding.tvPartyJoinStatus.text = "PARTY JOINER: Connected to $hostLabel ($cleanIp:$port) • Playing in sync"
        binding.tvPartyJoinStatus.setTextColor(ContextCompat.getColor(this, R.color.m3_tertiary))

        if (!AudioStreamService.isStreaming) {
            lastServiceStartTimeMs = SystemClock.elapsedRealtime()
            stopPreStreamDiscovery()
            val intent = Intent(this, AudioStreamService::class.java).apply {
                action = AudioStreamService.ACTION_START
                putExtra(AudioStreamService.EXTRA_AUDIO_ENGINE, if (binding.rbEngineAudioTrack.isChecked) "AUDIOTRACK_STANDARD" else "OBOE_LOW_LATENCY")
                putExtra(AudioStreamService.EXTRA_AUDIO_FX, binding.switchAudioFx.isChecked)
                putExtra(AudioStreamService.EXTRA_AUDIO_PORT, joinedHostPort)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(intent)
            } else {
                startService(intent)
            }
        }
        applyEffectiveEqualizerState()
        refreshServiceButtonState()
    }

    private val qrScannerLauncher = registerForActivityResult(androidx.activity.result.contract.ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode == RESULT_OK) {
            val raw = result.data?.getStringExtra("SCAN_RESULT")?.trim().orEmpty()
            if (raw.isNotEmpty()) {
                val (ip, port) = parseHostIpFromUri(raw)
                if (ip.isNotEmpty()) {
                    Toast.makeText(this, "Party Host: $ip:$port — Connecting...", Toast.LENGTH_SHORT).show()
                    joinPartyHost(ip, port)
                }
            }
        }
    }

    private fun launchQrScanner() {
        if (androidx.core.content.ContextCompat.checkSelfPermission(this, android.Manifest.permission.CAMERA)
            == android.content.pm.PackageManager.PERMISSION_GRANTED) {
            val intent = Intent(this, QrScannerActivity::class.java)
            qrScannerLauncher.launch(intent)
        } else {
            cameraPermissionLauncher.launch(android.Manifest.permission.CAMERA)
        }
    }

    private val localSessionId = java.util.Random().nextInt(0x7FFFFFFE) + 1
    private var localRev = 1
    private val lastAppliedRevBySession = HashMap<Int, Int>()
    private var lastSyncId = (System.currentTimeMillis() and 0x7FFFFFFF).toInt()
    private val seenSyncIds = ArrayDeque<Int>(32)
    private var suppressSync = false
    private var suppressUnivEqCb = false
    private var currentFrameMs = 5
    private val spinnerProgrammaticTarget = HashMap<Int, Int>()
    private var suppressSpinnerUntilMs = 0L
    private var isUserDraggingSlider = false
    private var lastLocalSliderReleaseMs = 0L
    private var lastSyncedPeerName = ""
    private val debouncedSyncRunnable = Runnable { onLocalSettingChanged() }
    private val syncBadgeClearRunnable = Runnable {
        val hasConn = !ControlChannel.selectedServerIp.isNullOrBlank() ||
            !AudioStreamService.internalAudioStreamerInstance?.getTargetIp().isNullOrBlank()
        updateSyncBadge(if (hasConn) "synced" else "disconnected", lastSyncedPeerName)
    }
    private var userEditedPcIp: String? = null
    private var lastAdvLogTime: Long = 0L
    private var pcStreamingHintActive = false

    private val bitrateValues = listOf("10", "24", "32", "64", "96", "128", "160", "192", "256", "320")

    private fun computeExpectedDelayMs(): Pair<Int, String> {
        val isOpus = binding.rbPlayerCodecOpus.isChecked
        val bitrate = bitrateValues.getOrElse(binding.spPlayerBitrate.selectedItemPosition) { "128" }.toIntOrNull() ?: 128
        val frameMs = if (!isOpus) 5 else currentFrameMs
        val bufMs = quantizeTarget(AudioNative.safeGetTargetBufferMs()).toInt()
        val captureMs = 10
        val hwMs = 10
        val (codecNetMs, qualityNote) = if (!isOpus) {
            Pair(3, "Lossless 1536 kbps")
        } else {
            when {
                bitrate <= 32 -> Pair(9, "Opus ${bitrate}k (Voice/Low BW)")
                bitrate <= 96 -> Pair(6, "Opus ${bitrate}k (Balanced)")
                bitrate <= 192 -> Pair(5, "Opus ${bitrate}k (High Quality)")
                else -> Pair(6, "Opus ${bitrate}k (Studio Max)")
            }
        }
        val totalMs = captureMs + frameMs + codecNetMs + bufMs + hwMs
        val btNote = if (AudioStreamService.isBluetoothRouteActive) " • BT Safe Buffer" else ""
        return Pair(totalMs, "Expected Delay: ~$totalMs ms ($qualityNote, ${frameMs}ms frame + ${bufMs}ms buf)$btNote")
    }

    private fun updateCodecBitrateUiState(isOpus: Boolean) {
        binding.spPlayerBitrate.isEnabled = isOpus
        binding.spPlayerBitrate.alpha = if (isOpus) 1.0f else 0.45f
        if (!isOpus) currentFrameMs = 5
    }

    private fun updateExpectedDelayUI() {
        val (_, text) = computeExpectedDelayMs()
        binding.tvExpectedDelay.text = text
    }

    private fun scheduleDebouncedConfigSync(delayMs: Long = 80L) {
        handler.removeCallbacks(debouncedSyncRunnable)
        handler.postDelayed(debouncedSyncRunnable, delayMs)
    }

    private fun flushDebouncedConfigSync() {
        handler.removeCallbacks(debouncedSyncRunnable)
        onLocalSettingChanged()
    }

    private fun updateSyncBadge(state: String, peerName: String = "") {
        if (peerName.isNotBlank()) {
            lastSyncedPeerName = peerName
        }
        val cleanPeer = peerName.ifBlank {
            lastSyncedPeerName.ifBlank { ControlChannel.lastKnownPcName.ifBlank { "PC" } }
        }
        handler.removeCallbacks(syncBadgeClearRunnable)
        binding.tvSyncBadge.visibility = View.VISIBLE
        when (state) {
            "synced" -> {
                binding.tvSyncBadge.text = if (cleanPeer.isNotBlank()) {
                    "✓ Synced with $cleanPeer (Rev $localRev)"
                } else {
                    "✓ Synced (Rev $localRev)"
                }
                binding.tvSyncBadge.setTextColor(ContextCompat.getColor(this, R.color.m3_tertiary))
            }
            "sending" -> {
                binding.tvSyncBadge.text = "↑ Syncing..."
                binding.tvSyncBadge.setTextColor(ContextCompat.getColor(this, R.color.m3_primary))
                handler.postDelayed(syncBadgeClearRunnable, 900L)
            }
            else -> {
                binding.tvSyncBadge.text = "○ Not synced"
                binding.tvSyncBadge.setTextColor(ContextCompat.getColor(this, R.color.m3_on_surface_variant))
            }
        }
    }

    private fun setBitrateSpinnerProgrammatically(spinner: Spinner, pos: Int) {
        if (spinner.adapter == null) return
        val clamped = pos.coerceIn(0, bitrateValues.size - 1)
        suppressSpinnerUntilMs = SystemClock.elapsedRealtime() + 250L
        if (spinner.selectedItemPosition != clamped) {
            spinnerProgrammaticTarget[spinner.id] = clamped
            spinner.setSelection(clamped, false)
        }
    }

    private fun setAllBitrateSpinnersProgrammatically(pos: Int) {
        setBitrateSpinnerProgrammatically(binding.spPlayerBitrate, pos)
        setBitrateSpinnerProgrammatically(binding.spinnerPartyHostBitrate, pos)
    }

    private fun syncServeAndPlaySoundMode(profile: String) {
        when (profile) {
            "QUALITY" -> {
                if (!binding.rbProfileQuality.isChecked) binding.rbProfileQuality.isChecked = true
                if (!binding.rbServeQuality.isChecked) binding.rbServeQuality.isChecked = true
            }
            "GAMING" -> {
                if (!binding.rbProfileGaming.isChecked) binding.rbProfileGaming.isChecked = true
                if (!binding.rbServeGaming.isChecked) binding.rbServeGaming.isChecked = true
            }
            "BALANCED" -> {
                if (!binding.rbProfileBalanced.isChecked) binding.rbProfileBalanced.isChecked = true
                if (!binding.rbServeBalanced.isChecked) binding.rbServeBalanced.isChecked = true
            }
            else -> {
                if (!binding.rbProfileCustom.isChecked) binding.rbProfileCustom.isChecked = true
                if (!binding.rbServeCustom.isChecked) binding.rbServeCustom.isChecked = true
            }
        }
    }

    private fun updatePartyJoinHostSettingsCard() {
        val isOpus = binding.rbPlayerCodecOpus.isChecked
        val kbps = bitrateValues.getOrElse(binding.spPlayerBitrate.selectedItemPosition) { "192" }
        val codecLabel = if (isOpus) "Opus ($kbps kbps, ${currentFrameMs}ms)" else "Lossless PCM16 (5ms)"
        val bufMode = when (binding.rgBufferMode.checkedRadioButtonId) {
            R.id.rbBufLow -> "LOW (20ms)"
            R.id.rbBufMed -> "MEDIUM (40ms)"
            R.id.rbBufHigh -> "HIGH (80ms)"
            R.id.rbBufAuto -> "AUTO"
            else -> "CUSTOM"
        }
        val bufVal = quantizeTarget(binding.sliderTargetBuffer.value)
        val bufStr = if (bufVal % 1f == 0f) "${bufVal.toInt()} ms" else String.format(java.util.Locale.US, "%.1f ms", bufVal)
        binding.tvPartyJoinHostCodecBitrate.text = "Codec: $codecLabel"
        binding.tvPartyJoinHostBufferDelay.text = "Buffer: $bufMode  •  Target Delay: $bufStr"
    }

    private fun showHelpDialog() {
        val guideText = """
        ============================================================
        AirSpeaker User Guide

        1. Play (Receive PC Audio)
        • Tap Start Speaker Player on Phone and Start Serving Audio on PC.
        • Streams low-latency audio over UDP 5004 (Lossless PCM16 or Opus).
        • Adjust buffer presets (20 / 40 / 80 ms / Auto / Custom) and 5-band EQ.

        2. Serve (Stream Phone Internal Audio)
        • Tap Capture & Serve Internal Audio to stream app/game audio on Android 10+ to your PC or peers.

        3. Party (Multi-Device Broadcast & Repeater)
        • Host a Party: Broadcast to multiple phones/PCs with a scannable QR code and 1-tap Kick.
        • Join a Party: Scan a host QR code or tap Join on an active host, and optionally extend over your hotspot.

        4. Settings
        • Real-time 2-way sync over UDP 5005, Master 5-band EQ, App Updates, and Advanced engine/port/network options.
        """.trimIndent()

        val tv = android.widget.TextView(this).apply {
            text = guideText
            setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_on_surface))
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, R.color.m3_surface_low))
            typeface = android.graphics.Typeface.create("sans-serif", android.graphics.Typeface.NORMAL)
            textSize = 13f
            setPadding(36, 28, 36, 28)
        }
        val scroll = android.widget.ScrollView(this).apply {
            addView(tv)
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, R.color.m3_surface_low))
        }

        MaterialAlertDialogBuilder(this)
            .setTitle("AirSpeaker Studio Guide")
            .setView(scroll)
            .setPositiveButton("Close", null)
            .show()
    }

    private val statsRunnable = object : Runnable {
        override fun run() {
            updateStatsUI()
            handler.postDelayed(this, 200) // 5 Hz
        }
    }

    private val serviceReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            when (intent?.action) {
                AudioStreamService.ACTION_STATE_CHANGED -> {
                    refreshServiceButtonState()
                }
                AudioStreamService.ACTION_CONFIG_SYNC_RECEIVED -> {
                    val jsonStr = intent.getStringExtra(AudioStreamService.EXTRA_CONFIG_JSON)
                    if (!jsonStr.isNullOrBlank()) {
                        try {
                            applyIncomingConfigSync(JSONObject(jsonStr))
                        } catch (e: Exception) {
                            Log.e("AirSpeaker", "Error parsing incoming CONFIG_SYNC", e)
                        }
                    }
                }
            }
        }
    }

    private fun quantizeTarget(value: Float): Float {
        val safe = if (value.isFinite()) value else 30f
        val clamped = safe.coerceIn(10f, 200f)
        return (kotlin.math.round(clamped / 2.5f) * 2.5f).coerceIn(10f, 200f)
    }

    private fun quantizeGain(value: Float): Float {
        val safe = if (value.isFinite()) value else 1.0f
        val clamped = safe.coerceIn(0f, 2.0f)
        return (kotlin.math.round(clamped / 0.02f) * 0.02f).coerceIn(0f, 2.0f)
    }

    companion object {
        val EQ_BAND_LABELS = arrayOf("60 Hz", "230 Hz", "910 Hz", "3.6 kHz", "14 kHz")
        val BUILTIN_EQ_PRESETS: Map<String, FloatArray> = mapOf(
            "Flat" to floatArrayOf(0f, 0f, 0f, 0f, 0f),
            "Bass Boost" to floatArrayOf(6.5f, 4.0f, 0.0f, 1.0f, 1.5f),
            "Vocal Crisp" to floatArrayOf(-2.0f, -1.0f, 3.5f, 5.0f, 2.0f),
            "Gaming Footsteps" to floatArrayOf(-3.0f, 1.5f, 4.5f, 6.0f, 3.5f),
            "Warm Studio" to floatArrayOf(3.5f, 2.5f, -0.5f, 1.5f, 2.5f),
            "Treble Air" to floatArrayOf(0.0f, 0.0f, 1.0f, 4.0f, 7.0f)
        )
    }

    private fun persistBufferPrefs(mode: String? = null, targetMs: Float? = null) {
        try {
            val ed = getSharedPreferences("airspeaker_prefs", MODE_PRIVATE).edit()
            if (mode != null) ed.putString("buffer_mode", mode)
            if (targetMs != null) ed.putFloat("custom_buffer_ms", quantizeTarget(targetMs))
            ed.apply()
        } catch (_: Exception) {}
    }

    private fun syncAllTargetBufferSliders(qVal: Float, fromSlider: com.google.android.material.slider.Slider? = null) {
        val clamped = quantizeTarget(qVal)
        val textStr = if (clamped % 1f == 0f) "${clamped.toInt()} ms" else String.format(java.util.Locale.US, "%.1f ms", clamped)

        val sliders = listOfNotNull(
            binding.sliderTargetBuffer,
            binding.sliderServeTargetBuffer,
            binding.sliderPartyHostTargetBuffer,
            binding.sliderSettingsTargetBuffer
        )
        for (s in sliders) {
            if (s !== fromSlider) {
                try {
                    val step = if (s.stepSize > 0f) s.stepSize else 2.5f
                    val bounded = clamped.coerceIn(s.valueFrom, s.valueTo)
                    val snapped = (s.valueFrom + kotlin.math.round((bounded - s.valueFrom) / step) * step)
                        .coerceIn(s.valueFrom, s.valueTo)
                    if (kotlin.math.abs(s.value - snapped) > 0.1f) {
                        s.value = snapped
                    }
                } catch (e: Exception) {
                    Log.w(TAG, "Slider sync skipped: ${e.message}")
                }
            }
        }
        binding.tvTargetBufferValue.text = textStr
        binding.tvServeTargetBufferValue.text = textStr
        binding.tvPartyHostTargetBufferValue.text = textStr
        binding.tvSettingsTargetBufferValue.text = textStr
    }

    private fun syncAllBufferModeRadioGroups(mode: String) {
        val lowBtns = listOfNotNull(binding.rbBufLow, binding.rbServeBufLow, binding.rbPartyHostBufLow, binding.rbSettingsBufLow)
        val medBtns = listOfNotNull(binding.rbBufMed, binding.rbServeBufMed, binding.rbPartyHostBufMed, binding.rbSettingsBufMed)
        val highBtns = listOfNotNull(binding.rbBufHigh, binding.rbServeBufHigh, binding.rbPartyHostBufHigh, binding.rbSettingsBufHigh)
        val autoBtns = listOfNotNull(binding.rbBufAuto, binding.rbServeBufAuto, binding.rbPartyHostBufAuto, binding.rbSettingsBufAuto)
        val customBtns = listOfNotNull(binding.rbBufCustom, binding.rbServeBufCustom, binding.rbPartyHostBufCustom, binding.rbSettingsBufCustom)

        when (mode) {
            "LOW" -> lowBtns.forEach { if (!it.isChecked) it.isChecked = true }
            "MEDIUM" -> medBtns.forEach { if (!it.isChecked) it.isChecked = true }
            "HIGH" -> highBtns.forEach { if (!it.isChecked) it.isChecked = true }
            "AUTO" -> autoBtns.forEach { if (!it.isChecked) it.isChecked = true }
            "CUSTOM" -> customBtns.forEach { if (!it.isChecked) it.isChecked = true }
        }
    }

    private fun applyEffectiveEqualizerState() {
        val prefs = getSharedPreferences("AirSpeakerEQ", MODE_PRIVATE)
        val univEnabled = prefs.getBoolean("universal_enabled", false)
        val univApplyTx = prefs.getBoolean("universal_apply_tx", false)
        val univApplyRx = prefs.getBoolean("universal_apply_rx", false)
        val univBands = FloatArray(5) { i -> prefs.getFloat("universal_band_$i", 0f) }

        val isPartyJoin = isPartyJoinedActive
        val rxKey = if (isPartyJoin) "party_join" else "play"
        val rxModeEnabled = prefs.getBoolean("${rxKey}_enabled", false)
        val rxModeBands = FloatArray(5) { i -> prefs.getFloat("${rxKey}_band_$i", 0f) }

        val rxEffectiveEnabled = rxModeEnabled || (univEnabled && univApplyRx)
        val rxEffectiveBands = FloatArray(5) { i ->
            var sum = 0f
            if (rxModeEnabled) sum += rxModeBands[i]
            if (univEnabled && univApplyRx) sum += univBands[i]
            sum.coerceIn(-12.0f, 12.0f)
        }

        val isPartyHost = isPartyHostBroadcastActive
        val txKey = if (isPartyHost) "party_host" else "serve"
        val txModeEnabled = prefs.getBoolean("${txKey}_enabled", false)
        val txModeBands = FloatArray(5) { i -> prefs.getFloat("${txKey}_band_$i", 0f) }

        val txEffectiveEnabled = txModeEnabled || (univEnabled && univApplyTx)
        val txEffectiveBands = FloatArray(5) { i ->
            var sum = 0f
            if (txModeEnabled) sum += txModeBands[i]
            if (univEnabled && univApplyTx) sum += univBands[i]
            sum.coerceIn(-12.0f, 12.0f)
        }

        AudioNative.safeSetEqBands(rxEffectiveEnabled, rxEffectiveBands)
        InternalAudioStreamer.setOutboundEq(txEffectiveEnabled, txEffectiveBands)
        updateEqButtonLabels()
    }

    private fun updateEqButtonLabels() {
        val prefs = getSharedPreferences("AirSpeakerEQ", MODE_PRIVATE)
        val onBg = ContextCompat.getColor(this, R.color.m3_tertiary_container)
        val onFg = ContextCompat.getColor(this, R.color.m3_on_tertiary_container)
        val offBg = ContextCompat.getColor(this, R.color.m3_secondary_container)
        val offFg = ContextCompat.getColor(this, R.color.m3_on_secondary_container)

        fun styleCornerEqButton(btn: MaterialButton, ctx: String) {
            val en = prefs.getBoolean("${ctx}_enabled", false)
            btn.text = if (en) "EQ On" else "EQ"
            btn.setTextColor(if (en) onFg else offFg)
            btn.strokeWidth = 0
            btn.backgroundTintList = ColorStateList.valueOf(if (en) onBg else offBg)
        }
        styleCornerEqButton(binding.btnEqualizerPlay, "play")
        styleCornerEqButton(binding.btnEqualizerServe, "serve")
        styleCornerEqButton(binding.btnEqualizerPartyHost, "party_host")
        styleCornerEqButton(binding.btnEqualizerPartyJoin, "party_join")
        styleCornerEqButton(binding.btnEqualizerUniversal, "universal")
    }

    private fun showEqualizerDialog(contextKey: String, title: String) {
        val prefs = getSharedPreferences("AirSpeakerEQ", MODE_PRIVATE)
        val currentEnabled = prefs.getBoolean("${contextKey}_enabled", false)
        var currentPreset = prefs.getString("${contextKey}_preset", "Flat") ?: "Flat"
        val currentBands = FloatArray(5) { i -> prefs.getFloat("${contextKey}_band_$i", 0f) }

        val sv = ScrollView(this).apply {
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, R.color.m3_surface_low))
            setPadding(32, 24, 32, 24)
        }
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }
        sv.addView(layout)

        // Title
        val tvTitle = TextView(this).apply {
            text = "🎛️ ${title.uppercase()}"
            setTextColor(Color.parseColor("#7BDCA8"))
            textSize = 14f
            typeface = android.graphics.Typeface.MONOSPACE
            setPadding(0, 0, 0, 16)
        }
        layout.addView(tvTitle)

        // Switch
        val swEnable = MaterialSwitch(this).apply {
            text = "Enable Equalizer"
            setTextColor(Color.WHITE)
            isChecked = currentEnabled
            typeface = android.graphics.Typeface.MONOSPACE
        }
        layout.addView(swEnable)

        var cbDlgUnivTx: android.widget.CheckBox? = null
        var cbDlgUnivRx: android.widget.CheckBox? = null
        if (contextKey == "universal") {
            cbDlgUnivTx = android.widget.CheckBox(this).apply {
                text = "Apply to Hosting & Serving (SERVE / HOST)"
                setTextColor(Color.WHITE)
                textSize = 11f
                typeface = android.graphics.Typeface.MONOSPACE
                isChecked = prefs.getBoolean("universal_apply_tx", false)
            }
            cbDlgUnivRx = android.widget.CheckBox(this).apply {
                text = "Apply to Playing & Joining (PLAY / JOIN)"
                setTextColor(Color.WHITE)
                textSize = 11f
                typeface = android.graphics.Typeface.MONOSPACE
                isChecked = prefs.getBoolean("universal_apply_rx", false)
            }
            layout.addView(cbDlgUnivTx)
            layout.addView(cbDlgUnivRx)
        }

        // Preset selector
        val customPresets = prefs.getStringSet("custom_presets", emptySet()) ?: emptySet()
        val allPresetNames = ArrayList<String>()
        allPresetNames.addAll(BUILTIN_EQ_PRESETS.keys)
        allPresetNames.addAll(customPresets.sorted())
        if (!allPresetNames.contains("Custom")) allPresetNames.add("Custom")

        val spinnerPresets = Spinner(this).apply {
            setBackgroundColor(Color.parseColor("#171B22"))
            val adapter = ArrayAdapter(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, allPresetNames)
            setAdapter(adapter)
            val selIdx = allPresetNames.indexOf(currentPreset).coerceAtLeast(0)
            setSelection(selIdx)
        }
        layout.addView(spinnerPresets)

        // Buttons row: Save Preset, Flat
        val btnRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, 16, 0, 16)
        }
        val btnSavePreset = MaterialButton(this, null, com.google.android.material.R.attr.borderlessButtonStyle).apply {
            text = "💾 Save Preset"
            setTextColor(Color.parseColor("#A8C7FA"))
            textSize = 11f
            typeface = android.graphics.Typeface.MONOSPACE
        }
        val btnDeletePreset = MaterialButton(this, null, com.google.android.material.R.attr.borderlessButtonStyle).apply {
            text = "🗑 Delete"
            setTextColor(Color.parseColor("#FF4444"))
            textSize = 11f
            typeface = android.graphics.Typeface.MONOSPACE
        }
        val btnFlat = MaterialButton(this, null, com.google.android.material.R.attr.borderlessButtonStyle).apply {
            text = "↺ Flat"
            setTextColor(Color.WHITE)
            textSize = 11f
            typeface = android.graphics.Typeface.MONOSPACE
        }
        btnRow.addView(btnSavePreset)
        btnRow.addView(btnDeletePreset)
        btnRow.addView(btnFlat)
        layout.addView(btnRow)

        // 5 Sliders
        val sliders = ArrayList<com.google.android.material.slider.Slider>()
        val valLabels = ArrayList<TextView>()

        for (i in 0 until 5) {
            val bandRow = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = android.view.Gravity.CENTER_VERTICAL
                setPadding(0, 4, 0, 4)
            }
            val lblName = TextView(this).apply {
                text = EQ_BAND_LABELS[i]
                setTextColor(Color.parseColor("#A8C7FA"))
                textSize = 11f
                typeface = android.graphics.Typeface.MONOSPACE
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1.2f)
            }
            val slider = com.google.android.material.slider.Slider(this).apply {
                valueFrom = -12f
                valueTo = 12f
                stepSize = 0.5f
                value = currentBands[i].coerceIn(-12f, 12f)
                thumbTintList = ColorStateList.valueOf(ContextCompat.getColor(this@MainActivity, R.color.m3_primary))
                trackActiveTintList = ColorStateList.valueOf(ContextCompat.getColor(this@MainActivity, R.color.m3_primary))
                trackInactiveTintList = ColorStateList.valueOf(ContextCompat.getColor(this@MainActivity, R.color.m3_surface_highest))
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 3f)
            }
            val lblVal = TextView(this).apply {
                text = String.format(java.util.Locale.US, "%+.1f dB", slider.value)
                setTextColor(Color.parseColor("#7BDCA8"))
                textSize = 11f
                typeface = android.graphics.Typeface.MONOSPACE
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1.2f)
            }
            sliders.add(slider)
            valLabels.add(lblVal)
            bandRow.addView(lblName)
            bandRow.addView(slider)
            bandRow.addView(lblVal)
            layout.addView(bandRow)
        }

        var isUpdatingUi = false
        var suppressNextSpinnerItemSelect = false

        fun saveDialogState() {
            val editor = prefs.edit()
            editor.putBoolean("${contextKey}_enabled", swEnable.isChecked)
            editor.putString("${contextKey}_preset", currentPreset)
            if (contextKey == "universal" && cbDlgUnivTx != null && cbDlgUnivRx != null) {
                editor.putBoolean("universal_apply_tx", cbDlgUnivTx!!.isChecked)
                editor.putBoolean("universal_apply_rx", cbDlgUnivRx!!.isChecked)
                suppressUnivEqCb = true
                try {
                    binding.cbUniversalEqServeHost.isChecked = cbDlgUnivTx!!.isChecked
                    binding.cbUniversalEqPlayJoin.isChecked = cbDlgUnivRx!!.isChecked
                } finally {
                    suppressUnivEqCb = false
                }
            }
            for (idx in 0 until 5) {
                editor.putFloat("${contextKey}_band_$idx", sliders[idx].value)
            }
            editor.apply()
            applyEffectiveEqualizerState()
        }

        val pendingEqSaveRunnable = Runnable { saveDialogState() }
        fun pushLiveEqFromSliders() {
            val liveBands = FloatArray(5) { idx -> sliders[idx].value }
            val liveEnabled = swEnable.isChecked
            val univEnabled = prefs.getBoolean("universal_enabled", false)
            val univApplyTx = prefs.getBoolean("universal_apply_tx", false)
            val univApplyRx = prefs.getBoolean("universal_apply_rx", false)
            val univBands = FloatArray(5) { i -> prefs.getFloat("universal_band_$i", 0f) }

            val activeRxCtx = if (isPartyJoinedActive) "party_join" else "play"
            if (contextKey == activeRxCtx || contextKey == "universal") {
                val isRxCtx = (contextKey == activeRxCtx)
                val rxBands = if (isRxCtx) liveBands else FloatArray(5) { i -> prefs.getFloat("${activeRxCtx}_band_$i", 0f) }
                val rxEn = if (isRxCtx) liveEnabled else prefs.getBoolean("${activeRxCtx}_enabled", false)
                val uBands = if (contextKey == "universal") liveBands else univBands
                val uEn = if (contextKey == "universal") liveEnabled else univEnabled
                val uRx = if (contextKey == "universal") (cbDlgUnivRx?.isChecked ?: univApplyRx) else univApplyRx
                val effRx = FloatArray(5) { i ->
                    ((if (rxEn) rxBands[i] else 0f) + (if (uEn && uRx) uBands[i] else 0f)).coerceIn(-12f, 12f)
                }
                AudioNative.safeSetEqBands(rxEn || (uEn && uRx), effRx)
            }
            val activeTxCtx = if (isPartyHostBroadcastActive) "party_host" else "serve"
            if (contextKey == activeTxCtx || contextKey == "universal") {
                val isTxCtx = (contextKey == activeTxCtx)
                val txBands = if (isTxCtx) liveBands else FloatArray(5) { i -> prefs.getFloat("${activeTxCtx}_band_$i", 0f) }
                val txEn = if (isTxCtx) liveEnabled else prefs.getBoolean("${activeTxCtx}_enabled", false)
                val uBands = if (contextKey == "universal") liveBands else univBands
                val uEn = if (contextKey == "universal") liveEnabled else univEnabled
                val uTx = if (contextKey == "universal") (cbDlgUnivTx?.isChecked ?: univApplyTx) else univApplyTx
                val effTx = FloatArray(5) { i ->
                    ((if (txEn) txBands[i] else 0f) + (if (uEn && uTx) uBands[i] else 0f)).coerceIn(-12f, 12f)
                }
                InternalAudioStreamer.setOutboundEq(txEn || (uEn && uTx), effTx)
            }
            handler.removeCallbacks(pendingEqSaveRunnable)
            handler.postDelayed(pendingEqSaveRunnable, 150L)
        }

        cbDlgUnivTx?.setOnCheckedChangeListener { _, isChecked ->
            if (!isUpdatingUi) {
                if (isChecked && !swEnable.isChecked) {
                    isUpdatingUi = true
                    swEnable.isChecked = true
                    isUpdatingUi = false
                }
                saveDialogState()
            }
        }
        cbDlgUnivRx?.setOnCheckedChangeListener { _, isChecked ->
            if (!isUpdatingUi) {
                if (isChecked && !swEnable.isChecked) {
                    isUpdatingUi = true
                    swEnable.isChecked = true
                    isUpdatingUi = false
                }
                saveDialogState()
            }
        }

        swEnable.setOnCheckedChangeListener { _, _ ->
            if (!isUpdatingUi) {
                saveDialogState()
            }
        }

        for (i in 0 until 5) {
            sliders[i].addOnChangeListener { _, value, fromUser ->
                valLabels[i].text = String.format(java.util.Locale.US, "%+.1f dB", value)
                if (fromUser && !isUpdatingUi) {
                    currentPreset = "Custom"
                    val customIdx = allPresetNames.indexOf("Custom")
                    if (customIdx >= 0 && spinnerPresets.selectedItemPosition != customIdx) {
                        suppressNextSpinnerItemSelect = true
                        spinnerPresets.setSelection(customIdx)
                    }
                    if (!swEnable.isChecked) {
                        isUpdatingUi = true
                        swEnable.isChecked = true
                        isUpdatingUi = false
                    }
                    pushLiveEqFromSliders()
                }
            }
        }

        var isInitialSelection = true
        spinnerPresets.onItemSelectedListener = object : android.widget.AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: android.widget.AdapterView<*>?, view: View?, position: Int, id: Long) {
                if (isInitialSelection) {
                    isInitialSelection = false
                    return
                }
                if (suppressNextSpinnerItemSelect) {
                    suppressNextSpinnerItemSelect = false
                    return
                }
                if (isUpdatingUi) return
                val selectedName = allPresetNames[position]
                if (selectedName == "Custom") {
                    currentPreset = "Custom"
                    return
                }
                var targetBands: FloatArray? = BUILTIN_EQ_PRESETS[selectedName]
                if (targetBands == null) {
                    targetBands = FloatArray(5) { b -> prefs.getFloat("preset_${selectedName}_band_$b", 0f) }
                }
                isUpdatingUi = true
                currentPreset = selectedName
                for (b in 0 until 5) {
                    val bandVal = targetBands[b].coerceIn(-12f, 12f)
                    sliders[b].value = bandVal
                    valLabels[b].text = String.format(java.util.Locale.US, "%+.1f dB", bandVal)
                }
                swEnable.isChecked = true
                isUpdatingUi = false
                saveDialogState()
            }
            override fun onNothingSelected(parent: android.widget.AdapterView<*>?) {}
        }

        btnFlat.setOnClickListener {
            isUpdatingUi = true
            currentPreset = "Flat"
            val flatIdx = allPresetNames.indexOf("Flat")
            if (flatIdx >= 0 && spinnerPresets.selectedItemPosition != flatIdx) {
                suppressNextSpinnerItemSelect = true
                spinnerPresets.setSelection(flatIdx)
            }
            for (b in 0 until 5) {
                sliders[b].value = 0f
                valLabels[b].text = "+0.0 dB"
            }
            isUpdatingUi = false
            saveDialogState()
        }

        btnSavePreset.setOnClickListener {
            val input = EditText(this).apply {
                hint = "Enter preset name (e.g. Bass Ultra)"
                setTextColor(Color.WHITE)
                setHintTextColor(Color.GRAY)
            }
            MaterialAlertDialogBuilder(this)
                .setTitle("Save Custom Preset")
                .setView(input)
                .setPositiveButton("Save") { _, _ ->
                    val name = input.text.toString().trim()
                    if (name.isNotEmpty() && !BUILTIN_EQ_PRESETS.containsKey(name)) {
                        val set = prefs.getStringSet("custom_presets", emptySet())?.toMutableSet() ?: mutableSetOf()
                        set.add(name)
                        val ed = prefs.edit()
                        ed.putStringSet("custom_presets", set)
                        for (b in 0 until 5) {
                            ed.putFloat("preset_${name}_band_$b", sliders[b].value)
                        }
                        ed.apply()
                        if (!allPresetNames.contains(name)) {
                            allPresetNames.add(allPresetNames.size - 1, name)
                            (spinnerPresets.adapter as ArrayAdapter<String>).notifyDataSetChanged()
                        }
                        currentPreset = name
                        val targetIdx = allPresetNames.indexOf(name)
                        if (targetIdx >= 0 && spinnerPresets.selectedItemPosition != targetIdx) {
                            suppressNextSpinnerItemSelect = true
                            spinnerPresets.setSelection(targetIdx)
                        }
                        saveDialogState()
                        Toast.makeText(this, "Saved preset '$name'", Toast.LENGTH_SHORT).show()
                    }
                }
                .setNegativeButton("Cancel", null)
                .show()
        }

        btnDeletePreset.setOnClickListener {
            if (BUILTIN_EQ_PRESETS.containsKey(currentPreset) || currentPreset == "Custom") {
                Toast.makeText(this, "Built-in presets cannot be deleted", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            val toDelete = currentPreset
            val set = prefs.getStringSet("custom_presets", emptySet())?.toMutableSet() ?: mutableSetOf()
            if (set.remove(toDelete)) {
                val ed = prefs.edit().putStringSet("custom_presets", set)
                for (b in 0 until 5) ed.remove("preset_${toDelete}_band_$b")
                ed.apply()
                allPresetNames.remove(toDelete)
                (spinnerPresets.adapter as ArrayAdapter<String>).notifyDataSetChanged()
                btnFlat.performClick()
                Toast.makeText(this, "Deleted preset '$toDelete'", Toast.LENGTH_SHORT).show()
            }
        }

        MaterialAlertDialogBuilder(this)
            .setView(sv)
            .setPositiveButton("✔ Done") { dialog, _ ->
                handler.removeCallbacks(pendingEqSaveRunnable)
                saveDialogState()
                dialog.dismiss()
            }
            .setOnDismissListener {
                handler.removeCallbacks(pendingEqSaveRunnable)
                saveDialogState()
            }
            .show()
    }

    @Synchronized
    private fun startPreStreamDiscoveryIfNeeded() {
        if (SystemClock.elapsedRealtime() - lastServiceStartTimeMs < 2000L || AudioStreamService.activeControlChannel != null) {
            return
        }
        if (!AudioStreamService.isStreaming && !AudioStreamService.isServing && preStreamDiscoveryChannel == null) {
            preStreamDiscoveryChannel = ControlChannel(
                audioPort = ControlChannel.configuredAudioPort,
                controlPort = 5005,
                onConfigSyncReceived = { configJson ->
                    runOnUiThread { applyIncomingConfigSync(configJson) }
                },
                onConfigRequestReceived = { senderIp, _ ->
                    runOnUiThread {
                        if (isPartyHostBroadcastActive && !ControlChannel.partyPeerIps.contains(senderIp)) {
                            return@runOnUiThread
                        }
                        val reply = buildCurrentConfigJson()
                        reply.put("force_sync", true)
                        reply.remove("target_server_ip")
                        AudioStreamService.markLocalConfigSent(localRev, lastSyncId, reply)
                        preStreamDiscoveryChannel?.sendConfigSync(reply, targetIp = senderIp)
                    }
                }
            ).also {
                it.start()
            }
        }
    }

    @Synchronized
    private fun stopPreStreamDiscovery() {
        preStreamDiscoveryChannel?.stop()
        preStreamDiscoveryChannel = null
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        localRev = maxOf(localRev, AudioStreamService.getLatestConfigRev())
        volumeControlStream = AudioManager.STREAM_MUSIC

        // Check for previous crash log
        try {
            val crashFile = java.io.File(filesDir, "last_crash.txt")
            if (crashFile.exists()) {
                val crashText = crashFile.readText()
                Log.e(TAG, "Previous crash report detected:\n$crashText")
                // Keep the file logged and remove or offer diagnostics
                crashFile.delete()
            }
        } catch (e: Throwable) {
            Log.w(TAG, "Failed to read last_crash.txt: ${e.message}")
        }

        try {
            binding = ActivityMainBinding.inflate(layoutInflater)
            setContentView(binding.root)
            setupTabs()
            setupUI()
        } catch (t: Throwable) {
            Log.e(TAG, "Fatal error inflating or initializing main UI", t)
            val sw = java.io.StringWriter()
            t.printStackTrace(java.io.PrintWriter(sw))
            val errorDetails = sw.toString()

            val errorView = ScrollView(this).apply {
                setBackgroundColor(0xFF101318.toInt())
                setPadding(32, 48, 32, 48)
                val tv = TextView(this@MainActivity).apply {
                    setTextColor(0xFFFFB4AB.toInt())
                    textSize = 12f
                    typeface = android.graphics.Typeface.MONOSPACE
                    text = "⚠️ AirSpeaker Startup Error\n\n$errorDetails"
                    setTextIsSelectable(true)
                }
                addView(tv)
            }
            setContentView(errorView)
            return
        }

        if (!AudioNative.isNativeLoaded) {
            val errMsg = AudioNative.nativeLoadError ?: "Native audio library not loaded"
            Toast.makeText(this, "⚠️ Native Audio Warning: $errMsg", Toast.LENGTH_LONG).show()
            Log.w(TAG, "AudioNative failed to load: $errMsg")
        }

        ControlChannel.onPartyHostDiscovered = {
            runOnUiThread {
                if (partyModeScreen == "JOIN") {
                    renderDiscoveredHostButtons()
                }
            }
        }

        ControlChannel.onServersChanged = { servers ->
            runOnUiThread {
                renderDiscoveredServerButtons(servers)
            }
        }

        ControlChannel.onPartyPeerJoined = { peerIp ->
            runOnUiThread {
                if (isPartyHostBroadcastActive || partyModeScreen == "HOST") {
                    pushConfigSyncToPeers(listOf(peerIp))
                }
            }
        }

        ControlChannel.onPartyKicked = { reason ->
            runOnUiThread {
                if (isPartyJoinedActive) {
                    ControlChannel.sendPartyLeaveAnnouncement(joinedHostIp)
                    ControlChannel.isPartyJoinerActive = false
                    joinedHostIp = ""
                    isPartyJoinedActive = false
                    isPartyExtendedActive = false
                    ControlChannel.isHostingOrExtendingParty = false
                    ControlChannel.isExtendingParty = false
                    AudioNative.safeSetPartyRelay(false)
                    AudioNative.safeSetAllowedSenderIp(ControlChannel.selectedServerIp ?: "", requireMatch = true)
                    binding.layoutPartyExtendCard.visibility = View.GONE
                    binding.layoutExtendDetails.visibility = View.GONE
                    binding.btnTogglePartyJoin.visibility = View.GONE
                    binding.tvPartyJoinStatus.text = "PARTY JOINER: Standby ($reason)"
                    if (AudioStreamService.isStreaming) {
                        val intent = Intent(this, AudioStreamService::class.java).apply {
                            action = AudioStreamService.ACTION_STOP
                        }
                        startService(intent)
                    }
                    applyEffectiveEqualizerState()
                    handler.postDelayed({ startPreStreamDiscoveryIfNeeded() }, 500L)
                    Toast.makeText(this, "Party Host: $reason", Toast.LENGTH_LONG).show()
                }
            }
        }

        checkPermissions()
        refreshLocalIps()

        handler.postDelayed({
            performUpdateCheck(isManual = false)
        }, 2500)
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        if (keyCode == KeyEvent.KEYCODE_VOLUME_DOWN || keyCode == KeyEvent.KEYCODE_VOLUME_UP) {
            // Adjust ONLY the phone's hardware media volume (sets the 100% baseline for PC relative volume)
            val am = getSystemService(Context.AUDIO_SERVICE) as? AudioManager
            val direction = if (keyCode == KeyEvent.KEYCODE_VOLUME_DOWN) AudioManager.ADJUST_LOWER else AudioManager.ADJUST_RAISE
            am?.adjustStreamVolume(AudioManager.STREAM_MUSIC, direction, AudioManager.FLAG_SHOW_UI)
            return true
        }
        return super.onKeyDown(keyCode, event)
    }

    override fun onStart() {
        super.onStart()
        val filter = IntentFilter().apply {
            addAction(AudioStreamService.ACTION_STATE_CHANGED)
            addAction(AudioStreamService.ACTION_CONFIG_SYNC_RECEIVED)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(serviceReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(serviceReceiver, filter)
        }
        AudioStreamService.getLatestSyncedConfig()?.let { cached ->
            applyIncomingConfigSync(cached, fromCache = true)
        }
        refreshServiceButtonState()
    }

    override fun onResume() {
        super.onResume()
        handler.removeCallbacks(statsRunnable)
        handler.post(statsRunnable)
        startPreStreamDiscoveryIfNeeded()
        refreshBatteryOptimizationStatus()
    }

    override fun onPause() {
        super.onPause()
        handler.removeCallbacks(statsRunnable)
    }

    override fun onStop() {
        super.onStop()
        try { unregisterReceiver(serviceReceiver) } catch (_: Exception) {}
    }

    override fun onDestroy() {
        super.onDestroy()
        handler.removeCallbacks(debouncedSyncRunnable)
        handler.removeCallbacks(syncBadgeClearRunnable)
        ControlChannel.onPartyHostDiscovered = null
        ControlChannel.onPartyPeerJoined = null
        ControlChannel.onPartyKicked = null
        ControlChannel.onServersChanged = null
        stopPreStreamDiscovery()
    }

    // ------------------------------------------------------------------
    // Tab Navigation & Party QR Helpers
    // ------------------------------------------------------------------

    private fun copyToClipboard(label: String, text: String) {
        try {
            val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            val clip = ClipData.newPlainText(label, text)
            clipboard?.setPrimaryClip(clip)
        } catch (e: Exception) {
            Log.w(TAG, "Failed to copy to clipboard: ${e.message}")
        }
    }

    private fun parseHostIpFromUri(raw: String): Pair<String, Int> {
        var s = raw.trim()
        var port = 5004
        if (s.startsWith("airspeaker://join", ignoreCase = true)) {
            try {
                val uri = Uri.parse(s)
                val h = uri.getQueryParameter("host")
                val p = uri.getQueryParameter("port")?.toIntOrNull()
                if (!h.isNullOrBlank()) {
                    return Pair(h.trim(), p ?: 5004)
                }
            } catch (_: Exception) {}
        }
        for (prefix in listOf("http://", "https://", "udp://", "airspeaker://")) {
            if (s.startsWith(prefix, ignoreCase = true)) {
                s = s.substring(prefix.length).trim()
            }
        }
        s = s.split("/")[0].trim()
        if (s.contains(":")) {
            val parts = s.split(":")
            s = parts[0].trim()
            parts.getOrNull(1)?.toIntOrNull()?.let { port = it }
        }
        return Pair(s, port)
    }

    private fun updateHostQrCode() {
        val hostIp = ControlChannel.getPreferredHostIp()
        binding.tvPartyHostIpBanner.text = "👑 HOST IP: $hostIp : 5004"
        val model = ControlChannel.getPhoneModelName()
        val uri = "airspeaker://join?host=$hostIp&port=5004&name=${Uri.encode(model)}"
        try {
            val writer = QRCodeWriter()
            val bitMatrix = writer.encode(uri, BarcodeFormat.QR_CODE, 512, 512)
            val width = bitMatrix.width
            val height = bitMatrix.height
            val bmp = Bitmap.createBitmap(width, height, Bitmap.Config.RGB_565)
            for (x in 0 until width) {
                for (y in 0 until height) {
                    bmp.setPixel(x, y, if (bitMatrix.get(x, y)) Color.BLACK else Color.WHITE)
                }
            }
            binding.ivPartyHostQr.setImageBitmap(bmp)
            binding.ivPartyHostQr.setOnClickListener {
                copyToClipboard("AirSpeaker Party Join Link", uri)
                Toast.makeText(this, "Copied Party Join link to clipboard!", Toast.LENGTH_SHORT).show()
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to generate host QR code: ${e.message}")
        }
    }

    private fun updateExtendedQrCode() {
        val extIp = ControlChannel.getPreferredHostIp()
        binding.tvExtendedHostIpBanner.text = "📡 EXTENDED HOST IP: $extIp : 5004"
        val model = ControlChannel.getPhoneModelName()
        val uri = "airspeaker://join?host=$extIp&port=5004&name=${Uri.encode("$model (Extended)")}"
        try {
            val writer = QRCodeWriter()
            val bitMatrix = writer.encode(uri, BarcodeFormat.QR_CODE, 512, 512)
            val width = bitMatrix.width
            val height = bitMatrix.height
            val bmp = Bitmap.createBitmap(width, height, Bitmap.Config.RGB_565)
            for (x in 0 until width) {
                for (y in 0 until height) {
                    bmp.setPixel(x, y, if (bitMatrix.get(x, y)) Color.BLACK else Color.WHITE)
                }
            }
            binding.ivExtendedHostQr.setImageBitmap(bmp)
            binding.ivExtendedHostQr.setOnClickListener {
                copyToClipboard("Extended Party Join Link", uri)
                Toast.makeText(this, "Copied Extended Party Join link to clipboard!", Toast.LENGTH_SHORT).show()
            }
        } catch (e: Exception) {
            Log.e(TAG, "Failed to generate extended QR code: ${e.message}")
        }
    }

    private fun setupTabs() {
        binding.tabBtnPlayer.setOnClickListener { selectTab(0) }
        binding.tabBtnServer.setOnClickListener { selectTab(1) }
        binding.tabBtnParty.setOnClickListener { selectTab(2) }
        binding.tabBtnSettings.setOnClickListener { selectTab(3) }
        selectTab(0)
    }

    private fun updatePartyJoinDiscoveryState() {
        val inJoinerMode = (currentTabIndex == 2 && partyModeScreen == "JOIN")
        ControlChannel.isPartyJoinScreenActive = inJoinerMode
        if (inJoinerMode) {
            startPreStreamDiscoveryIfNeeded()
            ControlChannel.sendPartyDiscoverProbe()
            lastDiscoveredHostsKey = ""
            renderDiscoveredHostButtons()
        } else if (!isPartyJoinedActive) {
            ControlChannel.discoveredPartyHosts.clear()
            lastDiscoveredHostsKey = ""
        }
    }

    private fun selectTab(index: Int) {
        currentTabIndex = index
        updatePartyJoinDiscoveryState()
        binding.layoutPlayerTab.visibility = if (index == 0) View.VISIBLE else View.GONE
        binding.layoutServerTab.visibility = if (index == 1) View.VISIBLE else View.GONE
        binding.layoutPartyTab.visibility = if (index == 2) View.VISIBLE else View.GONE
        binding.layoutSettingsTab.visibility = if (index == 3) View.VISIBLE else View.GONE
        if (index == 2) {
            showPartyScreen(partyModeScreen)
            if (partyModeScreen == "HOST") {
                updateHostQrCode()
            } else if (partyModeScreen == "JOIN") {
                renderDiscoveredHostButtons()
                if (isPartyExtendedActive) {
                    updateExtendedQrCode()
                }
            }
        } else {
            applyEffectiveEqualizerState()
        }

        val tabs = listOf(binding.tabBtnPlayer, binding.tabBtnServer, binding.tabBtnParty, binding.tabBtnSettings)
        val activeBg = ContextCompat.getColor(this, R.color.m3_primary)
        val activeFg = ContextCompat.getColor(this, R.color.m3_on_primary)
        val inactiveFg = ContextCompat.getColor(this, R.color.m3_on_surface_variant)
        for ((i, btn) in tabs.withIndex()) {
            val active = (i == index)
            btn.setTextColor(if (active) activeFg else inactiveFg)
            btn.strokeWidth = 0
            btn.backgroundTintList = ColorStateList.valueOf(if (active) activeBg else Color.TRANSPARENT)
        }
    }

    private fun showPartyScreen(screen: String) {
        partyModeScreen = screen
        updatePartyJoinDiscoveryState()
        binding.layoutPartyChooser.visibility = if (screen == "CHOOSER") View.VISIBLE else View.GONE
        binding.layoutPartyHostSection.visibility = if (screen == "HOST") View.VISIBLE else View.GONE
        binding.layoutPartyJoinSection.visibility = if (screen == "JOIN") View.VISIBLE else View.GONE

        if (screen == "HOST") {
            ControlChannel.isHostingOrExtendingParty = isPartyHostBroadcastActive
            ControlChannel.isExtendingParty = false
            updateHostQrCode()
        } else if (screen == "JOIN") {
            ControlChannel.isHostingOrExtendingParty = isPartyExtendedActive
            ControlChannel.isExtendingParty = isPartyExtendedActive
            startPreStreamDiscoveryIfNeeded()
            renderDiscoveredHostButtons()
        } else {
            if (!AudioStreamService.isStreaming) {
                ControlChannel.isHostingOrExtendingParty = false
                ControlChannel.isExtendingParty = false
            }
        }
        applyEffectiveEqualizerState()
        updateStatsUI()
    }

    private fun unlockServerSelection() {
        val prevServerIp = ControlChannel.selectedServerIp
        ControlChannel.selectedServerIp = null
        ControlChannel.isManualServerSelection = false
        ControlChannel.lastKnownPcIp = null
        ControlChannel.lastKnownPcName = "PC"
        userEditedPcIp = null
        pcStreamingHintActive = false
        AudioStreamService.activeControlChannel?.clearActivePcIp()
        preStreamDiscoveryChannel?.clearActivePcIp()
        if (!binding.etPcIp.hasFocus()) {
            binding.etPcIp.setText("")
        }
        AudioNative.safeSetAllowedSenderIp("", requireMatch = true)
        if (AudioStreamService.isStreaming && !isPartyJoinedActive && !isPartyHostBroadcastActive) {
            val intent = Intent(this, AudioStreamService::class.java).apply {
                action = AudioStreamService.ACTION_STOP
            }
            startService(intent)
            handler.postDelayed({
                if (!AudioStreamService.isStreaming && !AudioStreamService.isServing) {
                    startPreStreamDiscoveryIfNeeded()
                }
                refreshServiceButtonState()
            }, 350L)
        }
        lastDiscoveredServersKey = ""
        updateSyncBadge("disconnected")
        ControlChannel.sendDisconnectNotice(prevServerIp)
        ControlChannel.sendPreStreamBeacon()
        ControlChannel.reconcileServers()
    }

    private fun renderDiscoveredServerButtons(servers: List<DiscoveredServer>) {
        if (isFinishing || isDestroyed) return
        val selected = ControlChannel.selectedServerIp
        if (selected != null) {
            val matchedName = servers.firstOrNull { it.ip == selected }?.hostname ?: ControlChannel.lastKnownPcName
            binding.tvServerPickerStatus.text = "✔ Connected: $matchedName ($selected)"
            binding.tvServerPickerStatus.setTextColor(ContextCompat.getColor(this, R.color.m3_primary))
            binding.btnUnlockServerPicker.visibility = View.VISIBLE
        } else {
            binding.tvServerPickerStatus.text = when {
                servers.size == 1 -> "1 server found on Wi-Fi — tap Connect"
                servers.size > 1 -> "${servers.size} servers on Wi-Fi — tap Connect"
                else -> "Scanning Wi-Fi for available servers..."
            }
            binding.tvServerPickerStatus.setTextColor(ContextCompat.getColor(this, R.color.m3_outline))
            binding.btnUnlockServerPicker.visibility = View.GONE
        }

        val currentKey = "${selected.orEmpty()}|" + servers.joinToString(";") {
            "${it.ip}:${it.hostname}:${it.port}:${it.serving}:${it.platform}"
        }
        if (currentKey == lastDiscoveredServersKey && binding.layoutDiscoveredServersList.childCount > 0) {
            return
        }
        lastDiscoveredServersKey = currentKey

        binding.layoutDiscoveredServersList.removeAllViews()
        if (servers.isEmpty()) {
            val tvEmpty = TextView(this).apply {
                text = "No servers detected yet on Wi-Fi"
                setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_outline))
                textSize = 11f
                setPadding(0, 4, 0, 4)
            }
            binding.layoutDiscoveredServersList.addView(tvEmpty)
            return
        }

        for (server in servers) {
            val isCurrent = (server.ip == selected)
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = android.view.Gravity.CENTER_VERTICAL
                setPadding(0, 4, 0, 4)
            }

            val infoLayout = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1.0f)
            }

            val tvName = TextView(this).apply {
                text = "${server.hostname} (${server.ip})"
                setTextColor(if (isCurrent) ContextCompat.getColor(this@MainActivity, R.color.m3_primary) else ContextCompat.getColor(this@MainActivity, R.color.m3_on_surface))
                textSize = 12f
                setTypeface(null, if (isCurrent) android.graphics.Typeface.BOLD else android.graphics.Typeface.NORMAL)
            }

            val tvState = TextView(this).apply {
                val stateText = if (server.serving) "Streaming Audio" else "Idle"
                text = "Port ${server.port} • $stateText"
                setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_outline))
                textSize = 10f
            }

            infoLayout.addView(tvName)
            infoLayout.addView(tvState)
            row.addView(infoLayout)

            val btnConnect = MaterialButton(
                this, null, com.google.android.material.R.attr.materialButtonOutlinedStyle
            ).apply {
                text = if (isCurrent) "CONNECTED" else "CONNECT"
                isEnabled = !isCurrent
                textSize = 10f
                setPadding(16, 0, 16, 0)
                minimumHeight = 0
                height = (32 * resources.displayMetrics.density).toInt()
                setOnClickListener {
                    ControlChannel.lastKnownPcName = server.hostname
                    userEditedPcIp = server.ip
                    ControlChannel.selectServer(server.ip, manual = true)
                    (AudioStreamService.activeControlChannel ?: preStreamDiscoveryChannel)?.setActivePcIp(server.ip)
                    (AudioStreamService.activeControlChannel ?: preStreamDiscoveryChannel)?.sendConfigRequest(server.ip)
                    binding.etPcIp.setText(server.ip)
                    binding.etServeTargetIp.setText(server.ip)
                    ControlChannel.sendPreStreamBeacon(server.ip)
                    lastDiscoveredServersKey = ""
                    ControlChannel.reconcileServers()
                    Toast.makeText(this@MainActivity, "Connected to ${server.hostname} (${server.ip})", Toast.LENGTH_SHORT).show()
                }
            }
            row.addView(btnConnect)
            binding.layoutDiscoveredServersList.addView(row)
        }
    }

    private fun renderDiscoveredHostButtons() {
        val now = SystemClock.elapsedRealtime()
        ControlChannel.prunePartyHostsAndPeers()
        val hosts = ControlChannel.discoveredPartyHosts.values.filter { (now - it.lastSeenMs) < 6000L }
        val currentKey = hosts.joinToString(";") { "${it.ip}:${it.port}:${it.name}:${it.isExtended}" }
        if (currentKey == lastDiscoveredHostsKey && binding.layoutDiscoveredHostsList.childCount == hosts.size) {
            return
        }
        lastDiscoveredHostsKey = currentKey

        binding.layoutDiscoveredHostsList.removeAllViews()
        if (hosts.isEmpty()) {
            binding.tvPartyDiscoveredHosts.visibility = View.VISIBLE
            binding.tvPartyDiscoveredHosts.text = "Waiting for party hosts... Tap a host below to connect:"
            binding.tvPartyDiscoveredHosts.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_on_surface_variant))
            return
        }

        binding.tvPartyDiscoveredHosts.visibility = View.VISIBLE
        binding.tvPartyDiscoveredHosts.text = "Discovered Active Hosts (${hosts.size}) — Tap to Join:"
        binding.tvPartyDiscoveredHosts.setTextColor(ContextCompat.getColor(this, R.color.m3_primary))

        for (h in hosts) {
            val btn = MaterialButton(this).apply {
                val tag = if (h.isExtended) "Repeater • " else ""
                text = "Join  •  $tag${h.name} (${h.ip}:${h.port})"
                setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_on_tertiary_container))
                strokeWidth = 0
                cornerRadius = (14 * resources.displayMetrics.density).toInt()
                backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(this@MainActivity, R.color.m3_tertiary_container))
                textSize = 12f
                isAllCaps = false
                typeface = android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL)
                setPadding(24, 14, 24, 14)
                val params = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply {
                    bottomMargin = 10
                }
                layoutParams = params
                setOnClickListener {
                    Toast.makeText(this@MainActivity, "Joining ${h.name} (${h.ip})", Toast.LENGTH_SHORT).show()
                    joinPartyHost(h.ip, h.port, h.name)
                }
            }
            binding.layoutDiscoveredHostsList.addView(btn)
        }
    }

    // ------------------------------------------------------------------
    // UI Wiring
    // ------------------------------------------------------------------

    private fun setupUI() {
        suppressSync = true

        // Bitrate spinner with custom dark adapter & selection listener
        val bitrateAdapter = object : ArrayAdapter<String>(
            this,
            android.R.layout.simple_spinner_dropdown_item,
            bitrateValues.map { "$it Kbps" }
        ) {
            override fun getView(position: Int, convertView: View?, parent: android.view.ViewGroup): View {
                val v = super.getView(position, convertView, parent)
                if (v is android.widget.TextView) {
                    v.setTextColor(0xFFE3E6EE.toInt())
                    v.setBackgroundColor(0xFF1D222B.toInt())
                }
                return v
            }

            override fun getDropDownView(position: Int, convertView: View?, parent: android.view.ViewGroup): View {
                val v = super.getDropDownView(position, convertView, parent)
                if (v is android.widget.TextView) {
                    v.setTextColor(0xFFE3E6EE.toInt())
                    v.setBackgroundColor(0xFF1D222B.toInt())
                }
                return v
            }
        }

        val playerBitrateAdapter = object : ArrayAdapter<String>(
            this,
            android.R.layout.simple_spinner_dropdown_item,
            bitrateValues.map { "$it Kbps" }
        ) {
            override fun getView(position: Int, convertView: View?, parent: android.view.ViewGroup): View {
                val v = super.getView(position, convertView, parent)
                if (v is android.widget.TextView) {
                    v.setTextColor(0xFFE3E6EE.toInt())
                    v.setBackgroundColor(0xFF1D222B.toInt())
                }
                return v
            }
            override fun getDropDownView(position: Int, convertView: View?, parent: android.view.ViewGroup): View {
                val v = super.getDropDownView(position, convertView, parent)
                if (v is android.widget.TextView) {
                    v.setTextColor(0xFFE3E6EE.toInt())
                    v.setBackgroundColor(0xFF1D222B.toInt())
                }
                return v
            }
        }
        binding.spPlayerBitrate.adapter = playerBitrateAdapter
        binding.spPlayerBitrate.setSelection(7)

        val makeBitrateListener = { spinner: Spinner ->
            object : android.widget.AdapterView.OnItemSelectedListener {
                override fun onItemSelected(parent: android.widget.AdapterView<*>?, view: View?, position: Int, id: Long) {
                    val expected = spinnerProgrammaticTarget.remove(spinner.id)
                    if (SystemClock.elapsedRealtime() < suppressSpinnerUntilMs || (expected != null && expected == position)) return
                    if (suppressSync || isPartyJoinedActive) return
                    suppressSync = true
                    try {
                        val selectedKbps = bitrateValues.getOrElse(position) { "192" }
                        val expectedKbps = when {
                            binding.rbProfileQuality.isChecked -> "256"
                            binding.rbProfileGaming.isChecked -> "128"
                            binding.rbProfileBalanced.isChecked -> "192"
                            else -> ""
                        }
                        if (expectedKbps.isNotEmpty() && selectedKbps != expectedKbps) {
                            syncServeAndPlaySoundMode("CUSTOM")
                        }
                        setAllBitrateSpinnersProgrammatically(position)
                    } finally {
                        suppressSync = false
                    }
                    onLocalSettingChanged()
                }
                override fun onNothingSelected(parent: android.widget.AdapterView<*>?) {}
            }
        }
        binding.spPlayerBitrate.onItemSelectedListener = makeBitrateListener(binding.spPlayerBitrate)
        spinnerProgrammaticTarget[binding.spPlayerBitrate.id] = 7

        // Buffer target sliders (synchronized across PLAY, SERVE, PARTY HOST, SETTINGS, and PARTY JOIN)
        val bufPrefs = getSharedPreferences("airspeaker_prefs", MODE_PRIVATE)
        val savedBufMode = bufPrefs.getString("buffer_mode", "AUTO") ?: "AUTO"
        val savedTargetMs = quantizeTarget(bufPrefs.getFloat("custom_buffer_ms", 30.0f))
        AudioNative.safeSetTargetBufferMs(savedTargetMs)
        AudioNative.safeSetAutoMode(savedBufMode == "AUTO")
        syncAllBufferModeRadioGroups(savedBufMode)
        syncAllTargetBufferSliders(savedTargetMs)

        val sliderTouchListener = object : com.google.android.material.slider.Slider.OnSliderTouchListener {
            override fun onStartTrackingTouch(slider: com.google.android.material.slider.Slider) {
                isUserDraggingSlider = true
                AudioStreamService.isUiDraggingSlider = true
            }
            override fun onStopTrackingTouch(slider: com.google.android.material.slider.Slider) {
                isUserDraggingSlider = false
                lastLocalSliderReleaseMs = SystemClock.elapsedRealtime()
                AudioStreamService.isUiDraggingSlider = false
                AudioStreamService.lastUiSliderReleaseMs = lastLocalSliderReleaseMs
                flushDebouncedConfigSync()
            }
        }

        val onBufferSliderChanged: (com.google.android.material.slider.Slider, Float, Boolean) -> Unit = { s, value, fromUser ->
            if (fromUser && !suppressSync && !isPartyJoinedActive) {
                val qVal = quantizeTarget(value)
                AudioNative.safeSetTargetBufferMs(qVal)
                AudioNative.safeSetAutoMode(false)
                persistBufferPrefs("CUSTOM", qVal)
                suppressSync = true
                try {
                    syncAllTargetBufferSliders(qVal, fromSlider = s)
                    syncAllBufferModeRadioGroups("CUSTOM")
                    syncServeAndPlaySoundMode("CUSTOM")
                } finally {
                    suppressSync = false
                }
                updateExpectedDelayUI()
                updatePartyJoinHostSettingsCard()
                scheduleDebouncedConfigSync(50L)
            }
        }
        listOf(binding.sliderTargetBuffer, binding.sliderServeTargetBuffer, binding.sliderPartyHostTargetBuffer, binding.sliderSettingsTargetBuffer).forEach { sl ->
            sl.addOnChangeListener { slider, value, fromUser -> onBufferSliderChanged(slider, value, fromUser) }
            sl.addOnSliderTouchListener(sliderTouchListener)
        }

        // Buffer presets radio groups (synchronized across PLAY, SERVE, PARTY HOST, SETTINGS, and PARTY JOIN)
        var updatingBufferGroups = false
        val setupBufferGroup: (android.widget.RadioGroup, Int, Int, Int, Int, Int) -> Unit = { group, lowId, medId, highId, autoId, customId ->
            group.setOnCheckedChangeListener { _, checkedId ->
                if (updatingBufferGroups) return@setOnCheckedChangeListener
                if (isPartyJoinedActive) return@setOnCheckedChangeListener
                updatingBufferGroups = true
                try {
                    val mode = when (checkedId) {
                        lowId -> "LOW"
                        medId -> "MEDIUM"
                        highId -> "HIGH"
                        autoId -> "AUTO"
                        else -> "CUSTOM"
                    }
                    syncAllBufferModeRadioGroups(mode)
                    if (!suppressSync) {
                        when (mode) {
                            "LOW" -> {
                                AudioNative.safeSetTargetBufferMs(20f)
                                AudioNative.safeSetAutoMode(false)
                                syncAllTargetBufferSliders(20f)
                                persistBufferPrefs(mode, 20f)
                            }
                            "MEDIUM" -> {
                                AudioNative.safeSetTargetBufferMs(40f)
                                AudioNative.safeSetAutoMode(false)
                                syncAllTargetBufferSliders(40f)
                                persistBufferPrefs(mode, 40f)
                            }
                            "HIGH" -> {
                                AudioNative.safeSetTargetBufferMs(80f)
                                AudioNative.safeSetAutoMode(false)
                                syncAllTargetBufferSliders(80f)
                                persistBufferPrefs(mode, 80f)
                            }
                            "AUTO" -> {
                                AudioNative.safeSetAutoMode(true)
                                persistBufferPrefs(mode, null)
                            }
                            "CUSTOM" -> {
                                AudioNative.safeSetAutoMode(false)
                                persistBufferPrefs(mode, binding.sliderTargetBuffer.value)
                            }
                        }
                        suppressSync = true
                        try {
                            syncServeAndPlaySoundMode("CUSTOM")
                        } finally {
                            suppressSync = false
                        }
                        onLocalSettingChanged()
                    }
                } finally {
                    updatingBufferGroups = false
                }
            }
        }

        setupBufferGroup(binding.rgBufferMode, R.id.rbBufLow, R.id.rbBufMed, R.id.rbBufHigh, R.id.rbBufAuto, R.id.rbBufCustom)
        setupBufferGroup(binding.rgServeBufferMode, R.id.rbServeBufLow, R.id.rbServeBufMed, R.id.rbServeBufHigh, R.id.rbServeBufAuto, R.id.rbServeBufCustom)
        setupBufferGroup(binding.rgPartyHostBufferMode, R.id.rbPartyHostBufLow, R.id.rbPartyHostBufMed, R.id.rbPartyHostBufHigh, R.id.rbPartyHostBufAuto, R.id.rbPartyHostBufCustom)
        setupBufferGroup(binding.rgSettingsBufferMode, R.id.rbSettingsBufLow, R.id.rbSettingsBufMed, R.id.rbSettingsBufHigh, R.id.rbSettingsBufAuto, R.id.rbSettingsBufCustom)

        // Audio Profile / Focus radio group
        binding.rgAudioProfile.setOnCheckedChangeListener { _, checkedId ->
            if (suppressSync || isPartyJoinedActive) return@setOnCheckedChangeListener
            when (checkedId) {
                R.id.rbProfileQuality -> {
                    suppressSync = true
                    try {
                        syncServeAndPlaySoundMode("QUALITY")
                        currentFrameMs = 10
                        binding.rbPlayerCodecOpus.isChecked = true
                        binding.rbPartyHostCodecOpus.isChecked = true
                        binding.layoutPartyHostBitrate.visibility = View.VISIBLE
                        val idx = bitrateValues.indexOf("256")
                        if (idx >= 0) {
                            setAllBitrateSpinnersProgrammatically(idx)
                        }
                        syncAllBufferModeRadioGroups("HIGH")
                        syncAllTargetBufferSliders(80f)
                        AudioNative.safeSetTargetBufferMs(80f)
                        AudioNative.safeSetAutoMode(false)
                        persistBufferPrefs("HIGH", 80f)
                    } finally {
                        suppressSync = false
                    }
                }
                R.id.rbProfileGaming -> {
                    suppressSync = true
                    try {
                        syncServeAndPlaySoundMode("GAMING")
                        currentFrameMs = 5
                        binding.rbPlayerCodecOpus.isChecked = true
                        binding.rbPartyHostCodecOpus.isChecked = true
                        binding.layoutPartyHostBitrate.visibility = View.VISIBLE
                        val idx = bitrateValues.indexOf("128")
                        if (idx >= 0) {
                            setAllBitrateSpinnersProgrammatically(idx)
                        }
                        syncAllBufferModeRadioGroups("LOW")
                        syncAllTargetBufferSliders(20f)
                        AudioNative.safeSetTargetBufferMs(20f)
                        AudioNative.safeSetAutoMode(false)
                        persistBufferPrefs("LOW", 20f)
                    } finally {
                        suppressSync = false
                    }
                }
                R.id.rbProfileBalanced -> {
                    suppressSync = true
                    try {
                        syncServeAndPlaySoundMode("BALANCED")
                        currentFrameMs = 5
                        binding.rbPlayerCodecOpus.isChecked = true
                        binding.rbPartyHostCodecOpus.isChecked = true
                        binding.layoutPartyHostBitrate.visibility = View.VISIBLE
                        val idx = bitrateValues.indexOf("192")
                        if (idx >= 0) {
                            setAllBitrateSpinnersProgrammatically(idx)
                        }
                        syncAllBufferModeRadioGroups("AUTO")
                        syncAllTargetBufferSliders(30f)
                        AudioNative.safeSetTargetBufferMs(30f)
                        AudioNative.safeSetAutoMode(true)
                        persistBufferPrefs("AUTO", 30f)
                    } finally {
                        suppressSync = false
                    }
                }
                else -> {
                    suppressSync = true
                    try {
                        syncServeAndPlaySoundMode("CUSTOM")
                    } finally {
                        suppressSync = false
                    }
                }
            }
            updateCodecBitrateUiState(binding.rbPlayerCodecOpus.isChecked)
            onLocalSettingChanged()
        }

        // Equalizer dialog triggers
        binding.btnEqualizerPlay.setOnClickListener { showEqualizerDialog("play", "Play Equalizer") }
        binding.btnEqualizerServe.setOnClickListener { showEqualizerDialog("serve", "Serve Outbound Equalizer") }
        binding.btnEqualizerPartyHost.setOnClickListener { showEqualizerDialog("party_host", "Party Host Broadcast Equalizer") }
        binding.btnEqualizerPartyJoin.setOnClickListener { showEqualizerDialog("party_join", "Party Join Equalizer") }
        binding.btnEqualizerUniversal.setOnClickListener { showEqualizerDialog("universal", "Universal Device Equalizer") }

        val eqPrefs = getSharedPreferences("AirSpeakerEQ", MODE_PRIVATE)
        binding.cbUniversalEqServeHost.isChecked = eqPrefs.getBoolean("universal_apply_tx", false)
        binding.cbUniversalEqPlayJoin.isChecked = eqPrefs.getBoolean("universal_apply_rx", false)

        binding.cbUniversalEqServeHost.setOnCheckedChangeListener { _, isChecked ->
            if (suppressUnivEqCb) return@setOnCheckedChangeListener
            val ed = eqPrefs.edit().putBoolean("universal_apply_tx", isChecked)
            if (isChecked) ed.putBoolean("universal_enabled", true)
            ed.apply()
            applyEffectiveEqualizerState()
        }
        binding.cbUniversalEqPlayJoin.setOnCheckedChangeListener { _, isChecked ->
            if (suppressUnivEqCb) return@setOnCheckedChangeListener
            val ed = eqPrefs.edit().putBoolean("universal_apply_rx", isChecked)
            if (isChecked) ed.putBoolean("universal_enabled", true)
            ed.apply()
            applyEffectiveEqualizerState()
        }

        applyEffectiveEqualizerState()
        updateEqButtonLabels()

        // Gain slider & Mute
        try {
            binding.sliderGain.value = quantizeGain(AudioNative.safeGetVolumeGain())
            binding.tvGainValue.text = "${kotlin.math.round(binding.sliderGain.value * 100f).toInt()}%"
        } catch (_: Exception) {}
        binding.sliderGain.addOnChangeListener { _, value, fromUser ->
            if (fromUser && !suppressSync) {
                AudioStreamService.setUserVolumeGain(value)
                binding.tvGainValue.text = "${kotlin.math.round(value * 100f).toInt()}%"
                if (!isPartyJoinedActive) {
                    scheduleDebouncedConfigSync(50L)
                }
            }
        }
        binding.sliderGain.addOnSliderTouchListener(object : com.google.android.material.slider.Slider.OnSliderTouchListener {
            override fun onStartTrackingTouch(slider: com.google.android.material.slider.Slider) {
                isUserDraggingSlider = true
                AudioStreamService.isUiDraggingSlider = true
            }
            override fun onStopTrackingTouch(slider: com.google.android.material.slider.Slider) {
                isUserDraggingSlider = false
                lastLocalSliderReleaseMs = SystemClock.elapsedRealtime()
                AudioStreamService.isUiDraggingSlider = false
                AudioStreamService.lastUiSliderReleaseMs = lastLocalSliderReleaseMs
                if (!isPartyJoinedActive) {
                    flushDebouncedConfigSync()
                }
            }
        })

        binding.btnMuteToggle.setOnClickListener {
            val muted = !AudioStreamService.isUserMuted
            AudioStreamService.setUserMuted(muted)
            binding.btnMuteToggle.text = if (muted) "MUTED" else "MUTE"
            onLocalSettingChanged()
        }

        val applyCodecSelection: (Boolean) -> Unit = { isOpus ->
            suppressSync = true
            try {
                syncServeAndPlaySoundMode("CUSTOM")
                binding.rbPlayerCodecOpus.isChecked = isOpus
                binding.rbPlayerCodecPcm.isChecked = !isOpus
                binding.rbPartyHostCodecOpus.isChecked = isOpus
                binding.rbPartyHostCodecPcm.isChecked = !isOpus
                binding.layoutPartyHostBitrate.visibility = if (isOpus) View.VISIBLE else View.GONE
                updateCodecBitrateUiState(isOpus)
            } finally {
                suppressSync = false
            }
            onLocalSettingChanged()
        }

        binding.rgPlayerCodec.setOnCheckedChangeListener { _, checkedId ->
            if (suppressSync || isPartyJoinedActive) return@setOnCheckedChangeListener
            applyCodecSelection(checkedId == R.id.rbPlayerCodecOpus)
        }
        binding.rgPartyHostCodec.setOnCheckedChangeListener { _, checkedId ->
            val isOpus = (checkedId == binding.rbPartyHostCodecOpus.id)
            binding.layoutPartyHostBitrate.visibility = if (isOpus) View.VISIBLE else View.GONE
            if (suppressSync || isPartyJoinedActive) return@setOnCheckedChangeListener
            applyCodecSelection(isOpus)
        }

        // Serve tab settings & listeners: locked to PCM16
        binding.rbServeCodecPcm16.isChecked = true
        binding.rbServeCodecOpus.isEnabled = false
        binding.rbServeCodecOpus.alpha = 0.45f
        binding.spinnerServeBitrate.isEnabled = false
        binding.spinnerServeBitrate.alpha = 0.45f

        binding.rgServeSoundMode.setOnCheckedChangeListener { _, checkedId ->
            if (suppressSync || isPartyJoinedActive) return@setOnCheckedChangeListener
            if (checkedId == R.id.rbServeCustom) {
                suppressSync = true
                try { syncServeAndPlaySoundMode("CUSTOM") } finally { suppressSync = false }
                onLocalSettingChanged()
                return@setOnCheckedChangeListener
            }
            val (profile, targetBufferMs, bufMode, autoBuf) = when (checkedId) {
                R.id.rbServeGaming -> listOf("GAMING", 20, "LOW", false)
                R.id.rbServeBalanced -> listOf("BALANCED", 30, "AUTO", true)
                else -> listOf("QUALITY", 80, "HIGH", false)
            }
            val tMs = targetBufferMs as Int
            val bMode = bufMode as String
            val isAuto = autoBuf as Boolean
            suppressSync = true
            try {
                syncServeAndPlaySoundMode(profile as String)
                AudioNative.safeSetTargetBufferMs(tMs.toFloat())
                AudioNative.safeSetAutoMode(isAuto)
                syncAllTargetBufferSliders(tMs.toFloat())
                syncAllBufferModeRadioGroups(bMode)
                persistBufferPrefs(bMode, tMs.toFloat())
            } finally {
                suppressSync = false
            }
            onLocalSettingChanged()
        }
        val serveBitrates = listOf("64", "96", "128", "192", "256", "320")
        binding.spinnerServeBitrate.adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, serveBitrates)
        binding.spinnerServeBitrate.setSelection(3) // 192 kbps default
        binding.spinnerServeBitrate.isEnabled = false
        binding.spinnerServeBitrate.alpha = 0.45f

        binding.btnToggleServe.setOnClickListener { toggleServing() }

        val appPrefs = getSharedPreferences("airspeaker_prefs", MODE_PRIVATE)
        suppressSync = true
        try {
            val savedEngine = appPrefs.getString("audio_output_engine", "OBOE_LOW_LATENCY") ?: "OBOE_LOW_LATENCY"
            if (savedEngine == "AUDIOTRACK_STANDARD") {
                binding.rbEngineAudioTrack.isChecked = true
            } else {
                binding.rbEngineOboe.isChecked = true
            }
            binding.switchAudioFx.isChecked = appPrefs.getBoolean("enable_audio_effects", false)
            when (appPrefs.getString("exclusive_audio_mode", "MIX_WITH_OTHERS")) {
                "EXCLUSIVE" -> binding.rbFocusExclusive.isChecked = true
                "ALWAYS_PLAY" -> binding.rbFocusAlways.isChecked = true
                else -> binding.rbFocusMix.isChecked = true
            }
            binding.switchHeadsetDisconnect.isChecked = appPrefs.getBoolean("stop_on_headset_disconnect", false)
        } finally {
            suppressSync = false
        }

        binding.rgOutputEngine.setOnCheckedChangeListener { _, checkedId ->
            if (!suppressSync) {
                val engine = if (checkedId == R.id.rbEngineAudioTrack) "AUDIOTRACK_STANDARD" else "OBOE_LOW_LATENCY"
                appPrefs.edit().putString("audio_output_engine", engine).apply()
                AudioStreamService.instance?.updateOutputEngineLive(engine, binding.switchAudioFx.isChecked)
                onLocalSettingChanged()
            }
        }
        binding.switchAudioFx.setOnCheckedChangeListener { _, isChecked ->
            if (!suppressSync) {
                val engine = if (binding.rbEngineAudioTrack.isChecked) "AUDIOTRACK_STANDARD" else "OBOE_LOW_LATENCY"
                appPrefs.edit().putBoolean("enable_audio_effects", isChecked).apply()
                AudioStreamService.instance?.updateOutputEngineLive(engine, isChecked)
                onLocalSettingChanged()
            }
        }
        val persistFocusAndHeadset = {
            val mode = when (binding.rgExclusiveMode.checkedRadioButtonId) {
                R.id.rbFocusExclusive -> "EXCLUSIVE"
                R.id.rbFocusAlways -> "ALWAYS_PLAY"
                else -> "MIX_WITH_OTHERS"
            }
            val stopDisc = binding.switchHeadsetDisconnect.isChecked
            appPrefs.edit()
                .putString("exclusive_audio_mode", mode)
                .putBoolean("stop_on_headset_disconnect", stopDisc)
                .apply()
            AudioStreamService.instance?.updateLocalFocusAndHeadsetPrefs(mode, stopDisc)
            onLocalSettingChanged()
        }
        binding.rgExclusiveMode.setOnCheckedChangeListener { _, _ -> if (!suppressSync) persistFocusAndHeadset() }
        binding.switchHeadsetDisconnect.setOnCheckedChangeListener { _, _ -> if (!suppressSync) persistFocusAndHeadset() }

        // Party Mode Tab Controls (3-State Chooser -> Host or Join -> Extend)
        binding.btnPartyChooseHost.setOnClickListener {
            showPartyScreen("HOST")
        }

        binding.btnPartyChooseJoin.setOnClickListener {
            showPartyScreen("JOIN")
        }

        binding.btnPartyHostBack.setOnClickListener {
            if (isPartyHostBroadcastActive) {
                isPartyHostBroadcastActive = false
                ControlChannel.isHostingOrExtendingParty = false
                ControlChannel.isExtendingParty = false
                AudioNative.safeSetPartyRelay(false)
                AudioNative.safeSetAllowedSenderIp(ControlChannel.selectedServerIp ?: "", requireMatch = true)
                ControlChannel.sendPartyHostStopAnnouncement()
            }
            if (AudioStreamService.isStreaming && (partyModeScreen == "HOST")) {
                val intent = Intent(this, AudioStreamService::class.java).apply {
                    action = AudioStreamService.ACTION_STOP
                }
                startService(intent)
            }
            if (AudioStreamService.isServing && (partyModeScreen == "HOST")) {
                val intent = Intent(this, AudioStreamService::class.java).apply {
                    action = AudioStreamService.ACTION_STOP_SERVE
                }
                startService(intent)
            }
            refreshServiceButtonState()
            showPartyScreen("CHOOSER")
        }

        binding.btnPartyJoinBack.setOnClickListener {
            AudioNative.safeSetAllowedSenderIp(ControlChannel.selectedServerIp ?: "", requireMatch = true)
            if (isPartyJoinedActive) {
                ControlChannel.sendPartyLeaveAnnouncement(joinedHostIp)
                ControlChannel.isPartyJoinerActive = false
            }
            if (AudioStreamService.isStreaming && partyModeScreen == "JOIN") {
                val intent = Intent(this, AudioStreamService::class.java).apply {
                    action = AudioStreamService.ACTION_STOP
                }
                startService(intent)
            }
            joinedHostIp = ""
            isPartyJoinedActive = false
            isPartyExtendedActive = false
            AudioNative.safeSetPartyRelay(false)
            ControlChannel.isHostingOrExtendingParty = false
            ControlChannel.isExtendingParty = false
            binding.layoutPartyExtendCard.visibility = View.GONE
            binding.layoutExtendDetails.visibility = View.GONE
            binding.btnTogglePartyJoin.visibility = View.GONE
            showPartyScreen("CHOOSER")
        }

        binding.btnRescanPartyHosts.setOnClickListener {
            startPreStreamDiscoveryIfNeeded()
            ControlChannel.sendPartyDiscoverProbe()
            ControlChannel.sendPreStreamBeacon()
            lastDiscoveredHostsKey = ""
            renderDiscoveredHostButtons()
            Toast.makeText(this, "Scanning for party hosts...", Toast.LENGTH_SHORT).show()
        }

        binding.btnToggleExtendParty.setOnClickListener {
            isPartyExtendedActive = !isPartyExtendedActive
            ControlChannel.isExtendingParty = isPartyExtendedActive
            ControlChannel.isHostingOrExtendingParty = isPartyExtendedActive
            AudioNative.safeSetPartyRelay(isPartyExtendedActive)
            if (isPartyExtendedActive) {
                AudioNative.safeSetPartyPeers(ControlChannel.partyPeerIps.toTypedArray())
                updateExtendedQrCode()
                binding.layoutExtendDetails.visibility = View.VISIBLE
                binding.btnToggleExtendParty.text = "Stop Extending Party"
                binding.btnToggleExtendParty.setTextColor(ContextCompat.getColor(this, R.color.m3_error))
                binding.btnToggleExtendParty.strokeColor = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.m3_error))
            } else {
                binding.layoutExtendDetails.visibility = View.GONE
                binding.btnToggleExtendParty.text = "Extend Party"
                binding.btnToggleExtendParty.setTextColor(ContextCompat.getColor(this, R.color.m3_primary))
                binding.btnToggleExtendParty.strokeColor = ColorStateList.valueOf(ContextCompat.getColor(this, R.color.m3_primary))
            }
            updateStatsUI()
        }

        binding.btnRefreshHostIpQr.setOnClickListener {
            updateHostQrCode()
            Toast.makeText(this, "Refreshed Host IP & QR Code", Toast.LENGTH_SHORT).show()
        }

        binding.cbPartyBroadcastInternal.setOnCheckedChangeListener { _, isChecked ->
            if (isChecked) {
                binding.tvPartyHostModeHint.text = "Internal audio mode: capturing and broadcasting this phone's playback."
                binding.rbPartyHostCodecPcm.isChecked = true
                binding.rbPartyHostCodecOpus.isEnabled = false
                binding.rbPartyHostCodecOpus.alpha = 0.45f
            } else {
                binding.tvPartyHostModeHint.text = "Relay mode: stream from PC to this phone's IP to feed the party."
                binding.rbPartyHostCodecOpus.isEnabled = true
                binding.rbPartyHostCodecOpus.alpha = 1.0f
            }
        }

        binding.btnTogglePartyHost.setOnClickListener {
            if (isPartyHostBroadcastActive) {
                isPartyHostBroadcastActive = false
                ControlChannel.isHostingOrExtendingParty = false
                ControlChannel.isExtendingParty = false
                AudioNative.safeSetPartyRelay(false)
                AudioNative.safeSetAllowedSenderIp(ControlChannel.selectedServerIp ?: "", requireMatch = true)
                ControlChannel.sendPartyHostStopAnnouncement()
                if (AudioStreamService.isStreaming) {
                    val intent = Intent(this, AudioStreamService::class.java).apply {
                        action = AudioStreamService.ACTION_STOP
                    }
                    startService(intent)
                }
                if (AudioStreamService.isServing) {
                    val intent = Intent(this, AudioStreamService::class.java).apply {
                        action = AudioStreamService.ACTION_STOP_SERVE
                    }
                    startService(intent)
                }
            } else {
                isPartyJoinedActive = false
                ControlChannel.isPartyJoinerActive = false
                ControlChannel.joinedPartyHostIp = null
                isPartyHostBroadcastActive = true
                ControlChannel.isHostingOrExtendingParty = true
                ControlChannel.isExtendingParty = false
                AudioNative.safeSetPartyRelay(true)
                AudioNative.safeSetPartyPeers(ControlChannel.partyPeerIps.toTypedArray())
                AudioNative.safeSetAllowedSenderIp("", requireMatch = false)
                ControlChannel.sendPreStreamBeacon()
                if (binding.cbPartyBroadcastInternal.isChecked) {
                    if (AudioStreamService.isServing) {
                        AudioStreamService.internalAudioStreamerInstance?.updateTargetIp("0.0.0.0")
                    } else {
                        toggleServing()
                    }
                } else if (!AudioStreamService.isStreaming) {
                    lastServiceStartTimeMs = SystemClock.elapsedRealtime()
                    stopPreStreamDiscovery()
                    val intent = Intent(this, AudioStreamService::class.java).apply {
                        action = AudioStreamService.ACTION_START
                        putExtra(AudioStreamService.EXTRA_AUDIO_ENGINE, if (binding.rbEngineAudioTrack.isChecked) "AUDIOTRACK_STANDARD" else "OBOE_LOW_LATENCY")
                        putExtra(AudioStreamService.EXTRA_AUDIO_FX, binding.switchAudioFx.isChecked)
                    }
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        startForegroundService(intent)
                    } else {
                        startService(intent)
                    }
                }
            }
            applyEffectiveEqualizerState()
            refreshServiceButtonState()
        }

        binding.btnTogglePartyJoin.setOnClickListener {
            if (isPartyJoinedActive || AudioStreamService.isStreaming) {
                ControlChannel.sendPartyLeaveAnnouncement(joinedHostIp)
                ControlChannel.isPartyJoinerActive = false
                joinedHostIp = ""
                isPartyJoinedActive = false
                isPartyExtendedActive = false
                ControlChannel.isHostingOrExtendingParty = false
                ControlChannel.isExtendingParty = false
                AudioNative.safeSetPartyRelay(false)
                AudioNative.safeSetAllowedSenderIp(ControlChannel.selectedServerIp ?: "", requireMatch = true)
                binding.layoutPartyExtendCard.visibility = View.GONE
                binding.layoutExtendDetails.visibility = View.GONE
                binding.btnTogglePartyJoin.visibility = View.GONE
                binding.tvPartyJoinStatus.text = "PARTY JOINER: Standby (Scan QR or tap an active host above)"
                if (AudioStreamService.isStreaming) {
                    val intent = Intent(this, AudioStreamService::class.java).apply {
                        action = AudioStreamService.ACTION_STOP
                    }
                    startService(intent)
                }
            } else {
                if (joinedHostIp.isEmpty()) {
                    val firstHost = ControlChannel.discoveredPartyHosts.values.firstOrNull()
                    if (firstHost != null) {
                        joinedHostIp = firstHost.ip
                        joinedHostPort = firstHost.port
                    }
                }
                if (joinedHostIp.isEmpty()) {
                    launchQrScanner()
                    return@setOnClickListener
                }
                binding.etPcIp.setText(joinedHostIp)
                ControlChannel.lastKnownPcIp = joinedHostIp
                ControlChannel.partyPeerIps.clear()
                AudioNative.safeSetPartyPeers(emptyArray())
                AudioNative.safeSetAllowedSenderIp(joinedHostIp, requireMatch = true)
                ControlChannel.isPartyJoinerActive = true
                ControlChannel.sendPartyJoinAnnouncement(joinedHostIp)
                lastJoinKeepAliveMs = SystemClock.elapsedRealtime()

                isPartyJoinedActive = true
                val isExtend = isPartyExtendedActive
                ControlChannel.isExtendingParty = isExtend
                ControlChannel.isHostingOrExtendingParty = isExtend
                AudioNative.safeSetPartyRelay(isExtend)
                if (isExtend) {
                    AudioNative.safeSetPartyPeers(ControlChannel.partyPeerIps.toTypedArray())
                }

                binding.layoutPartyExtendCard.visibility = View.VISIBLE
                binding.btnTogglePartyJoin.visibility = View.VISIBLE
                binding.btnTogglePartyJoin.text = "Leave Party"
                binding.tvPartyJoinStatus.text = "PARTY JOINER: Connected to $joinedHostIp:$joinedHostPort • Playing in sync"

                (AudioStreamService.activeControlChannel ?: preStreamDiscoveryChannel)?.sendConfigRequest(joinedHostIp)
                lastServiceStartTimeMs = SystemClock.elapsedRealtime()
                stopPreStreamDiscovery()
                applyEffectiveEqualizerState()
                val intent = Intent(this, AudioStreamService::class.java).apply {
                    action = AudioStreamService.ACTION_START
                    putExtra(AudioStreamService.EXTRA_AUDIO_ENGINE, if (binding.rbEngineAudioTrack.isChecked) "AUDIOTRACK_STANDARD" else "OBOE_LOW_LATENCY")
                    putExtra(AudioStreamService.EXTRA_AUDIO_FX, binding.switchAudioFx.isChecked)
                    putExtra(AudioStreamService.EXTRA_AUDIO_PORT, joinedHostPort)
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    startForegroundService(intent)
                } else {
                    startService(intent)
                }
            }
            applyEffectiveEqualizerState()
            refreshServiceButtonState()
        }

        binding.btnRefreshExtendIp.setOnClickListener {
            updateExtendedQrCode()
            Toast.makeText(this, "Refreshed Extended IP & QR Code", Toast.LENGTH_SHORT).show()
        }

        binding.tvPartyDiscoveredHosts.setOnClickListener {
            val now = SystemClock.elapsedRealtime()
            val hosts = ControlChannel.discoveredPartyHosts.values.filter { (now - it.lastSeenMs) < 6000L }
            if (hosts.isEmpty()) {
                Toast.makeText(this, "No active Party Hosts discovered yet.", Toast.LENGTH_SHORT).show()
            } else if (hosts.size == 1) {
                val h = hosts.first()
                joinedHostIp = h.ip
                joinedHostPort = h.port
                Toast.makeText(this, "Selected: ${h.name} (${h.ip})", Toast.LENGTH_SHORT).show()
                binding.tvPartyJoinStatus.text = "PARTY JOINER: Selected host ${h.name} (${h.ip}:${h.port})"
            } else {
                val hostList = hosts.toList()
                val items = hostList.map { "${if (it.isExtended) "Repeater • " else ""}${it.name} — ${it.ip}:${it.port}" }.toTypedArray()
                MaterialAlertDialogBuilder(this)
                    .setTitle("Select Discovered Party Host")
                    .setItems(items) { _, which ->
                        val selected = hostList[which]
                        joinedHostIp = selected.ip
                        joinedHostPort = selected.port
                        Toast.makeText(this, "Selected: ${selected.name} (${selected.ip})", Toast.LENGTH_SHORT).show()
                        binding.tvPartyJoinStatus.text = "PARTY JOINER: Selected host ${selected.name} (${selected.ip}:${selected.port})"
                    }
                    .setNegativeButton("Cancel", null)
                    .show()
            }
        }

        binding.btnScanPartyQrCamera.setOnClickListener {
            launchQrScanner()
        }

        binding.btnScanPartyQrCameraLarge.setOnClickListener {
            launchQrScanner()
        }

        // Host Codec & Bitrate Controls (listener already wired above via applyCodecSelection)
        binding.layoutPartyHostBitrate.visibility = if (binding.rbPartyHostCodecOpus.isChecked) View.VISIBLE else View.GONE

        val hostBitrateAdapter = object : ArrayAdapter<String>(
            this,
            android.R.layout.simple_spinner_dropdown_item,
            bitrateValues.map { "$it Kbps" }
        ) {
            override fun getView(position: Int, convertView: View?, parent: android.view.ViewGroup): View {
                return (super.getView(position, convertView, parent) as TextView).apply {
                    setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_primary))
                    textSize = 12f
                    typeface = android.graphics.Typeface.MONOSPACE
                }
            }
            override fun getDropDownView(position: Int, convertView: View?, parent: android.view.ViewGroup): View {
                return (super.getDropDownView(position, convertView, parent) as TextView).apply {
                    setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_on_surface))
                    setBackgroundColor(0xFF1D222B.toInt())
                    textSize = 12f
                    typeface = android.graphics.Typeface.MONOSPACE
                }
            }
        }
        binding.spinnerPartyHostBitrate.adapter = hostBitrateAdapter
        setAllBitrateSpinnersProgrammatically(7)
        binding.spinnerPartyHostBitrate.onItemSelectedListener = makeBitrateListener(binding.spinnerPartyHostBitrate)
        spinnerProgrammaticTarget[binding.spinnerPartyHostBitrate.id] = 7

        binding.btnAddPartyPeer.setOnClickListener {
            val raw = binding.etPartyPeerIp.text?.toString()?.trim().orEmpty()
            val (ip, _) = parseHostIpFromUri(raw)
            if (ip.isNotEmpty() && !ControlChannel.partyPeerIps.contains(ip)) {
                ControlChannel.partyPeerIps.add(ip)
                ControlChannel.manualPartyPeerIps.add(ip)
                AudioNative.safeSetPartyPeers(ControlChannel.partyPeerIps.toTypedArray())
                binding.etPartyPeerIp.text?.clear()
                updateStatsUI()
            }
        }
        binding.btnClearPartyPeers.setOnClickListener {
            val toKick = ControlChannel.partyPeerIps.toList()
            ControlChannel.partyPeerIps.clear()
            ControlChannel.manualPartyPeerIps.clear()
            ControlChannel.partyPeerLastSeen.clear()
            AudioNative.safeSetPartyPeers(emptyArray())
            for (peerIp in toKick) {
                ControlChannel.sendPartyKick(peerIp, "Removed by party host")
            }
            updateStatsUI()
        }

        // Help button
        binding.btnHelp.setOnClickListener { showHelpDialog() }
        updateExpectedDelayUI()

        // Start / Stop Player Button (Strictly Normal 1-to-1 Stream: Relaying is OFF)
        binding.btnToggleStream.setOnClickListener {
            if (AudioStreamService.isStreaming) {
                if (isPartyHostBroadcastActive && !AudioStreamService.isServing) {
                    isPartyHostBroadcastActive = false
                    ControlChannel.isHostingOrExtendingParty = false
                    ControlChannel.isExtendingParty = false
                    AudioNative.safeSetPartyRelay(false)
                    ControlChannel.sendPartyHostStopAnnouncement()
                    applyEffectiveEqualizerState()
                }
                val intent = Intent(this, AudioStreamService::class.java).apply {
                    action = AudioStreamService.ACTION_STOP
                }
                startService(intent)
                handler.postDelayed({
                    if (!AudioStreamService.isStreaming && !AudioStreamService.isServing) {
                        startPreStreamDiscoveryIfNeeded()
                    }
                    refreshServiceButtonState()
                }, 500L)
            } else {
                val lockedIp = ControlChannel.selectedServerIp
                if (lockedIp.isNullOrBlank()) {
                    Toast.makeText(
                        this,
                        "Select a server from Available Servers above (or enter PC IP) first",
                        Toast.LENGTH_LONG
                    ).show()
                    return@setOnClickListener
                }
                val allowedIps = (listOf(lockedIp) + (ControlChannel.discoveredServers[lockedIp]?.allIps ?: emptyList()))
                    .distinct()
                    .joinToString(",")
                AudioNative.safeSetAllowedSenderIp(allowedIps, requireMatch = true)
                AudioStreamService.setUserVolumeGain(binding.sliderGain.value)
                isPartyJoinedActive = false
                isPartyExtendedActive = false
                isPartyHostBroadcastActive = false
                ControlChannel.isPartyJoinerActive = false
                ControlChannel.joinedPartyHostIp = null
                AudioNative.safeSetPartyRelay(false)
                ControlChannel.isHostingOrExtendingParty = false
                ControlChannel.isExtendingParty = false
                (AudioStreamService.activeControlChannel ?: preStreamDiscoveryChannel)?.sendConfigRequest(lockedIp)
                lastServiceStartTimeMs = SystemClock.elapsedRealtime()
                stopPreStreamDiscovery()
                applyEffectiveEqualizerState()
                val listenPort = binding.etPhoneListenPort.text.toString().trim().toIntOrNull() ?: 5004
                val intent = Intent(this, AudioStreamService::class.java).apply {
                    action = AudioStreamService.ACTION_START
                    putExtra(AudioStreamService.EXTRA_AUDIO_ENGINE, if (binding.rbEngineAudioTrack.isChecked) "AUDIOTRACK_STANDARD" else "OBOE_LOW_LATENCY")
                    putExtra(AudioStreamService.EXTRA_AUDIO_FX, binding.switchAudioFx.isChecked)
                    putExtra(AudioStreamService.EXTRA_AUDIO_PORT, listenPort)
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    startForegroundService(intent)
                } else {
                    startService(intent)
                }
            }
            handler.postDelayed({ refreshServiceButtonState() }, 200L)
        }

        // Load and persist port preferences
        val portPrefs = getSharedPreferences("airspeaker_prefs", MODE_PRIVATE)
        val savedListenPort = portPrefs.getInt("phone_listen_port", 5004)
        val savedPcPort = portPrefs.getInt("pc_port", 5004)
        val savedServeTargetPort = portPrefs.getInt("serve_target_port", 5004)

        binding.etPhoneListenPort.setText(savedListenPort.toString())
        binding.etPcPort.setText(savedPcPort.toString())
        binding.etServeTargetPort.setText(savedServeTargetPort.toString())
        ControlChannel.configuredAudioPort = savedListenPort

        binding.btnApplyPhonePort.setOnClickListener {
            val p = binding.etPhoneListenPort.text.toString().trim().toIntOrNull() ?: 5004
            val validPort = p.coerceIn(1024, 65535)
            binding.etPhoneListenPort.setText(validPort.toString())
            ControlChannel.configuredAudioPort = validPort
            AudioStreamService.activeControlChannel?.audioPort = validPort
            preStreamDiscoveryChannel?.audioPort = validPort
            ControlChannel.sendPreStreamBeacon()
            getSharedPreferences("airspeaker_prefs", MODE_PRIVATE).edit()
                .putInt("phone_listen_port", validPort)
                .apply()
            Toast.makeText(this, "Phone listen port set to $validPort", Toast.LENGTH_SHORT).show()
            if (AudioStreamService.isStreaming && !isPartyJoinedActive) {
                val stopIntent = Intent(this, AudioStreamService::class.java).apply {
                    action = AudioStreamService.ACTION_STOP
                }
                startService(stopIntent)
                handler.postDelayed({
                    val startIntent = Intent(this, AudioStreamService::class.java).apply {
                        action = AudioStreamService.ACTION_START
                        putExtra(AudioStreamService.EXTRA_AUDIO_ENGINE, if (binding.rbEngineAudioTrack.isChecked) "AUDIOTRACK_STANDARD" else "OBOE_LOW_LATENCY")
                        putExtra(AudioStreamService.EXTRA_AUDIO_FX, binding.switchAudioFx.isChecked)
                        putExtra(AudioStreamService.EXTRA_AUDIO_PORT, validPort)
                    }
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                        startForegroundService(startIntent)
                    } else {
                        startService(startIntent)
                    }
                }, 300L)
            }
        }

        binding.btnCopyPhoneIpPort.setOnClickListener {
            val primaryIp = ControlChannel.getPreferredHostIp()
            val port = binding.etPhoneListenPort.text.toString().trim().toIntOrNull() ?: 5004
            val textToCopy = "$primaryIp:$port"
            val clipboard = getSystemService(Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
            clipboard.setPrimaryClip(android.content.ClipData.newPlainText("AirSpeaker IP:Port", textToCopy))
            Toast.makeText(this, "Copied $textToCopy", Toast.LENGTH_SHORT).show()
        }

        binding.btnSetServeTargetIp.setOnClickListener {
            val targetIp = binding.etServeTargetIp.text.toString().trim()
            val targetPort = binding.etServeTargetPort.text.toString().trim().toIntOrNull() ?: 5004
            getSharedPreferences("airspeaker_prefs", MODE_PRIVATE).edit()
                .putInt("serve_target_port", targetPort)
                .apply()
            if (targetIp.isNotBlank()) {
                AudioStreamService.internalAudioStreamerInstance?.updateTargetIp(targetIp)
            }
            AudioStreamService.internalAudioStreamerInstance?.updateTargetPort(targetPort)
            Toast.makeText(this, "Target set: $targetIp:$targetPort", Toast.LENGTH_SHORT).show()
        }

        // Connect manual PC IP
        val applyManualPcIp = {
            var manualIp = binding.etPcIp.text.toString().trim()
            val pcPort = binding.etPcPort.text.toString().trim().toIntOrNull() ?: 5004
            getSharedPreferences("airspeaker_prefs", MODE_PRIVATE).edit()
                .putInt("pc_port", pcPort)
                .apply()
            for (prefix in listOf("http://", "https://", "udp://")) {
                if (manualIp.startsWith(prefix, ignoreCase = true)) {
                    manualIp = manualIp.substring(prefix.length).trim()
                }
            }
            manualIp = manualIp.substringBefore("/").substringBefore(":").trim()
            val ch = AudioStreamService.activeControlChannel ?: preStreamDiscoveryChannel
            if (manualIp.isNotEmpty() && ch?.isOwnLocalIp(manualIp) != true) {
                binding.etPcIp.setText(manualIp)
                binding.etServeTargetIp.setText(manualIp)
                userEditedPcIp = manualIp
                ControlChannel.selectServer(manualIp, manual = true)
                ch?.setActivePcIp(manualIp)
                ch?.sendConfigRequest(manualIp)
                AudioStreamService.internalAudioStreamerInstance?.updateTargetIp(manualIp)
                AudioStreamService.internalAudioStreamerInstance?.updateTargetPort(pcPort)
                binding.etPcIp.clearFocus()
                val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as? android.view.inputmethod.InputMethodManager
                imm?.hideSoftInputFromWindow(binding.etPcIp.windowToken, 0)
                onLocalSettingChanged()
            } else {
                userEditedPcIp = null
                binding.etPcIp.setText("")
                unlockServerSelection()
            }
        }
        binding.btnConnectPcIp.setOnClickListener { applyManualPcIp() }
        binding.btnUnlockServerPicker.setOnClickListener { unlockServerSelection() }
        binding.etPcIp.setOnEditorActionListener { _, _, _ ->
            applyManualPcIp()
            true
        }

        binding.btnBatteryOpt.setOnClickListener { requestBatteryOptimizationExemption() }
        binding.btnRefreshIps.setOnClickListener { refreshLocalIps() }
        binding.btnSettingsAdvancedToggle.setOnClickListener {
            settingsAdvancedExpanded = !settingsAdvancedExpanded
            binding.layoutSettingsAdvancedContent.visibility = if (settingsAdvancedExpanded) View.VISIBLE else View.GONE
            binding.btnSettingsAdvancedToggle.text = if (settingsAdvancedExpanded) {
                "▾  Advanced (Engine, Ports, Network)"
            } else {
                "▸  Advanced (Engine, Ports, Network)"
            }
        }

        val shaStr = if (BuildConfig.BUILD_SHA != "dev") " (${BuildConfig.BUILD_SHA})" else ""
        binding.tvAppVersion.text = "AirSpeaker v${BuildConfig.VERSION_NAME}$shaStr"
        updateSyncBadge("disconnected")
        AudioStreamService.recordPreStreamSync(localRev, null, localSessionId, buildCurrentConfigJson(bumpRev = false))
        binding.btnCheckForUpdates.setOnClickListener {
            performUpdateCheck(isManual = true)
        }
                binding.btnDownloadUpdate.setOnClickListener {
            latestUpdateInfo?.let { startInAppUpdateDownload(it) }
        }
        binding.btnInstallUpdateNow.setOnClickListener {
            downloadedUpdateUri?.let { UpdateChecker.launchApkInstall(this, it) }
        }
        binding.btnSeeUpdateInFiles.setOnClickListener {
            UpdateChecker.openDownloadsAirSpeakerFolder(this)
        }
        binding.btnCancelUpdateDownload.setOnClickListener {
            cancelUpdateDownloadFlag.set(true)
            binding.tvUpdateStatus.text = "Cancelling download..."
        }

        updateCodecBitrateUiState(binding.rbPlayerCodecOpus.isChecked)
        showPartyScreen("CHOOSER")
        binding.root.post { suppressSync = false }
    }

    private fun performUpdateCheck(isManual: Boolean) {
        if (isManual) {
            binding.tvUpdateStatus.visibility = View.VISIBLE
            binding.tvUpdateStatus.text = "Checking for updates..."
            binding.btnCheckForUpdates.isEnabled = false
        }
        UpdateChecker.checkForUpdates(
            this,
            isManual,
            onError = { errMsg ->
                if (isManual) {
                    binding.btnCheckForUpdates.isEnabled = true
                    binding.btnDownloadUpdate.visibility = View.GONE
                    binding.tvUpdateStatus.visibility = View.VISIBLE
                    binding.tvUpdateStatus.text = errMsg
                }
            }
        ) { info ->
            if (isManual) {
                binding.btnCheckForUpdates.isEnabled = true
            }
            if (info != null && info.isAvailable) {
                latestUpdateInfo = info
                downloadedUpdateUri = null
                binding.layoutUpdateCompleteActions.visibility = View.GONE
                binding.btnDownloadUpdate.visibility = View.VISIBLE
                binding.btnDownloadUpdate.text = "⬇ DOWNLOAD UPDATE (${info.displayVersion})"
                binding.tvUpdateStatus.visibility = View.VISIBLE
                binding.tvUpdateStatus.text = "Update available: ${info.displayVersion} (Downloads/AirSpeaker)"
                showUpdateDialog(info)
            } else if (isManual) {
                binding.btnDownloadUpdate.visibility = View.GONE
                binding.tvUpdateStatus.visibility = View.VISIBLE
                binding.tvUpdateStatus.text = "AirSpeaker is up to date."
                MaterialAlertDialogBuilder(this)
                    .setTitle("Up to Date")
                    .setMessage("AirSpeaker v${BuildConfig.VERSION_NAME} is currently up to date.")
                    .setPositiveButton("OK", null)
                    .show()
            }
        }
    }

    private fun showUpdateDialog(info: UpdateChecker.UpdateInfo) {
        if (isFinishing || isDestroyed) return
        val builder = MaterialAlertDialogBuilder(this)
        builder.setTitle("⬆ Update Available")
        builder.setMessage("AirSpeaker ${info.displayVersion} is now available!\n\nDownload directly into Downloads/AirSpeaker?")
        builder.setPositiveButton("Download Update") { _, _ ->
            selectTab(3)
            startInAppUpdateDownload(info)
        }
        builder.setNeutralButton("Later", null)
        builder.setNegativeButton("Skip") { _, _ ->
            UpdateChecker.skipUpdate(this, info.updateId)
        }
        builder.show()
    }

    private fun startInAppUpdateDownload(info: UpdateChecker.UpdateInfo) {
        cancelUpdateDownloadFlag.set(false)
        downloadedUpdateUri = null
        binding.btnDownloadUpdate.visibility = View.GONE
        binding.layoutUpdateCompleteActions.visibility = View.GONE
        binding.layoutUpdateDownload.visibility = View.VISIBLE
        binding.pbUpdateDownload.isIndeterminate = false
        binding.pbUpdateDownload.progress = 0
        binding.tvUpdateProgress.text = "Starting download..."
        binding.tvUpdateStatus.visibility = View.VISIBLE
        binding.tvUpdateStatus.text = "Downloading ${info.fileName} to Downloads/AirSpeaker..."

        UpdateChecker.downloadApkToDownloads(
            context = applicationContext,
            info = info,
            cancelFlag = cancelUpdateDownloadFlag,
            onProgress = { downloaded, total, speed ->
                if (isFinishing || isDestroyed) return@downloadApkToDownloads
                val pct = if (total > 0) ((downloaded * 100) / total).toInt().coerceIn(0, 100) else 0
                val totalText = if (total > 0) UpdateChecker.formatBytes(total) else "??"
                val progText = "${UpdateChecker.formatBytes(downloaded)} / $totalText ($pct%) • ${UpdateChecker.formatSpeed(speed)}"
                binding.pbUpdateDownload.isIndeterminate = (total <= 0)
                if (total > 0) binding.pbUpdateDownload.progress = pct
                binding.tvUpdateProgress.text = progText
            },
            onComplete = { apkUri, displayPath ->
                if (isFinishing || isDestroyed) return@downloadApkToDownloads
                downloadedUpdateUri = apkUri
                binding.layoutUpdateDownload.visibility = View.GONE
                binding.btnDownloadUpdate.visibility = View.GONE
                binding.tvUpdateStatus.visibility = View.VISIBLE
                binding.tvUpdateStatus.text = "✔ Saved to $displayPath"
                binding.layoutUpdateCompleteActions.visibility = View.VISIBLE

                MaterialAlertDialogBuilder(this)
                    .setTitle("✔ Download Complete")
                    .setMessage("Update saved to:\n$displayPath")
                    .setPositiveButton("Install Now") { _, _ ->
                        UpdateChecker.launchApkInstall(this@MainActivity, apkUri)
                    }
                    .setNeutralButton("See in Files") { _, _ ->
                        UpdateChecker.openDownloadsAirSpeakerFolder(this@MainActivity)
                    }
                    .setNegativeButton("Done", null)
                    .show()
            },
            onError = { exc ->
                if (isFinishing || isDestroyed) return@downloadApkToDownloads
                binding.layoutUpdateDownload.visibility = View.GONE
                if (latestUpdateInfo != null) {
                    binding.btnDownloadUpdate.visibility = View.VISIBLE
                }
                val msg = if (exc is InterruptedException) "Download cancelled." else "Download failed: ${exc.message}"
                binding.tvUpdateStatus.visibility = View.VISIBLE
                binding.tvUpdateStatus.text = msg
                Toast.makeText(this@MainActivity, msg, Toast.LENGTH_SHORT).show()
            }
        )
    }

    // ------------------------------------------------------------------
    // Settings Synchronization (Two-Way)
    // ------------------------------------------------------------------

    private fun buildCurrentConfigJson(bumpRev: Boolean = true): JSONObject {
        if (bumpRev) {
            localRev++
            val syncId = ((System.currentTimeMillis() xor (localRev.toLong() shl 12) xor localSessionId.toLong()) and 0x7FFFFFFFL).toInt()
            lastSyncId = syncId
        }
        binding.tvSyncRev.text = "Sync Rev: $localRev"
        val isHost = isPartyHostBroadcastActive
        return JSONObject().apply {
            put("type", "CONFIG_SYNC")
            put("session_id", localSessionId)
            put("rev", localRev)
            put("sync_id", lastSyncId)
            put("direction", if (AudioStreamService.isServing) "PHONE_TO_PC" else "PC_TO_PHONE")
            put("pc_source", "SYSTEM_AUDIO")
            put("phone_source", "INTERNAL_AUDIO")
            put("audio_profile", when (binding.rgAudioProfile.checkedRadioButtonId) {
                R.id.rbProfileQuality -> "QUALITY"
                R.id.rbProfileGaming -> "GAMING"
                R.id.rbProfileBalanced -> "BALANCED"
                else -> "CUSTOM"
            })
            put("codec", if (binding.rbPlayerCodecOpus.isChecked) 1 else 0)
            put("opus_bitrate_kbps", bitrateValues.getOrElse(binding.spPlayerBitrate.selectedItemPosition) { "192" }.toInt())
            put("frame_ms", currentFrameMs)
            put("buffer_mode", when (binding.rgBufferMode.checkedRadioButtonId) {
                R.id.rbBufLow -> "LOW"
                R.id.rbBufMed -> "MEDIUM"
                R.id.rbBufHigh -> "HIGH"
                R.id.rbBufAuto -> "AUTO"
                else -> "CUSTOM"
            })
            put("custom_buffer_ms", binding.sliderTargetBuffer.value.toDouble())
            put("auto_buffer", binding.rbBufAuto.isChecked)
            put("volume_gain", binding.sliderGain.value.toDouble())
            put("muted", AudioStreamService.isUserMuted)
            put("device", ControlChannel.getPhoneModelName())
            put("audio_output_engine", if (binding.rbEngineAudioTrack.isChecked) "AUDIOTRACK_STANDARD" else "OBOE_LOW_LATENCY")
            put("enable_audio_effects", binding.switchAudioFx.isChecked)
            put("exclusive_audio_mode", when (binding.rgExclusiveMode.checkedRadioButtonId) {
                R.id.rbFocusExclusive -> "EXCLUSIVE"
                R.id.rbFocusAlways -> "ALWAYS_PLAY"
                else -> "MIX_WITH_OTHERS"
            })
            put("stop_on_headset_disconnect", binding.switchHeadsetDisconnect.isChecked)
            put("party_mode", isHost || isPartyExtendedActive)
            put("is_party_host", isHost)
            put("party_host_sync", isHost)
        }
    }

    private fun pushConfigSyncToPeers(peers: List<String>) {
        if (peers.isEmpty()) return
        val json = buildCurrentConfigJson()
        AudioStreamService.markLocalConfigSent(localRev, lastSyncId, json)
        val ch = AudioStreamService.activeControlChannel ?: preStreamDiscoveryChannel
        if (ch != null) {
            ch.sendConfigSync(json, targetIp = null, extraTargets = peers)
        } else {
            val payload = json.toString().toByteArray(Charsets.UTF_8)
            Thread({
                try {
                    java.net.DatagramSocket().use { sock ->
                        for (attempt in 0..1) {
                            if (attempt == 1) Thread.sleep(80)
                            for (p in peers) {
                                try {
                                    sock.send(java.net.DatagramPacket(payload, payload.size, java.net.InetAddress.getByName(p), 5005))
                                } catch (_: Exception) {}
                            }
                        }
                    }
                } catch (_: Exception) {}
            }, "PartyHostConfigSyncSender").start()
        }
    }

    private fun onLocalSettingChanged() {
        if (suppressSync) return
        updateExpectedDelayUI()
        updatePartyJoinHostSettingsCard()

        // Party Joiners cannot change Host bitrate, buffer size, or target delay
        if (isPartyJoinedActive) return

        val json = buildCurrentConfigJson()
        AudioStreamService.markLocalConfigSent(localRev, lastSyncId, json)

        val lowLatency = binding.rbEngineOboe.isChecked && !binding.switchAudioFx.isChecked
        AudioNative.safeSetLowLatencyMode(lowLatency)

        val isHost = isPartyHostBroadcastActive
        val extraPeers = if (isHost) ControlChannel.partyPeerIps.toList() else emptyList()
        val serveTargetIp = AudioStreamService.internalAudioStreamerInstance?.getTargetIp()
            ?.trim()
            ?.takeIf { it.isNotBlank() && it != "0.0.0.0" && it != "255.255.255.255" && !ControlChannel.isOwnLocalIp(it) }
            ?: binding.etServeTargetIp.text?.toString()?.trim()
                ?.takeIf { it.isNotBlank() && it != "0.0.0.0" && it != "255.255.255.255" && !ControlChannel.isOwnLocalIp(it) }
        val playTargetIp = ControlChannel.selectedServerIp
            ?.trim()
            ?.takeIf { it.isNotBlank() && !ControlChannel.isOwnLocalIp(it) }
            ?: userEditedPcIp?.trim()?.takeIf { it.isNotBlank() && !ControlChannel.isOwnLocalIp(it) }
            ?: binding.etPcIp.text?.toString()?.trim()?.takeIf { it.isNotBlank() && !ControlChannel.isOwnLocalIp(it) }
            ?: AudioStreamService.activeControlChannel?.getActivePcIp()?.trim()?.takeIf { it.isNotBlank() && !ControlChannel.isOwnLocalIp(it) }
            ?: AudioNative.nativeGetSenderIp()?.trim()?.takeIf { it.isNotBlank() && !ControlChannel.isOwnLocalIp(it) }

        val targets = if (isHost) {
            extraPeers.distinct()
        } else {
            val dests = mutableListOf<String>()
            if ((AudioStreamService.isStreaming || !AudioStreamService.isServing) && !playTargetIp.isNullOrBlank()) {
                dests.add(playTargetIp)
            }
            if (AudioStreamService.isServing && !serveTargetIp.isNullOrBlank() && !dests.contains(serveTargetIp)) {
                dests.add(serveTargetIp)
            }
            dests
        }

        val ch = AudioStreamService.activeControlChannel ?: preStreamDiscoveryChannel
        if (ch != null) {
            if (isHost) {
                ch.sendConfigSync(json, targetIp = null, extraTargets = targets)
            } else if (targets.size <= 1) {
                ch.sendConfigSync(json, targetIp = targets.firstOrNull(), extraTargets = emptyList())
            } else {
                ch.sendConfigSync(json, targetIp = targets.first(), extraTargets = targets.drop(1))
            }
        } else if (targets.isNotEmpty()) {
            if (!isHost && !AudioStreamService.isServing && !playTargetIp.isNullOrBlank()) {
                json.put("target_server_ip", playTargetIp)
            }
            val payload = json.toString().toByteArray(Charsets.UTF_8)
            Thread({
                try {
                    java.net.DatagramSocket().use { sock ->
                        for (attempt in 0..1) {
                            if (attempt == 1) Thread.sleep(80)
                            for (t in targets) {
                                try {
                                    sock.send(java.net.DatagramPacket(payload, payload.size, java.net.InetAddress.getByName(t), 5005))
                                } catch (_: Exception) {}
                            }
                        }
                    }
                } catch (e: Exception) {
                    Log.w("MainActivity", "Fallback sendConfigSync error: ${e.message}")
                }
            }, "FallbackConfigSyncSender").start()
        }
        if (targets.isNotEmpty()) {
            updateSyncBadge("sending")
        }
    }

    private fun applyIncomingConfigSync(json: JSONObject, fromCache: Boolean = false) {
        val senderIp = json.optString("_sender_ip", "")
        val validatedByService = json.optBoolean("_validated_by_service", false)
        val forceSync = json.optBoolean("force_sync", false)
        if (!fromCache && !validatedByService) {
            // Party Host ignores joiner CONFIG_SYNC overrides
            if (isPartyHostBroadcastActive) {
                if (ControlChannel.partyPeerIps.contains(senderIp) || json.optBoolean("party_join", false) || !json.optBoolean("is_party_host", false)) {
                    return
                }
            }
            // Party Joiner only accepts CONFIG_SYNC from its joined Host
            if (isPartyJoinedActive && joinedHostIp.isNotEmpty() && senderIp.isNotEmpty() && senderIp != joinedHostIp) {
                return
            }
            if (!isPartyJoinedActive) {
                val targetSrvIp = json.optString("target_server_ip", "").trim()
                if (targetSrvIp.isNotEmpty() && !ControlChannel.isOwnLocalIp(targetSrvIp)) {
                    return
                }
                val targetedUs = targetSrvIp.isNotEmpty() && ControlChannel.isOwnLocalIp(targetSrvIp)
                val matchesPlay = ControlChannel.matchesSelectedServer(senderIp)
                val matchesServe = AudioStreamService.isServing &&
                    (targetedUs || senderIp == AudioStreamService.internalAudioStreamerInstance?.getTargetIp())
                if (!matchesPlay && !matchesServe) {
                    return
                }
            }
        }

        val incomingRev = json.optInt("rev", 0)
        val incomingSyncId = if (json.has("sync_id")) json.getInt("sync_id") else null
        val incomingSessionId = if (json.has("session_id")) json.getInt("session_id") else null

        if (!fromCache) {
            if (!validatedByService) {
                if (incomingSyncId != null && seenSyncIds.contains(incomingSyncId)) {
                    return
                }
                if (incomingSessionId != null) {
                    val lastSessRev = lastAppliedRevBySession[incomingSessionId] ?: 0
                    if (incomingRev <= lastSessRev && !forceSync) return
                    lastAppliedRevBySession[incomingSessionId] = incomingRev
                } else if (incomingSyncId != null) {
                    if (incomingRev < localRev && !forceSync) return
                } else if (incomingRev <= localRev && !forceSync) {
                    return
                }
                AudioStreamService.recordPreStreamSync(incomingRev, incomingSyncId, incomingSessionId, json)
            } else if (incomingSessionId != null) {
                val lastSessRev = lastAppliedRevBySession[incomingSessionId] ?: 0
                if (incomingRev > lastSessRev || forceSync) {
                    lastAppliedRevBySession[incomingSessionId] = incomingRev
                }
            }
            if (incomingSyncId != null) {
                if (!seenSyncIds.contains(incomingSyncId)) {
                    if (seenSyncIds.size >= 32) seenSyncIds.removeFirst()
                    seenSyncIds.addLast(incomingSyncId)
                }
                lastSyncId = incomingSyncId
            }
        }

        val isHostSync = json.optBoolean("party_host_sync", false) || json.optBoolean("is_party_host", false)
        val sliderProtected = !isPartyJoinedActive && (
            isUserDraggingSlider ||
                binding.sliderTargetBuffer.isPressed ||
                binding.sliderServeTargetBuffer.isPressed ||
                binding.sliderPartyHostTargetBuffer.isPressed ||
                binding.sliderSettingsTargetBuffer.isPressed ||
                binding.sliderGain.isPressed ||
                (SystemClock.elapsedRealtime() - lastLocalSliderReleaseMs) < 350L
        )

        suppressSync = true
        try {
            localRev = maxOf(localRev, incomingRev)
            binding.tvSyncRev.text = "Sync Rev: $localRev"

            if (!sliderProtected) {
                var syncedMode: String? = null
                var syncedBufMs: Float? = null
                if (json.has("custom_buffer_ms")) {
                    val buf = quantizeTarget(json.getDouble("custom_buffer_ms").toFloat())
                    syncAllTargetBufferSliders(buf)
                    AudioNative.safeSetTargetBufferMs(buf)
                    syncedBufMs = buf
                }
                if (json.has("buffer_mode")) {
                    val mode = when (json.getString("buffer_mode")) {
                        "LOW" -> "LOW"
                        "MEDIUM" -> "MEDIUM"
                        "HIGH" -> "HIGH"
                        "AUTO" -> "AUTO"
                        else -> "CUSTOM"
                    }
                    syncAllBufferModeRadioGroups(mode)
                    syncedMode = mode
                    if (!json.has("custom_buffer_ms")) {
                        val mappedMs = when (mode) {
                            "LOW" -> 20f
                            "MEDIUM" -> 40f
                            "HIGH" -> 80f
                            else -> null
                        }
                        if (mappedMs != null) {
                            syncAllTargetBufferSliders(mappedMs)
                            AudioNative.safeSetTargetBufferMs(mappedMs)
                            syncedBufMs = mappedMs
                        }
                    }
                }
                if (json.has("auto_buffer")) {
                    AudioNative.safeSetAutoMode(json.getBoolean("auto_buffer"))
                } else if (json.has("buffer_mode")) {
                    AudioNative.safeSetAutoMode(json.getString("buffer_mode") == "AUTO")
                }
                if (syncedMode != null || syncedBufMs != null) {
                    persistBufferPrefs(syncedMode, syncedBufMs)
                }
                // Party Joiners keep their own local volume & mute independent from Host
                if (!(isPartyJoinedActive && isHostSync)) {
                    if (json.has("volume_gain")) {
                        val g = json.getDouble("volume_gain").toFloat().coerceIn(0f, 2f)
                        val qGain = quantizeGain(g)
                        try {
                            binding.sliderGain.value = qGain
                            binding.tvGainValue.text = "${kotlin.math.round(qGain * 100f).toInt()}%"
                        } catch (e: Exception) {
                            Log.w("AirSpeaker", "Could not set sliderGain value: ${e.message}")
                        }
                        AudioStreamService.setUserVolumeGain(g)
                    }
                    if (json.has("muted")) {
                        val m = json.getBoolean("muted")
                        AudioStreamService.setUserMuted(m)
                        binding.btnMuteToggle.text = if (m) "MUTED" else "MUTE"
                    }
                }
            }
            if (json.has("audio_profile")) {
                syncServeAndPlaySoundMode(json.getString("audio_profile"))
            }
            if (json.has("codec")) {
                val isOpus = (json.getInt("codec") == 1)
                binding.rbPlayerCodecOpus.isChecked = isOpus
                binding.rbPlayerCodecPcm.isChecked = !isOpus
                binding.rbPartyHostCodecOpus.isChecked = isOpus
                binding.rbPartyHostCodecPcm.isChecked = !isOpus
                binding.layoutPartyHostBitrate.visibility = if (isOpus) View.VISIBLE else View.GONE
            }
            if (json.has("opus_bitrate_kbps")) {
                val kbps = json.getInt("opus_bitrate_kbps").toString()
                val idx = bitrateValues.indexOf(kbps)
                if (idx >= 0) {
                    setAllBitrateSpinnersProgrammatically(idx)
                }
            }
            if (json.has("frame_ms")) {
                currentFrameMs = json.getInt("frame_ms")
            }
            updateCodecBitrateUiState(binding.rbPlayerCodecOpus.isChecked)
            updateExpectedDelayUI()
            updatePartyJoinHostSettingsCard()

            if (json.has("pc_streaming")) {
                pcStreamingHintActive = json.optBoolean("pc_streaming", false)
            }
            if (!fromCache) {
                val srcName = json.optString("pc_name", "").ifBlank { json.optString("device", "") }
                updateSyncBadge("synced", srcName)
            }
        } finally {
            suppressSync = false
        }
    }

    // ------------------------------------------------------------------
    // Telemetry & UI Refresh
    // ------------------------------------------------------------------

    private fun toggleServing() {
        if (AudioStreamService.isServing) {
            val intent = Intent(this, AudioStreamService::class.java).apply {
                action = AudioStreamService.ACTION_STOP_SERVE
            }
            startService(intent)
            handler.postDelayed({
                if (!AudioStreamService.isStreaming && !AudioStreamService.isServing) {
                    startPreStreamDiscoveryIfNeeded()
                }
                refreshServiceButtonState()
            }, 500L)
        } else {
            awaitingMediaProjectionResult = true
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                launchMediaProjectionCapture()
            } else {
                recordAudioPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
            }
        }
        handler.postDelayed({ refreshServiceButtonState() }, 200L)
    }

    private fun refreshServiceButtonState() {
        val lPort = ControlChannel.configuredAudioPort
        val sPort = binding.etServeTargetPort.text?.toString()?.trim()?.toIntOrNull() ?: 5004
        val hostStarting = awaitingMediaProjectionResult ||
            (SystemClock.elapsedRealtime() - lastServiceStartTimeMs) < 2000L
        if (isPartyHostBroadcastActive && !hostStarting &&
            !AudioStreamService.isStreaming && !AudioStreamService.isServing
        ) {
            isPartyHostBroadcastActive = false
            ControlChannel.isHostingOrExtendingParty = isPartyExtendedActive
            ControlChannel.isExtendingParty = isPartyExtendedActive
            AudioNative.safeSetPartyRelay(isPartyExtendedActive)
            ControlChannel.sendPartyHostStopAnnouncement()
            applyEffectiveEqualizerState()
        }

        val hostBroadcastActive = isPartyHostBroadcastActive &&
            (AudioStreamService.isStreaming || AudioStreamService.isServing)

        val errBg = ContextCompat.getColor(this, R.color.m3_error_container)
        val errFg = ContextCompat.getColor(this, R.color.m3_on_error_container)
        val priBg = ContextCompat.getColor(this, R.color.m3_primary_container)
        val priFg = ContextCompat.getColor(this, R.color.m3_on_primary_container)
        val terBg = ContextCompat.getColor(this, R.color.m3_tertiary_container)
        val terFg = ContextCompat.getColor(this, R.color.m3_on_tertiary_container)

        if (AudioStreamService.isStreaming) {
            binding.btnToggleStream.text = "Stop Speaker Player"
            binding.btnToggleStream.setTextColor(errFg)
            binding.btnToggleStream.backgroundTintList = ColorStateList.valueOf(errBg)
            binding.btnToggleStream.strokeWidth = 0
            if (!hostBroadcastActive) {
                binding.btnTogglePartyJoin.text = if (isPartyExtendedActive) {
                    "Stop Extending & Leave Party"
                } else {
                    "Leave Party"
                }
                binding.btnTogglePartyJoin.setTextColor(errFg)
                binding.btnTogglePartyJoin.backgroundTintList = ColorStateList.valueOf(errBg)
                binding.btnTogglePartyJoin.strokeWidth = 0
            }
        } else {
            binding.btnToggleStream.text = "Start Speaker Player"
            binding.btnToggleStream.setTextColor(priFg)
            binding.btnToggleStream.backgroundTintList = ColorStateList.valueOf(priBg)
            binding.btnToggleStream.strokeWidth = 0
            binding.btnTogglePartyJoin.text = if (isPartyExtendedActive) "Join & Extend Party" else "Join Party Stream"
            binding.btnTogglePartyJoin.setTextColor(priFg)
            binding.btnTogglePartyJoin.backgroundTintList = ColorStateList.valueOf(priBg)
            binding.btnTogglePartyJoin.strokeWidth = 0
        }

        if (hostBroadcastActive || isPartyHostBroadcastActive) {
            binding.btnTogglePartyHost.text = "Stop Party Broadcast"
            binding.btnTogglePartyHost.setTextColor(errFg)
            binding.btnTogglePartyHost.backgroundTintList = ColorStateList.valueOf(errBg)
            binding.btnTogglePartyHost.strokeWidth = 0
        } else {
            binding.btnTogglePartyHost.text = "Start Party Broadcast"
            binding.btnTogglePartyHost.setTextColor(priFg)
            binding.btnTogglePartyHost.backgroundTintList = ColorStateList.valueOf(priBg)
            binding.btnTogglePartyHost.strokeWidth = 0
        }

        if (AudioStreamService.isServing) {
            binding.btnToggleServe.text = "Stop Serving Audio"
            binding.btnToggleServe.setTextColor(errFg)
            binding.btnToggleServe.backgroundTintList = ColorStateList.valueOf(errBg)
            binding.btnToggleServe.strokeWidth = 0
            binding.tvServeStatus.text = "Streaming Internal Audio (Port $sPort)"
            binding.tvServeStatus.setTextColor(terFg)
            val pps = AudioStreamService.internalAudioStreamerInstance?.txPps?.get() ?: 0
            binding.tvServePps.text = "TX PPS: $pps pps"
            val peak = AudioStreamService.internalAudioStreamerInstance?.peakLevel?.get() ?: 0.0f
            binding.pbServeLevel.progress = (peak * 100).toInt().coerceIn(0, 100)
        } else {
            binding.btnToggleServe.text = "Start Serving Audio"
            binding.btnToggleServe.setTextColor(terFg)
            binding.btnToggleServe.backgroundTintList = ColorStateList.valueOf(terBg)
            binding.btnToggleServe.strokeWidth = 0
            binding.tvServeStatus.text = "Audio Sender: Ready (Port $sPort)"
            binding.tvServeStatus.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_on_surface_variant))
            binding.tvServePps.text = "TX PPS: 0 pps"
            binding.pbServeLevel.progress = 0
        }

        val statusParts = mutableListOf<String>()
        if (AudioStreamService.isStreaming) {
            val backendTag = AudioStreamService.activeBackendLabel
            statusParts.add("Play ($backendTag)")
        }
        if (AudioStreamService.isServing) statusParts.add("Serve (Port $sPort)")
        if (statusParts.isEmpty()) {
            if (pcStreamingHintActive) {
                binding.tvStatus.text = "PC is streaming — Tap Start Speaker Player"
                binding.tvStatus.setTextColor(ContextCompat.getColor(this, R.color.m3_primary))
            } else {
                binding.tvStatus.text = "Ready • Port $lPort"
                binding.tvStatus.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_on_surface_variant))
            }
        } else {
            binding.tvStatus.text = "Active • " + statusParts.joinToString(" | ")
            binding.tvStatus.setTextColor(ContextCompat.getColor(this, R.color.m3_tertiary))
        }
    }

    private fun updateStatsUI() {
        refreshServiceButtonState()
        ControlChannel.reconcileServers()
        try {
            val stats = AudioNative.getStats()
            val safeBuffer = if (stats.bufferMs.isFinite()) stats.bufferMs else 0f
            val target = quantizeTarget(stats.targetMs)
            val (estTotal, _) = computeExpectedDelayMs()
            val servePpsNow = AudioStreamService.internalAudioStreamerInstance?.txPps?.get() ?: 0
            val servePeakNow = AudioStreamService.internalAudioStreamerInstance?.peakLevel?.get() ?: 0f
            val activeServeBuf = if (safeBuffer > 0.1f) {
                safeBuffer
            } else if (AudioStreamService.isServing && servePpsNow > 0) {
                target + (servePeakNow * 5.0f)
            } else {
                0f
            }
            when (currentTabIndex) {
                0 -> binding.latencyGraph.pushSample(safeBuffer, target, estTotal.toFloat())
                1 -> binding.latencyGraphServe.pushSample(activeServeBuf, target, estTotal.toFloat())
                2 -> {
                    if (partyModeScreen == "HOST") {
                        binding.latencyGraphPartyHost.pushSample(activeServeBuf, target, estTotal.toFloat())
                    } else if (partyModeScreen == "JOIN") {
                        binding.latencyGraphPartyJoin.pushSample(safeBuffer, target, estTotal.toFloat())
                    }
                }
            }

            binding.tvBufferLevel.text = String.format("%.1f ms", safeBuffer)
            val targetText = if (target % 1f == 0f) "${target.toInt()} ms" else String.format(java.util.Locale.US, "%.1f ms", target)
            binding.tvActiveTarget.text = targetText
            // Section 9: Do not mutate Material Slider with callback telemetry values
            val adv = AudioNative.getAdvancedStats()
            binding.tvPps.text = "${stats.rxPps} pps"
            binding.tvUnderruns.text = "${stats.underruns} (drift:${adv.intentionalDriftDrops})"
            binding.tvLostPackets.text = "${stats.lostPackets}"
            binding.tvLatePackets.text = "${stats.latePackets}"
            binding.tvCodec.text = if (stats.codec == 1) "Opus" else "PCM16"

            // Once-per-second advanced telemetry logging
            val currentTimeMs = SystemClock.elapsedRealtime()
            if (currentTimeMs - lastAdvLogTime >= 1000L) {
                lastAdvLogTime = currentTimeMs
                Log.d("NativeStats", "Telemetry: buffer=${adv.bufferMs}ms target=${adv.targetMs}ms underruns=${adv.underruns} lost=${adv.lostPackets} late=${adv.latePackets} dup=${adv.duplicatePackets} concealed=${adv.concealedPackets} driftDrops=${adv.intentionalDriftDrops} pktQueueDrops=${adv.packetQueueOverflowDrops} ringDrops=${adv.pcmRingOverflowDrops} ringUnderruns=${adv.pcmRingUnderrunFrames} availFrames=${adv.pcmRingAvailableFrames} avgCbMicros=${String.format(java.util.Locale.US, "%.1f", adv.callbackAverageMicros)} maxCbMicros=${adv.callbackMaxMicros} misses=${adv.callbackDeadlineMisses} pps=${String.format(java.util.Locale.US, "%.1f", adv.rxPps)}")
            }

            val lockedIp = ControlChannel.selectedServerIp?.takeIf { !ControlChannel.isOwnLocalIp(it) }
            val pcName = lockedIp?.let { ip ->
                ControlChannel.discoveredServers[ip]?.hostname ?: ControlChannel.lastKnownPcName
            } ?: "PC"
            val lastPcSeen = AudioStreamService.activeControlChannel?.lastPcSeenElapsedMs
                ?: preStreamDiscoveryChannel?.lastPcSeenElapsedMs
                ?: 0L
            val isConnected = !lockedIp.isNullOrBlank() && (
                stats.rxPps > 0 ||
                ControlChannel.discoveredServers.containsKey(lockedIp) ||
                (lastPcSeen > 0 && (SystemClock.elapsedRealtime() - lastPcSeen) < 6000L)
            )
            binding.tvConnectedDeviceTitle.text = if (!lockedIp.isNullOrBlank()) {
                if (isConnected) "💻 Connected to: $pcName ($lockedIp)"
                else "💻 Selected: $pcName ($lockedIp) — Waiting..."
            } else {
                "💻 Not connected — select a server below"
            }
            val partyPeers = ControlChannel.partyPeerIps.size
            val primaryIp = ControlChannel.getPreferredHostIp()
            val listenPort = binding.etPhoneListenPort.text.toString().trim().ifBlank { "5004" }
            binding.tvConnectedDeviceSub.text = if (partyPeers > 0) {
                "📱 $primaryIp:$listenPort (${ControlChannel.getPhoneModelName()}) • 🎉 Party: $partyPeers peer(s)"
            } else {
                "📱 This Phone: $primaryIp:$listenPort (${ControlChannel.getPhoneModelName()})"
            }
            binding.tvServeThisPhoneIp.text = "📱 This Phone: $primaryIp:$listenPort (${ControlChannel.getPhoneModelName()})"

            // Party Tab UI Status & Peers List
            val isExtend = isPartyExtendedActive

            // Update Host joiners list with 1-click Kick controls
            val sortedPeers = ControlChannel.partyPeerIps.toList().sorted()
            val peerKey = sortedPeers.joinToString(",")
            if (sortedPeers.isEmpty()) {
                binding.tvPartyHostPeersList.visibility = View.VISIBLE
                binding.tvPartyHostPeersList.text = "Waiting for devices to join..."
            } else {
                binding.tvPartyHostPeersList.visibility = View.VISIBLE
                binding.tvPartyHostPeersList.text = "Connected Joiners ($partyPeers)"
            }
            if (peerKey != lastPartyJoinerKey || binding.layoutPartyHostPeersContainer.childCount != sortedPeers.size) {
                lastPartyJoinerKey = peerKey
                binding.layoutPartyHostPeersContainer.removeAllViews()
                val density = resources.displayMetrics.density
                for (peerIp in sortedPeers) {
                    val row = LinearLayout(this).apply {
                        orientation = LinearLayout.HORIZONTAL
                        gravity = android.view.Gravity.CENTER_VERTICAL
                        background = ContextCompat.getDrawable(this@MainActivity, R.drawable.bg_m3_input)
                        val padH = (10 * density).toInt()
                        val padV = (6 * density).toInt()
                        setPadding(padH, padV, padH, padV)
                        layoutParams = LinearLayout.LayoutParams(
                            LinearLayout.LayoutParams.MATCH_PARENT,
                            LinearLayout.LayoutParams.WRAP_CONTENT
                        ).apply { bottomMargin = (6 * density).toInt() }
                    }
                    val lbl = android.widget.TextView(this).apply {
                        text = "$peerIp:5004"
                        setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_on_surface))
                        textSize = 12f
                        typeface = android.graphics.Typeface.MONOSPACE
                        layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                    }
                    val kickBtn = MaterialButton(this).apply {
                        text = "Kick"
                        isAllCaps = false
                        textSize = 11f
                        setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_error))
                        backgroundTintList = ColorStateList.valueOf(ContextCompat.getColor(this@MainActivity, R.color.m3_error_container))
                        cornerRadius = (10 * density).toInt()
                        strokeWidth = 0
                        minWidth = 0
                        minHeight = 0
                        insetTop = 0
                        insetBottom = 0
                        setPadding((12 * density).toInt(), (6 * density).toInt(), (12 * density).toInt(), (6 * density).toInt())
                        setOnClickListener {
                            ControlChannel.partyPeerIps.remove(peerIp)
                            ControlChannel.manualPartyPeerIps.remove(peerIp)
                            ControlChannel.partyPeerLastSeen.remove(peerIp)
                            AudioNative.safeSetPartyPeers(ControlChannel.partyPeerIps.toTypedArray())
                            ControlChannel.sendPartyKick(peerIp, "Removed by party host")
                            updateStatsUI()
                        }
                    }
                    row.addView(lbl)
                    row.addView(kickBtn)
                    binding.layoutPartyHostPeersContainer.addView(row)
                }
            }

            // Update Extended Peers list
            if (isExtend) {
                val extPeers = ControlChannel.partyPeerIps
                if (extPeers.isNotEmpty()) {
                    val sbExt = StringBuilder("📡 Connected Downstream Devices (${extPeers.size}):\n")
                    for ((idx, peerIp) in extPeers.withIndex()) {
                        sbExt.append("   #${idx + 1}  $peerIp:5004  •  RELAYING\n")
                    }
                    binding.tvExtendedPeersList.text = sbExt.toString().trimEnd()
                } else {
                    binding.tvExtendedPeersList.text = "Extended Party Peers: Waiting for friends to scan your QR..."
                }
            }

            // Prune disconnected joiners/hosts unconditionally in HOST mode as well as JOIN mode
            if (partyModeScreen == "HOST" || isPartyHostBroadcastActive || isPartyExtendedActive) {
                ControlChannel.prunePartyHostsAndPeers()
            }
            // Update Discovered Hosts list
            if (partyModeScreen == "JOIN") {
                renderDiscoveredHostButtons()
            }

            // Party Joiner keep-alive re-announcement every 3s so the Host keeps this Joiner registered
            val nowMs = SystemClock.elapsedRealtime()
            if (isPartyJoinedActive && AudioStreamService.isStreaming && (nowMs - lastJoinKeepAliveMs >= 3000L)) {
                lastJoinKeepAliveMs = nowMs
                val hIp = if (joinedHostIp.isNotEmpty()) joinedHostIp else ControlChannel.lastKnownPcIp.orEmpty()
                if (hIp.isNotEmpty()) {
                    val (parsedHostIp, _) = parseHostIpFromUri(hIp)
                    if (parsedHostIp.isNotEmpty()) {
                        ControlChannel.sendPartyJoinAnnouncement(parsedHostIp)
                    }
                }
            }

            // Update Joiner status
            val joinStarting = (SystemClock.elapsedRealtime() - lastServiceStartTimeMs) < 2000L
            if (isPartyJoinedActive && (AudioStreamService.isStreaming || joinStarting)) {
                val hIp = if (joinedHostIp.isNotEmpty()) joinedHostIp else lockedIp.orEmpty()
                val extSuffix = if (isExtend) " • Re-broadcasting to extended peers" else ""
                binding.tvPartyJoinStatus.text = "PARTY JOINER: Connected to $hIp:$joinedHostPort • Playing host sound in sync$extSuffix"
                binding.tvPartyJoinStatus.setTextColor(ContextCompat.getColor(this, R.color.m3_tertiary))
                binding.layoutPartyExtendCard.visibility = View.VISIBLE
                binding.btnTogglePartyJoin.visibility = View.VISIBLE
                binding.btnTogglePartyJoin.text = "Leave Party"
            } else {
                if (isPartyJoinedActive && !joinStarting && !AudioStreamService.isStreaming) {
                    isPartyJoinedActive = false
                    isPartyExtendedActive = false
                    ControlChannel.isPartyJoinerActive = false
                    ControlChannel.isExtendingParty = false
                    ControlChannel.isHostingOrExtendingParty = isPartyHostBroadcastActive
                    AudioNative.safeSetPartyRelay(isPartyHostBroadcastActive)
                    if (joinedHostIp.isNotEmpty()) {
                        ControlChannel.sendPartyLeaveAnnouncement(joinedHostIp)
                    }
                    binding.layoutPartyExtendCard.visibility = View.GONE
                    binding.layoutExtendDetails.visibility = View.GONE
                    applyEffectiveEqualizerState()
                }
                binding.tvPartyJoinStatus.text = "PARTY JOINER: Standby (Scan QR or tap an active host above)"
                binding.tvPartyJoinStatus.setTextColor(ContextCompat.getColor(this@MainActivity, R.color.m3_on_surface_variant))
                binding.btnTogglePartyJoin.visibility = View.GONE
            }

            // Serve TX PPS
            val servePps = AudioStreamService.internalAudioStreamerInstance?.txPps?.get() ?: 0
            binding.tvServePps.text = "TX PPS: $servePps pps"

            // Keep mute button text synced with native engine mute state
            binding.btnMuteToggle.text = if (AudioStreamService.isUserMuted) "MUTED" else "MUTE"

        } catch (e: Exception) {
            Log.e("AirSpeaker", "updateStatsUI error", e)
        }
    }

    private fun refreshBatteryOptimizationStatus() {
        try {
            val powerManager = getSystemService(Context.POWER_SERVICE) as PowerManager
            val isIgnoring = powerManager.isIgnoringBatteryOptimizations(packageName)
            if (isIgnoring) {
                binding.btnBatteryOpt.text = "BATTERY OPTIMIZATION: EXEMPT (OK)"
                binding.btnBatteryOpt.isEnabled = false
            } else {
                binding.btnBatteryOpt.text = "REQUEST BATTERY EXEMPTION (RECOMMENDED)"
                binding.btnBatteryOpt.isEnabled = true
            }
        } catch (_: Exception) {}
    }

    private fun requestBatteryOptimizationExemption() {
        try {
            val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                data = Uri.parse("package:$packageName")
            }
            startActivity(intent)
        } catch (_: Exception) {}
    }

    private fun refreshLocalIps() {
        val sb = StringBuilder()
        try {
            val interfaces = NetworkInterface.getNetworkInterfaces()
            while (interfaces.hasMoreElements()) {
                val iface = interfaces.nextElement()
                if (iface.isLoopback || !iface.isUp) continue
                val name = iface.name
                val lower = name.lowercase()
                if (lower.startsWith("rmnet") || lower.startsWith("ccmni") || lower.startsWith("dummy")) {
                    continue
                }
                val addresses = iface.inetAddresses
                while (addresses.hasMoreElements()) {
                    val addr = addresses.nextElement()
                    if (!addr.isLoopbackAddress && addr is Inet4Address) {
                        sb.append(String.format("%-10s : %s\n", name, addr.hostAddress))
                    }
                }
            }
        } catch (e: Exception) {
            sb.append("Error reading network interfaces: ${e.message}")
        }
        if (sb.isEmpty()) sb.append("No active Wi-Fi / Hotspot / Tether IPv4 found")
        binding.tvIpList.text = sb.toString().trimEnd()
    }

    private fun checkPermissions() {
        val permissions = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                permissions.add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        if (permissions.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, permissions.toTypedArray(), 100)
        }
    }
}
