package com.hasan.airspeaker

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.media.audiofx.AudioEffect
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject

class AudioStreamService : Service() {

    companion object {
        const val TAG = "AudioStreamService"
        const val ACTION_START = "com.hasan.airspeaker.START"
        const val ACTION_STOP = "com.hasan.airspeaker.STOP"
        const val ACTION_START_SERVE = "com.hasan.airspeaker.START_SERVE"
        const val ACTION_STOP_SERVE = "com.hasan.airspeaker.STOP_SERVE"
        const val ACTION_STATE_CHANGED = "com.hasan.airspeaker.STATE_CHANGED"
        const val ACTION_CONFIG_SYNC_RECEIVED = "com.hasan.airspeaker.CONFIG_SYNC"

        const val EXTRA_STREAMING = "streaming"
        const val EXTRA_SERVING = "serving"
        const val EXTRA_CONFIG_JSON = "config_json"
        const val EXTRA_TARGET_IP = "target_ip"
        const val EXTRA_TARGET_PORT = "target_port"
        const val EXTRA_AUDIO_ENGINE = "extra_audio_engine"
        const val EXTRA_AUDIO_FX = "extra_audio_fx"
        const val EXTRA_AUDIO_PORT = "extra_audio_port"
        const val EXTRA_RESULT_CODE = "extra_result_code"
        const val EXTRA_RESULT_DATA = "extra_result_data"

        const val CHANNEL_ID = "AirSpeakerServiceChannel"
        const val NOTIFICATION_ID = 1001

        var isStreaming = false
            private set

        var isServing = false
            private set

        var internalAudioStreamerInstance: InternalAudioStreamer? = null
            private set

        var activeControlChannel: ControlChannel? = null
            private set

        var instance: AudioStreamService? = null
            private set

        @Volatile var isBluetoothRouteActive: Boolean = false
            private set

        @Volatile var activeBackendLabel: String = "OBOE"
            private set

        @Volatile var isUserMuted: Boolean = false
            private set

        @Volatile var isUiDraggingSlider: Boolean = false
        @Volatile var lastUiSliderReleaseMs: Long = 0L

        fun setUserVolumeGain(gain: Float) {
            val clamped = gain.coerceIn(0f, 2f)
            instance?.savedVolumeGain = clamped
            AudioNative.safeSetVolumeGain(clamped)
        }

        fun setUserMuted(muted: Boolean) {
            isUserMuted = muted
            val svc = instance
            if (svc != null) {
                svc.userMuted = muted
                if (!muted) {
                    svc.pausedByHeadset = false
                    svc.pausedByFocus = false
                }
                svc.applyEffectiveMuteAndGain()
            } else {
                AudioNative.safeSetMuted(muted)
            }
        }

        private var lastServiceConfigRev = 0
        private val seenServiceSyncIds = ArrayDeque<Int>(32)
        private val lastServiceRevBySession = HashMap<Int, Int>()
        private var latestMergedConfig: JSONObject? = null

        @Synchronized
        fun getLatestConfigRev(): Int = lastServiceConfigRev

        @Synchronized
        fun getLatestSyncedConfig(): JSONObject? = latestMergedConfig?.let { JSONObject(it.toString()) }

        @Synchronized
        private fun cacheMergedConfig(json: JSONObject) {
            val merged = latestMergedConfig ?: JSONObject()
            val keys = json.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                merged.put(k, json.get(k))
            }
            latestMergedConfig = merged
        }

        @Synchronized
        fun markLocalConfigSent(rev: Int, syncId: Int, json: JSONObject? = null) {
            if (rev > lastServiceConfigRev) {
                lastServiceConfigRev = rev
            }
            if (seenServiceSyncIds.size >= 32) {
                seenServiceSyncIds.removeFirst()
            }
            seenServiceSyncIds.addLast(syncId)
            if (json != null) {
                cacheMergedConfig(json)
            }
        }

        @Synchronized
        fun recordPreStreamSync(rev: Int, syncId: Int?, sessionId: Int?, json: JSONObject) {
            if (syncId != null && !seenServiceSyncIds.contains(syncId)) {
                if (seenServiceSyncIds.size >= 32) seenServiceSyncIds.removeFirst()
                seenServiceSyncIds.addLast(syncId)
            }
            if (sessionId != null) {
                val prev = lastServiceRevBySession[sessionId] ?: 0
                if (rev > prev || json.optBoolean("force_sync", false)) {
                    lastServiceRevBySession[sessionId] = rev
                }
            }
            lastServiceConfigRev = maxOf(lastServiceConfigRev, rev)
            cacheMergedConfig(json)
        }
    }

    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var audioManager: AudioManager? = null
    private var audioFocusRequest: AudioFocusRequest? = null

    private var internalStreamer: InternalAudioStreamer? = null
    private var exclusiveAudioMode = "MIX_WITH_OTHERS"
    private var stopOnHeadsetDisconnect = false
    private var audioOutputEngine = "OBOE_LOW_LATENCY"
    private var enableAudioEffects = false
    private var userMuted = false
    private var pausedByHeadset = false
    private var pausedByFocus = false
    private var savedVolumeGain = 1.0f
    private var lastAttachedSessionId = 0
    private var currentMediaProjection: MediaProjection? = null
    private var mediaProjectionCallback: MediaProjection.Callback? = null
    private val serviceHandler = android.os.Handler(android.os.Looper.getMainLooper())
    private val debouncedRouteSyncRunnable = Runnable { syncBluetoothRouteToNative(force = false) }
    private fun scheduleDebouncedRouteSync(delayMs: Long = 250L) {
        serviceHandler.removeCallbacks(debouncedRouteSyncRunnable)
        serviceHandler.postDelayed(debouncedRouteSyncRunnable, delayMs)
    }

    private fun loadSavedEqIntoNative() {
        try {
            val prefs = getSharedPreferences("AirSpeakerEQ", Context.MODE_PRIVATE)
            val ctxKey = if (ControlChannel.isPartyJoinerActive) "party_join" else "play"
            val ctxEnabled = prefs.getBoolean("${ctxKey}_enabled", false)
            val univEnabled = prefs.getBoolean("universal_enabled", false) && prefs.getBoolean("universal_apply_rx", false)
            val effectiveEnabled = ctxEnabled || univEnabled
            val effective = FloatArray(5) { i ->
                var sum = 0f
                if (ctxEnabled) sum += prefs.getFloat("${ctxKey}_band_$i", 0f)
                if (univEnabled) sum += prefs.getFloat("universal_band_$i", 0f)
                sum.coerceIn(-12.0f, 12.0f)
            }
            AudioNative.safeSetEqBands(effectiveEnabled, effective)
        } catch (e: Exception) {
            Log.w(TAG, "loadSavedEqIntoNative skipped: ${e.message}")
        }
    }

    private fun loadSavedOutboundEq() {
        try {
            val prefs = getSharedPreferences("AirSpeakerEQ", Context.MODE_PRIVATE)
            val ctxKey = if (ControlChannel.isHostingOrExtendingParty) "party_host" else "serve"
            val ctxEnabled = prefs.getBoolean("${ctxKey}_enabled", false)
            val univEnabled = prefs.getBoolean("universal_enabled", false) && prefs.getBoolean("universal_apply_tx", false)
            val effectiveEnabled = ctxEnabled || univEnabled
            val effective = FloatArray(5) { i ->
                var sum = 0f
                if (ctxEnabled) sum += prefs.getFloat("${ctxKey}_band_$i", 0f)
                if (univEnabled) sum += prefs.getFloat("universal_band_$i", 0f)
                sum.coerceIn(-12.0f, 12.0f)
            }
            InternalAudioStreamer.setOutboundEq(effectiveEnabled, effective)
        } catch (e: Exception) {
            Log.w(TAG, "loadSavedOutboundEq skipped: ${e.message}")
        }
    }

    private fun applyEffectiveMuteAndGain() {
        val effectiveMute = userMuted || pausedByHeadset || pausedByFocus
        if (AudioNative.isNativeLoaded) {
            AudioNative.nativeSetMuted(effectiveMute)
        }
    }

    private var lastReportedBtRoute: Boolean? = null

    private val audioTrackLock = Any()
    private val audioTrackGeneration = java.util.concurrent.atomic.AtomicLong(0L)
    private var lastRoutedDeviceId: Int = -1
    private var audioTrackInstance: AudioTrack? = null
    private var audioTrackThread: Thread? = null
    @Volatile private var audioTrackRunning = false
    @Volatile private var oboeFallbackToAudioTrack: Boolean = false
    private val audioTrackRebuildRequested = java.util.concurrent.atomic.AtomicBoolean(false)

    private fun shouldUseAudioTrack(btConnected: Boolean = isBluetoothRouteActive): Boolean {
        return btConnected || (audioOutputEngine == "AUDIOTRACK_STANDARD") || enableAudioEffects || oboeFallbackToAudioTrack
    }

    private fun buildConfiguredAudioTrack(sampleRate: Int, channelConfig: Int, audioFormat: Int, btActive: Boolean): AudioTrack? {
        val framesPerBlock = if (btActive) 480 else 240 // 5ms blocks wired, 10ms blocks BT
        val minBufSize = AudioTrack.getMinBufferSize(sampleRate, channelConfig, audioFormat)
            .coerceAtLeast(framesPerBlock * 4 * 2)
        val targetBufSize = (sampleRate * 4 * (if (btActive) 80 else 40)) / 1000
        val bufSize = maxOf(minBufSize, targetBufSize)

        val builder = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(sampleRate)
                    .setChannelMask(channelConfig)
                    .setEncoding(audioFormat)
                    .build()
            )
            .setBufferSizeInBytes(bufSize)
            .setTransferMode(AudioTrack.MODE_STREAM)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder.setPerformanceMode(
                if (btActive) AudioTrack.PERFORMANCE_MODE_NONE else AudioTrack.PERFORMANCE_MODE_LOW_LATENCY
            )
        }
        val track = builder.build()
        if (track.state != AudioTrack.STATE_INITIALIZED) {
            try { track.release() } catch (_: Exception) {}
            return null
        }
        if (!btActive && Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            try { track.bufferSizeInFrames = framesPerBlock * 3 } catch (_: Exception) {}
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            track.addOnRoutingChangedListener({ router ->
                val newId = router?.routedDevice?.id ?: -1
                if (newId != -1 && newId != lastRoutedDeviceId) {
                    lastRoutedDeviceId = newId
                    scheduleDebouncedRouteSync(250L)
                }
            }, serviceHandler)
        }
        return track
    }

    private fun startAudioTrackOutput() {
        synchronized(audioTrackLock) {
            if (audioTrackRunning) return
            val myGen = audioTrackGeneration.incrementAndGet()
            val btActive = isBluetoothRouteActive
            audioTrackRunning = true

            audioTrackThread = Thread({
                Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
                val sampleRate = 48000
                val channelConfig = AudioFormat.CHANNEL_OUT_STEREO
                val audioFormat = AudioFormat.ENCODING_PCM_16BIT
                var currentBt = btActive
                var framesPerBlock = if (currentBt) 480 else 240

                val primePlayingTrackFifo: (AudioTrack, Boolean, Int) -> Unit = { targetTrack, isBt, blockFrames ->
                    val primeShorts = ShortArray(blockFrames * 2)
                    val primeBlocks = if (isBt) {
                        ((targetTrack.bufferSizeInFrames + blockFrames - 1) / blockFrames).coerceIn(4, 32)
                    } else {
                        1
                    }
                    for (p in 0 until primeBlocks) {
                        if (audioTrackGeneration.get() != myGen || !audioTrackRunning || !isStreaming) break
                        val w = targetTrack.write(primeShorts, 0, primeShorts.size, AudioTrack.WRITE_BLOCKING)
                        if (w <= 0) break
                    }
                }

                var track: AudioTrack? = null
                try {
                    track = buildConfiguredAudioTrack(sampleRate, channelConfig, audioFormat, btActive)
                    if (track == null) {
                        Log.e(TAG, "AudioTrack failed to initialize")
                        return@Thread
                    }

                    synchronized(audioTrackLock) {
                        if (audioTrackGeneration.get() != myGen) return@Thread
                        audioTrackInstance = track
                    }

                    track.play()
                    // Prime AudioTrack's FIFO immediately after play() using blocking writes so
                    // hardware clocks cleanly without underrunning JitterBuffer on startup.
                    primePlayingTrackFifo(track, currentBt, framesPerBlock)
                    activeBackendLabel = if (btActive) "BT • AudioTrack" else "AudioTrack"
                    Log.i(TAG, "AudioTrack started (primed): sessionId=${track.audioSessionId} label=$activeBackendLabel framesPerBlock=$framesPerBlock bufFrames=${track.bufferSizeInFrames}")
                    serviceHandler.post { updateAudioEffects() }

                    var shortBuf = ShortArray(framesPerBlock * 2)
                    var consecutiveErrors = 0
                    var lastUnderruns = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) track.underrunCount else 0
                    var lastTuneMs = SystemClock.elapsedRealtime()

                    while (audioTrackGeneration.get() == myGen && audioTrackRunning && isStreaming && !Thread.currentThread().isInterrupted) {
                        if (audioTrackRebuildRequested.compareAndSet(true, false)) {
                            val latestBt = isBluetoothOutputConnected()
                            isBluetoothRouteActive = latestBt
                            currentBt = latestBt
                            framesPerBlock = if (currentBt) 480 else 240
                            shortBuf = ShortArray(framesPerBlock * 2)
                            try { track?.pause() } catch (_: Exception) {}
                            try { track?.flush() } catch (_: Exception) {}
                            try { track?.stop() } catch (_: Exception) {}
                            try { track?.release() } catch (_: Exception) {}
                            track = buildConfiguredAudioTrack(sampleRate, channelConfig, audioFormat, latestBt)
                            synchronized(audioTrackLock) {
                                if (audioTrackGeneration.get() == myGen) {
                                    audioTrackInstance = track
                                }
                            }
                            if (track != null) {
                                track.play()
                                primePlayingTrackFifo(track, currentBt, framesPerBlock)
                                consecutiveErrors = 0
                                lastUnderruns = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) track.underrunCount else 0
                                activeBackendLabel = if (latestBt) "BT • AudioTrack" else "AudioTrack"
                                serviceHandler.post { updateAudioEffects() }
                            } else {
                                java.util.Arrays.fill(shortBuf, 0)
                                Thread.sleep(20)
                                continue
                            }
                        }
                        if (!AudioNative.isNativeLoaded) {
                            java.util.Arrays.fill(shortBuf, 0)
                            val idleTrack = track
                            if (idleTrack != null) {
                                idleTrack.write(shortBuf, 0, shortBuf.size, AudioTrack.WRITE_BLOCKING)
                            } else {
                                Thread.sleep(10)
                            }
                            continue
                        }
                        if (!currentBt && Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                            val nowMs = SystemClock.elapsedRealtime()
                            if (nowMs - lastTuneMs >= 250L) {
                                lastTuneMs = nowMs
                                val tr = track
                                if (tr != null) {
                                    val u = tr.underrunCount
                                    if (u > lastUnderruns) {
                                        lastUnderruns = u
                                        val cur = tr.bufferSizeInFrames
                                        val next = minOf(cur + framesPerBlock, tr.bufferCapacityInFrames)
                                        if (next > cur) tr.bufferSizeInFrames = next
                                    }
                                }
                            }
                        }
                        var framesRendered = AudioNative.nativeReadExternalPcm(shortBuf, framesPerBlock)
                        if (framesRendered <= 0) {
                            java.util.Arrays.fill(shortBuf, 0)
                            framesRendered = framesPerBlock
                        }
                        if (framesRendered > 0) {
                            val shortsToWrite = framesRendered * 2
                            var written = 0
                            while (written < shortsToWrite && audioTrackGeneration.get() == myGen && audioTrackRunning && isStreaming) {
                                val activeTrack = track ?: break
                                val w = activeTrack.write(shortBuf, written, shortsToWrite - written, AudioTrack.WRITE_BLOCKING)
                                if (w < 0) {
                                    consecutiveErrors++
                                    Log.w(TAG, "AudioTrack write error=$w (count=$consecutiveErrors)")
                                    val isDead = (w == AudioTrack.ERROR_DEAD_OBJECT || w == AudioTrack.ERROR_INVALID_OPERATION || consecutiveErrors >= 3)
                                    if (isDead && audioTrackGeneration.get() == myGen && audioTrackRunning && isStreaming) {
                                        Log.w(TAG, "Recovering dead AudioTrack automatically...")
                                        try { activeTrack.pause() } catch (_: Exception) {}
                                        try { activeTrack.flush() } catch (_: Exception) {}
                                        try { activeTrack.stop() } catch (_: Exception) {}
                                        try { activeTrack.release() } catch (_: Exception) {}
                                        Thread.sleep(40)
                                        val latestBt = isBluetoothOutputConnected()
                                        isBluetoothRouteActive = latestBt
                                        currentBt = latestBt
                                        framesPerBlock = if (currentBt) 480 else 240
                                        shortBuf = ShortArray(framesPerBlock * 2)
                                        track = buildConfiguredAudioTrack(sampleRate, channelConfig, audioFormat, latestBt)
                                        synchronized(audioTrackLock) {
                                            if (audioTrackGeneration.get() == myGen) {
                                                audioTrackInstance = track
                                            }
                                        }
                                        if (track != null) {
                                            track.play()
                                            primePlayingTrackFifo(track, currentBt, framesPerBlock)
                                            consecutiveErrors = 0
                                            lastUnderruns = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) track.underrunCount else 0
                                            serviceHandler.post { updateAudioEffects() }
                                        } else {
                                            Thread.sleep(50)
                                        }
                                        break
                                    }
                                    Thread.sleep(10)
                                    break
                                }
                                consecutiveErrors = 0
                                if (w == 0) break
                                written += w
                            }
                        }
                    }
                } catch (_: InterruptedException) {
                    Thread.currentThread().interrupt()
                } catch (e: Exception) {
                    if (audioTrackRunning) {
                        Log.e(TAG, "AudioTrack playback error: ${e.message}", e)
                    }
                } finally {
                    synchronized(audioTrackLock) {
                        if (audioTrackInstance === track) {
                            audioTrackInstance = null
                        }
                        if (audioTrackThread === Thread.currentThread()) {
                            audioTrackRunning = false
                        }
                    }
                    try { track?.pause() } catch (_: Exception) {}
                    try { track?.flush() } catch (_: Exception) {}
                    try { track?.stop() } catch (_: Exception) {}
                    try { track?.release() } catch (_: Exception) {}
                    Log.i(TAG, "AudioTrack output stopped cleanly")
                }
            }, "AirSpeaker-AudioTrackOut").apply {
                isDaemon = true
                start()
            }
        }
    }

    private fun stopAudioTrackOutput() {
        val threadToJoin: Thread?
        val trackToUnblock: AudioTrack?
        synchronized(audioTrackLock) {
            audioTrackGeneration.incrementAndGet()
            audioTrackRunning = false
            audioTrackRebuildRequested.set(false)
            threadToJoin = audioTrackThread
            audioTrackThread = null
            trackToUnblock = audioTrackInstance
        }
        // Unblock any blocking track.write() safely BEFORE joining; worker finally{} releases the track
        try { trackToUnblock?.pause() } catch (_: Exception) {}
        try { trackToUnblock?.flush() } catch (_: Exception) {}
        try { trackToUnblock?.stop() } catch (_: Exception) {}
        threadToJoin?.interrupt()
        if (threadToJoin != null && threadToJoin !== Thread.currentThread()) {
            try {
                threadToJoin.join(400)
            } catch (_: InterruptedException) {
                Thread.currentThread().interrupt()
            }
        }
    }

    fun updateLocalFocusAndHeadsetPrefs(exclusiveMode: String, stopOnDisconnect: Boolean) {
        val oldMode = exclusiveAudioMode
        exclusiveAudioMode = exclusiveMode
        stopOnHeadsetDisconnect = stopOnDisconnect
        getSharedPreferences("airspeaker_prefs", Context.MODE_PRIVATE).edit()
            .putString("exclusive_audio_mode", exclusiveMode)
            .putBoolean("stop_on_headset_disconnect", stopOnDisconnect)
            .apply()
        if (oldMode != exclusiveAudioMode && isStreaming) {
            requestAudioFocus()
        }
    }

    fun updateOutputEngineLive(engineName: String, fxEnabled: Boolean) {
        getSharedPreferences("airspeaker_prefs", Context.MODE_PRIVATE).edit()
            .putString("audio_output_engine", engineName)
            .putBoolean("enable_audio_effects", fxEnabled)
            .apply()
        if (audioOutputEngine == engineName && enableAudioEffects == fxEnabled) return
        oboeFallbackToAudioTrack = false
        audioOutputEngine = engineName
        enableAudioEffects = fxEnabled
        val lowLatency = (audioOutputEngine == "OBOE_LOW_LATENCY" && !enableAudioEffects)
        if (AudioNative.isNativeLoaded) {
            AudioNative.nativeSetLowLatencyMode(lowLatency)
            AudioNative.nativeSetEnableAudioEffects(enableAudioEffects)
        }
        syncBluetoothRouteToNative(force = true)
    }

    private fun isBluetoothMediaDeviceType(type: Int): Boolean {
        if (type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP) return true
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P && type == AudioDeviceInfo.TYPE_HEARING_AID) return true
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            (type == AudioDeviceInfo.TYPE_BLE_HEADSET || type == AudioDeviceInfo.TYPE_BLE_SPEAKER)) return true
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU && type == AudioDeviceInfo.TYPE_BLE_BROADCAST) return true
        return false
    }

    private fun isBluetoothOutputConnected(): Boolean {
        val am = audioManager ?: return false
        return try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                val attrs = AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build()
                val routed = am.getAudioDevicesForAttributes(attrs)
                if (routed.isNotEmpty()) {
                    return routed.any { isBluetoothMediaDeviceType(it.type) }
                }
            }
            // Fallback API 24-32: check connected wired/USB headset first (typically overrides BT unless BT A2DP active)
            am.getDevices(AudioManager.GET_DEVICES_OUTPUTS).any { isBluetoothMediaDeviceType(it.type) }
        } catch (_: Exception) {
            false
        }
    }

    private fun syncBluetoothRouteToNative(force: Boolean = false) {
        val btConnected = isBluetoothOutputConnected()
        val wantAudioTrack = shouldUseAudioTrack(btConnected)
        isBluetoothRouteActive = btConnected
        activeBackendLabel = when {
            btConnected && wantAudioTrack -> "BT • AudioTrack"
            btConnected -> "BT • Oboe"
            wantAudioTrack -> "AudioTrack"
            else -> "Oboe"
        }

        val routeChanged = (lastReportedBtRoute != btConnected)
        val backendMismatch = (isStreaming && audioTrackRunning != wantAudioTrack)

        if (force || routeChanged || backendMismatch) {
            lastReportedBtRoute = btConnected
            Log.i(TAG, "Audio route sync: bluetooth=$btConnected wantAudioTrack=$wantAudioTrack streaming=$isStreaming (force=$force, routeChanged=$routeChanged, backendMismatch=$backendMismatch)")
            if (isStreaming) {
                if (wantAudioTrack) {
                    if (AudioNative.isNativeLoaded) {
                        AudioNative.nativeSetUseExternalOutput(true)
                        if (routeChanged || backendMismatch || force) {
                            AudioNative.nativeOnAudioRouteChanged(btConnected)
                        }
                    }
                    if (!audioTrackRunning) {
                        startAudioTrackOutput()
                    } else if (routeChanged || force) {
                        audioTrackRebuildRequested.set(true)
                    }
                } else {
                    stopAudioTrackOutput()
                    if (AudioNative.isNativeLoaded) {
                        AudioNative.nativeOnAudioRouteChanged(btConnected)
                        AudioNative.nativeSetUseExternalOutput(false)
                    }
                }
                updateAudioEffects()
            } else {
                if (AudioNative.isNativeLoaded) {
                    AudioNative.nativeSetUseExternalOutput(wantAudioTrack)
                    AudioNative.nativeOnAudioRouteChanged(btConnected)
                }
            }
            notifyStateChanged()
        }
    }

    private val audioDeviceCallback = object : AudioDeviceCallback() {
        override fun onAudioDevicesAdded(addedDevices: Array<out AudioDeviceInfo>) {
            val hasBt = addedDevices.any { it.isSink && isBluetoothMediaDeviceType(it.type) }
            if (hasBt) {
                pausedByHeadset = false
                applyEffectiveMuteAndGain()
            }
            scheduleDebouncedRouteSync(250L)
        }

        override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) {
            val removedBt = removedDevices.any { it.isSink && isBluetoothMediaDeviceType(it.type) }
            if (removedBt && stopOnHeadsetDisconnect && isStreaming) {
                pausedByHeadset = true
                applyEffectiveMuteAndGain()
                notifyStateChanged()
            }
            scheduleDebouncedRouteSync(250L)
        }
    }

    private val noisyReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            when (intent?.action) {
                AudioManager.ACTION_AUDIO_BECOMING_NOISY -> {
                    if (stopOnHeadsetDisconnect && isStreaming) {
                        Log.i(TAG, "Headset disconnected — pausing stream")
                        pausedByHeadset = true
                        applyEffectiveMuteAndGain()
                        notifyStateChanged()
                    }
                }
                Intent.ACTION_HEADSET_PLUG -> {
                    val state = intent.getIntExtra("state", -1)
                    if (state == 0 && stopOnHeadsetDisconnect && isStreaming) {
                        pausedByHeadset = true
                        applyEffectiveMuteAndGain()
                        notifyStateChanged()
                    }
                }
                "android.bluetooth.a2dp.profile.action.CONNECTION_STATE_CHANGED",
                "android.bluetooth.action.LE_AUDIO_CONNECTION_STATE_CHANGED" -> {
                    Log.i(TAG, "Bluetooth A2DP/LE Audio connection state changed")
                    scheduleDebouncedRouteSync(250L)
                }
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        instance = this
        Log.d(TAG, "AudioStreamService.onCreate")
        audioManager = getSystemService(Context.AUDIO_SERVICE) as AudioManager
        createNotificationChannel()

        val filter = IntentFilter().apply {
            addAction(AudioManager.ACTION_AUDIO_BECOMING_NOISY)
            addAction(Intent.ACTION_HEADSET_PLUG)
            addAction("android.bluetooth.a2dp.profile.action.CONNECTION_STATE_CHANGED")
            addAction("android.bluetooth.action.LE_AUDIO_CONNECTION_STATE_CHANGED")
        }
        ContextCompat.registerReceiver(
            this,
            noisyReceiver,
            filter,
            ContextCompat.RECEIVER_EXPORTED
        )
        audioManager?.registerAudioDeviceCallback(audioDeviceCallback, serviceHandler)
        val appPrefs = getSharedPreferences("airspeaker_prefs", Context.MODE_PRIVATE)
        audioOutputEngine = appPrefs.getString("audio_output_engine", "OBOE_LOW_LATENCY") ?: "OBOE_LOW_LATENCY"
        enableAudioEffects = appPrefs.getBoolean("enable_audio_effects", false)
        exclusiveAudioMode = appPrefs.getString("exclusive_audio_mode", "MIX_WITH_OTHERS") ?: "MIX_WITH_OTHERS"
        stopOnHeadsetDisconnect = appPrefs.getBoolean("stop_on_headset_disconnect", false)
        loadSavedEqIntoNative()
        syncBluetoothRouteToNative(force = true)
    }

    override fun onDestroy() {
        Log.d(TAG, "AudioStreamService.onDestroy")
        serviceHandler.removeCallbacksAndMessages(null)
        try {
            unregisterReceiver(noisyReceiver)
        } catch (_: Exception) {}
        try {
            audioManager?.unregisterAudioDeviceCallback(audioDeviceCallback)
        } catch (_: Exception) {}

        stopAudioPlayer()
        stopServingInternalAudio()
        releaseLocks()

        enableAudioEffects = false
        updateAudioEffects()
        instance = null

        super.onDestroy()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action
        Log.d(TAG, "AudioStreamService.onStartCommand action=$action")
        if (action == null) {
            if (!isStreaming && !isServing) {
                stopSelf()
            }
            return START_NOT_STICKY
        }

        val targetIp = intent.getStringExtra(EXTRA_TARGET_IP)

        when (action) {
            ACTION_STOP -> {
                stopAudioPlayer()
                if (!isServing) stopSelf()
                return START_NOT_STICKY
            }
            ACTION_START -> {
                intent.getStringExtra(EXTRA_AUDIO_ENGINE)?.let { audioOutputEngine = it }
                if (intent.hasExtra(EXTRA_AUDIO_FX)) {
                    enableAudioEffects = intent.getBooleanExtra(EXTRA_AUDIO_FX, false)
                }
                val port = intent.getIntExtra(EXTRA_AUDIO_PORT, 5004).coerceIn(1, 65535)
                if (!isStreaming) startAudioPlayer(port)
            }
            ACTION_START_SERVE -> {
                val resultCode = intent.getIntExtra(EXTRA_RESULT_CODE, 0)
                val resultData = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableExtra(EXTRA_RESULT_DATA, Intent::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    intent.getParcelableExtra(EXTRA_RESULT_DATA)
                }
                val targetPort = intent.getIntExtra(EXTRA_TARGET_PORT, 5004).coerceIn(1024, 65535)
                startServingInternalAudio(resultCode, resultData, targetIp, targetPort)
            }
            ACTION_STOP_SERVE -> {
                stopServingInternalAudio()
                if (!isStreaming) stopSelf()
                return START_NOT_STICKY
            }
        }

        return START_STICKY
    }

    private fun notifyStateChanged() {
        sendBroadcast(
            Intent(ACTION_STATE_CHANGED)
                .setPackage(packageName)
                .putExtra(EXTRA_STREAMING, isStreaming)
                .putExtra(EXTRA_SERVING, isServing)
        )
    }

    private fun updateForegroundState() {
        val notif = buildNotification()
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                var serviceType = 0
                if (isStreaming) {
                    serviceType = serviceType or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                }
                if (isServing) {
                    serviceType = serviceType or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
                }
                if (serviceType == 0) {
                    serviceType = ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
                }
                startForeground(NOTIFICATION_ID, notif, serviceType)
            } else {
                startForeground(NOTIFICATION_ID, notif)
            }
            Log.d(TAG, "startForeground success")
        } catch (e: Exception) {
            Log.e(TAG, "startForeground error: ${e.message}")
        }
    }

    private fun startAudioPlayer(port: Int = 5004) {
        Log.d(TAG, "startAudioPlayer entry on port $port")
        userMuted = isUserMuted
        pausedByHeadset = false
        pausedByFocus = false
        applyEffectiveMuteAndGain()

        // Determine Bluetooth/AudioTrack route BEFORE setting isStreaming=true or calling nativeStart()
        val btConnected = isBluetoothOutputConnected()
        isBluetoothRouteActive = btConnected
        lastReportedBtRoute = btConnected
        val needTrack = shouldUseAudioTrack(btConnected)
        activeBackendLabel = when {
            btConnected && needTrack -> "BT • AudioTrack"
            btConnected -> "BT • Oboe"
            needTrack -> "AudioTrack"
            else -> "Oboe"
        }

        isStreaming = true
        updateForegroundState()
        requestAudioFocus()
        acquireLocks()

        val lowLatency = (audioOutputEngine == "OBOE_LOW_LATENCY" && !enableAudioEffects)
        var effectiveNeedTrack = needTrack
        var started = if (AudioNative.isNativeLoaded) {
            AudioNative.nativeSetLowLatencyMode(lowLatency)
            AudioNative.nativeSetEnableAudioEffects(enableAudioEffects)
            AudioNative.nativeSetUseExternalOutput(effectiveNeedTrack)
            AudioNative.nativeOnAudioRouteChanged(btConnected)
            AudioNative.nativeStart(port)
        } else {
            false
        }
        // Automatic fallback: if Oboe fails to open/start on this device, fall back cleanly to AudioTrack
        if (!started && !effectiveNeedTrack && AudioNative.isNativeLoaded) {
            Log.w(TAG, "Oboe nativeStart failed on port $port — falling back automatically to AudioTrack")
            oboeFallbackToAudioTrack = true
            effectiveNeedTrack = true
            activeBackendLabel = if (btConnected) "BT • AudioTrack" else "AudioTrack (Fallback)"
            AudioNative.nativeSetUseExternalOutput(true)
            AudioNative.nativeOnAudioRouteChanged(btConnected)
            started = AudioNative.nativeStart(port)
        }
        Log.d(TAG, "nativeStart result: $started on port $port (needTrack=$effectiveNeedTrack, bt=$btConnected)")
        if (!started) {
            Log.e(TAG, "Failed to start native audio engine on port $port")
            serviceHandler.post {
                android.widget.Toast.makeText(
                    this,
                    "Failed to start audio player on UDP port $port",
                    android.widget.Toast.LENGTH_LONG
                ).show()
            }
            isStreaming = false
            releaseAudioFocus()
            if (!isServing) {
                releaseLocks()
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
            } else {
                updateForegroundState()
            }
            notifyStateChanged()
            return
        }

        loadSavedEqIntoNative()
        if (effectiveNeedTrack) {
            startAudioTrackOutput()
        }

        updateAudioEffects()
        serviceHandler.postDelayed({ updateAudioEffects() }, 280L)

        ensureControlChannel()
        notifyStateChanged()
    }

    private fun stopAudioPlayer() {
        Log.d(TAG, "stopAudioPlayer entry")
        isStreaming = false
        oboeFallbackToAudioTrack = false
        stopAudioTrackOutput()
        updateAudioEffects()

        if (AudioNative.isNativeLoaded) AudioNative.nativeStop()
        releaseAudioFocus()
        if (!isServing) {
            releaseLocks()
            activeControlChannel?.stop()
            activeControlChannel = null
            stopForeground(STOP_FOREGROUND_REMOVE)
        } else {
            updateForegroundState()
        }
        notifyStateChanged()
    }

    private fun startServingInternalAudio(resultCode: Int, resultData: Intent?, targetIp: String?, targetPort: Int = 5004) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
            Log.e(TAG, "Internal system audio capture requires Android 10+")
            return
        }
        if (resultData == null || resultCode != android.app.Activity.RESULT_OK) {
            Log.e(TAG, "Invalid MediaProjection result code/data")
            return
        }

        if (isServing || internalStreamer != null) {
            stopServingInternalAudio()
        }

        ensureControlChannel()
        if (!targetIp.isNullOrBlank()) {
            activeControlChannel?.setActivePcIp(targetIp)
        }
        val ip = targetIp?.takeIf { it.isNotBlank() }
            ?: activeControlChannel?.getActivePcIp()
            ?: (if (AudioNative.isNativeLoaded) AudioNative.nativeGetSenderIp() else "")
            ?: "255.255.255.255"

        isServing = true
        // Promote to foreground with MEDIA_PROJECTION type BEFORE obtaining MediaProjection (Android 14+ requirement)
        updateForegroundState()
        acquireLocks()

        val mpManager = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val projection: MediaProjection? = mpManager.getMediaProjection(resultCode, resultData)
        if (projection == null) {
            Log.e(TAG, "Failed to obtain MediaProjection from MediaProjectionManager")
            isServing = false
            if (!isStreaming) {
                releaseLocks()
                activeControlChannel?.stop()
                activeControlChannel = null
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
            } else {
                updateForegroundState()
            }
            notifyStateChanged()
            return
        }

        val mpCallback = object : MediaProjection.Callback() {
            override fun onStop() {
                Log.i(TAG, "MediaProjection stopped by system")
                serviceHandler.post {
                    stopServingInternalAudio()
                }
            }
        }
        try {
            projection.registerCallback(mpCallback, serviceHandler)
            currentMediaProjection = projection
            mediaProjectionCallback = mpCallback
        } catch (e: Exception) {
            Log.w(TAG, "Failed to register MediaProjection callback: ${e.message}")
        }

        if (internalStreamer == null) {
            internalStreamer = InternalAudioStreamer()
            internalAudioStreamerInstance = internalStreamer
        }

        loadSavedOutboundEq()
        val ok = internalStreamer!!.start(projection, ip, targetPort)
        if (!ok) {
            Log.e(TAG, "InternalAudioStreamer failed to start")
            serviceHandler.post {
                android.widget.Toast.makeText(
                    this,
                    "Failed to capture internal audio. Grant audio permission and choose 'Entire screen'.",
                    android.widget.Toast.LENGTH_LONG
                ).show()
            }
            isServing = false
            internalStreamer = null
            internalAudioStreamerInstance = null
            try {
                if (currentMediaProjection != null && mediaProjectionCallback != null) {
                    currentMediaProjection?.unregisterCallback(mediaProjectionCallback!!)
                }
            } catch (_: Exception) {}
            currentMediaProjection = null
            mediaProjectionCallback = null
            if (!isStreaming) {
                releaseLocks()
                activeControlChannel?.stop()
                activeControlChannel = null
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
            } else {
                updateForegroundState()
            }
        }
        notifyStateChanged()
    }

    private fun stopServingInternalAudio() {
        isServing = false
        internalStreamer?.stop()
        internalStreamer = null
        internalAudioStreamerInstance = null

        try {
            if (currentMediaProjection != null && mediaProjectionCallback != null) {
                currentMediaProjection?.unregisterCallback(mediaProjectionCallback!!)
            }
        } catch (_: Exception) {}
        currentMediaProjection = null
        mediaProjectionCallback = null

        if (!isStreaming) {
            releaseLocks()
            activeControlChannel?.stop()
            activeControlChannel = null
            stopForeground(STOP_FOREGROUND_REMOVE)
        } else {
            updateForegroundState()
        }
        notifyStateChanged()
    }

    private fun ensureControlChannel() {
        if (activeControlChannel == null) {
            activeControlChannel = ControlChannel(
                audioPort = ControlChannel.configuredAudioPort,
                controlPort = 5005,
                onConfigSyncReceived = { configJson -> handleConfigSync(configJson) },
                onPartyKicked = { reason -> handlePartyKicked(reason) },
                onConfigRequestReceived = { senderIp, reqJson -> handleConfigRequest(senderIp, reqJson) }
            )
            activeControlChannel?.start()
        }
    }

    private fun handleConfigRequest(senderIp: String, reqJson: JSONObject) {
        if (ControlChannel.isHostingOrExtendingParty && !ControlChannel.isExtendingParty &&
            !ControlChannel.partyPeerIps.contains(senderIp)) {
            return
        }
        val reply: JSONObject
        synchronized(AudioStreamService::class.java) {
            val rev = ++lastServiceConfigRev
            val syncId = ((System.currentTimeMillis() xor (rev.toLong() shl 12) xor 0x414952L) and 0x7FFFFFFFL).toInt()
            reply = latestMergedConfig?.let { JSONObject(it.toString()) } ?: JSONObject()
            reply.put("type", "CONFIG_SYNC")
            reply.put("rev", rev)
            reply.put("sync_id", syncId)
            reply.put("force_sync", true)
            reply.put("device", ControlChannel.getPhoneModelName())
            reply.put("direction", if (isServing && isStreaming) "FULL_DUPLEX" else if (isServing) "PHONE_TO_PC" else "PC_TO_PHONE")
            reply.put("muted", userMuted)
            reply.put("volume_gain", savedVolumeGain.toDouble())
            reply.put("custom_buffer_ms", AudioNative.safeGetTargetBufferMs().toDouble())
            reply.remove("target_server_ip")
            markLocalConfigSent(rev, syncId, reply)
        }
        activeControlChannel?.sendConfigSync(reply, targetIp = senderIp)
    }

    private fun handlePartyKicked(reason: String) {
        serviceHandler.post {
            ControlChannel.sendPartyLeaveAnnouncement(activeControlChannel?.getActivePcIp().orEmpty())
            ControlChannel.isPartyJoinerActive = false
            if (AudioNative.isNativeLoaded) AudioNative.nativeSetPartyRelay(false)
            ControlChannel.isHostingOrExtendingParty = false
            ControlChannel.isExtendingParty = false
            stopAudioPlayer()
            if (!isServing) {
                stopSelf()
            }
            if (ControlChannel.onPartyKicked == null) {
                android.widget.Toast.makeText(this, "Party Host: $reason", android.widget.Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun handleConfigSync(json: JSONObject) {
        try {
            val senderIp = json.optString("_sender_ip", "")
            val targetSrvIp = json.optString("target_server_ip", "").trim()
            if (targetSrvIp.isNotEmpty() && !ControlChannel.isOwnLocalIp(targetSrvIp)) {
                return
            }
            val targetedUs = targetSrvIp.isNotEmpty() && ControlChannel.isOwnLocalIp(targetSrvIp)
            if (!ControlChannel.isPartyJoinerActive) {
                val matchesPlay = ControlChannel.matchesSelectedServer(senderIp)
                val matchesServe = isServing &&
                    (targetedUs || senderIp == internalAudioStreamerInstance?.getTargetIp())
                if (!matchesPlay && !matchesServe) {
                    return
                }
            }
            // Party Host Authority: ignore CONFIG_SYNC sent by party joiners
            if (ControlChannel.isHostingOrExtendingParty && !ControlChannel.isExtendingParty) {
                if (ControlChannel.partyPeerIps.contains(senderIp) || json.optBoolean("party_join", false) || !json.optBoolean("is_party_host", false)) {
                    return
                }
            }
            // Party Joiner Authority: only accept CONFIG_SYNC from the joined host
            val isHostSync = json.optBoolean("party_host_sync", false) || json.optBoolean("is_party_host", false)
            if (ControlChannel.isPartyJoinerActive) {
                val joinedHost = ControlChannel.joinedPartyHostIp?.trim().orEmpty()
                if (joinedHost.isNotEmpty() && senderIp.isNotEmpty() && senderIp != joinedHost) {
                    return
                }
            }

            val incomingRev = json.optInt("rev", 0)
            val incomingSyncId = if (json.has("sync_id")) json.getInt("sync_id") else null
            val incomingSessionId = if (json.has("session_id")) json.getInt("session_id") else null
            val forceSync = json.optBoolean("force_sync", false)

            synchronized(AudioStreamService::class.java) {
                if (incomingSyncId != null && seenServiceSyncIds.contains(incomingSyncId)) return
                if (incomingSessionId != null) {
                    val lastSessRev = lastServiceRevBySession[incomingSessionId] ?: 0
                    if (incomingRev <= lastSessRev && !forceSync) return
                    lastServiceRevBySession[incomingSessionId] = incomingRev
                } else if (incomingSyncId != null) {
                    if (incomingRev < lastServiceConfigRev && !forceSync) return
                } else if (incomingRev <= lastServiceConfigRev && !forceSync) {
                    return
                }
                if (incomingSyncId != null) {
                    if (seenServiceSyncIds.size >= 32) seenServiceSyncIds.removeFirst()
                    seenServiceSyncIds.addLast(incomingSyncId)
                }
                lastServiceConfigRev = maxOf(lastServiceConfigRev, incomingRev)
                cacheMergedConfig(json)
            }

            json.put("_validated_by_service", true)
            sendBroadcast(
                Intent(ACTION_CONFIG_SYNC_RECEIVED)
                    .setPackage(packageName)
                    .putExtra(EXTRA_CONFIG_JSON, json.toString())
            )

            val sliderProtected = !ControlChannel.isPartyJoinerActive &&
                (isUiDraggingSlider || (SystemClock.elapsedRealtime() - lastUiSliderReleaseMs) < 350L)

            if (!sliderProtected) {
                if (json.has("buffer_mode")) {
                    val bMode = json.getString("buffer_mode")
                    if (!json.has("custom_buffer_ms")) {
                        when (bMode) {
                            "LOW" -> AudioNative.safeSetTargetBufferMs(20f)
                            "MEDIUM" -> AudioNative.safeSetTargetBufferMs(40f)
                            "HIGH" -> AudioNative.safeSetTargetBufferMs(80f)
                        }
                    }
                    if (!json.has("auto_buffer")) {
                        AudioNative.safeSetAutoMode(bMode == "AUTO")
                    }
                }
                if (json.has("custom_buffer_ms")) {
                    AudioNative.safeSetTargetBufferMs(json.getDouble("custom_buffer_ms").toFloat())
                }
                if (json.has("auto_buffer")) {
                    AudioNative.safeSetAutoMode(json.getBoolean("auto_buffer"))
                }
                // Party Joiners keep their own local volume & mute independent from the Host
                if (!(ControlChannel.isPartyJoinerActive && isHostSync)) {
                    if (json.has("volume_gain")) {
                        savedVolumeGain = json.getDouble("volume_gain").toFloat().coerceIn(0f, 2f)
                        AudioNative.safeSetVolumeGain(savedVolumeGain)
                    }
                    if (json.has("muted")) {
                        userMuted = json.getBoolean("muted")
                        isUserMuted = userMuted
                        if (!userMuted) {
                            pausedByHeadset = false
                            pausedByFocus = false
                        }
                    }
                    applyEffectiveMuteAndGain()
                }
            }
        } catch (e: Exception) {
            Log.e(TAG, "Error applying CONFIG_SYNC in service", e)
        }
    }

    private fun updateAudioEffects() {
        if (enableAudioEffects && isStreaming) {
            val trackSessionId = synchronized(audioTrackLock) { audioTrackInstance?.audioSessionId ?: 0 }
            val sessionId = if (audioTrackRunning && trackSessionId > 0) trackSessionId else (if (AudioNative.isNativeLoaded) AudioNative.nativeGetAudioSessionId() else 0)
            if (sessionId > 0 && sessionId != lastAttachedSessionId) {
                if (lastAttachedSessionId > 0) {
                    sendBroadcast(Intent(AudioEffect.ACTION_CLOSE_AUDIO_EFFECT_CONTROL_SESSION).apply {
                        putExtra(AudioEffect.EXTRA_AUDIO_SESSION, lastAttachedSessionId)
                        putExtra(AudioEffect.EXTRA_PACKAGE_NAME, packageName)
                    })
                }
                sendBroadcast(Intent(AudioEffect.ACTION_OPEN_AUDIO_EFFECT_CONTROL_SESSION).apply {
                    putExtra(AudioEffect.EXTRA_AUDIO_SESSION, sessionId)
                    putExtra(AudioEffect.EXTRA_PACKAGE_NAME, packageName)
                    putExtra(AudioEffect.EXTRA_CONTENT_TYPE, AudioEffect.CONTENT_TYPE_MUSIC)
                })
                lastAttachedSessionId = sessionId
                Log.i(TAG, "Opened system audio effect session $sessionId")
            }
        } else if (lastAttachedSessionId > 0) {
            sendBroadcast(Intent(AudioEffect.ACTION_CLOSE_AUDIO_EFFECT_CONTROL_SESSION).apply {
                putExtra(AudioEffect.EXTRA_AUDIO_SESSION, lastAttachedSessionId)
                putExtra(AudioEffect.EXTRA_PACKAGE_NAME, packageName)
            })
            Log.i(TAG, "Closed system audio effect session $lastAttachedSessionId")
            lastAttachedSessionId = 0
        }
    }

    private fun acquireLocks() {
        if (wakeLock == null) {
            val powerManager = getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = powerManager.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "AirSpeaker::WakeLock").apply {
                setReferenceCounted(false)
                acquire(24 * 60 * 60 * 1000L)
            }
        }

        if (wifiLock == null) {
            val wifiManager = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            wifiLock = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                wifiManager.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "AirSpeaker::WifiLock")
            } else {
                @Suppress("DEPRECATION")
                wifiManager.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "AirSpeaker::WifiLock")
            }.apply {
                setReferenceCounted(false)
                acquire()
            }
        }
    }

    private fun releaseLocks() {
        try { if (wakeLock?.isHeld == true) wakeLock?.release() } catch (_: Exception) {}
        wakeLock = null
        try { if (wifiLock?.isHeld == true) wifiLock?.release() } catch (_: Exception) {}
        wifiLock = null
    }

    private fun requestAudioFocus() {
        if (exclusiveAudioMode != "EXCLUSIVE") {
            releaseAudioFocus()
            pausedByFocus = false
            applyEffectiveMuteAndGain()
            return
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val playbackAttributes = AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                .build()

            audioFocusRequest = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                .setAudioAttributes(playbackAttributes)
                .setOnAudioFocusChangeListener { focusChange ->
                    try {
                        when (focusChange) {
                            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT,
                            AudioManager.AUDIOFOCUS_LOSS -> {
                                if (exclusiveAudioMode == "EXCLUSIVE") {
                                    pausedByFocus = true
                                    applyEffectiveMuteAndGain()
                                }
                            }
                            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> {
                                if (exclusiveAudioMode == "EXCLUSIVE") {
                                    if (AudioNative.isNativeLoaded) AudioNative.nativeSetVolumeGain(savedVolumeGain * 0.25f)
                                }
                            }
                            AudioManager.AUDIOFOCUS_GAIN -> {
                                pausedByFocus = false
                                if (AudioNative.isNativeLoaded) AudioNative.nativeSetVolumeGain(savedVolumeGain)
                                applyEffectiveMuteAndGain()
                            }
                        }
                    } catch (e: Exception) {
                        Log.e(TAG, "Error in onAudioFocusChangeListener: ${e.message}")
                    }
                }
                .build()

            audioManager?.requestAudioFocus(audioFocusRequest!!)
        }
    }

    private fun releaseAudioFocus() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && audioFocusRequest != null) {
            audioManager?.abandonAudioFocusRequest(audioFocusRequest!!)
            audioFocusRequest = null
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "AirSpeaker Service",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Ultra-low-latency audio streaming & settings sync"
            }
            getSystemService(NotificationManager::class.java)?.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        val pendingIntent = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        val modeText = when {
            isStreaming && isServing -> "ACTIVE: DUAL (PLAY + SERVE)"
            isStreaming -> "PLAYER: Receiving Audio"
            isServing -> "AUDIO SENDER: Streaming System Audio"
            else -> "IDLE"
        }

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("AirSpeaker")
            .setContentText(modeText)
            .setSmallIcon(R.drawable.ic_stat_airspeaker)
            .setContentIntent(pendingIntent)
            .setOngoing(true)
            .setSilent(true)
            .build()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
