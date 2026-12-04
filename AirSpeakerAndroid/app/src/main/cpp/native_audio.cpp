#include "native_audio.h"
#include <sys/socket.h>
#include <arpa/inet.h>
#include <unistd.h>
#ifdef __ANDROID__
#include <sys/resource.h>
#endif
#include <android/log.h>
#include <cmath>
#include <algorithm>

#define TAG "NativeAudioEngine"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN, TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, TAG, __VA_ARGS__)

NativeAudioEngine::NativeAudioEngine() {}

NativeAudioEngine::~NativeAudioEngine() {
    stop();
}

bool NativeAudioEngine::start(int audio_port, bool useExternalOutput) {
    std::lock_guard<std::mutex> lock(mStartStopMutex);
    mShuttingDown.store(false, std::memory_order_release);
    mReopenPending.store(false, std::memory_order_release);
    mReopenAgain.store(false, std::memory_order_release);
    if (mIsRunning.load(std::memory_order_acquire)) return true;

    mAudioPort = audio_port;
    mUseExternalOutput.store(useExternalOutput, std::memory_order_release);

    mTotalCallbackCount.store(0, std::memory_order_relaxed);
    mTotalCallbackMicros.store(0, std::memory_order_relaxed);
    mMaxCallbackMicros.store(0, std::memory_order_relaxed);
    mDeadlineMisses.store(0, std::memory_order_relaxed);
    std::memset(mEqZ1, 0, sizeof(mEqZ1));
    std::memset(mEqZ2, 0, sizeof(mEqZ2));
    mAudioEqSeq = 0;
    mAudioEqEnabled = false;

    int sockfd = socket(AF_INET, SOCK_DGRAM, 0);
    if (sockfd < 0) {
        LOGE("Failed to create UDP socket");
        cleanupAfterFailedStart();
        return false;
    }

    int rcvbuf = 1024 * 1024;
    setsockopt(sockfd, SOL_SOCKET, SO_RCVBUF, &rcvbuf, sizeof(rcvbuf));

    int reuse = 1;
    setsockopt(sockfd, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse));
#ifdef SO_REUSEPORT
    setsockopt(sockfd, SOL_SOCKET, SO_REUSEPORT, &reuse, sizeof(reuse));
#endif

    struct timeval tv{};
    tv.tv_sec = 0;
    tv.tv_usec = 200000;
    setsockopt(sockfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

    struct sockaddr_in servaddr{};
    servaddr.sin_family = AF_INET;
    servaddr.sin_addr.s_addr = INADDR_ANY;
    servaddr.sin_port = htons(mAudioPort);

    if (bind(sockfd, (const struct sockaddr*)&servaddr, sizeof(servaddr)) < 0) {
        LOGE("Failed to bind UDP socket to port %d", mAudioPort);
        close(sockfd);
        cleanupAfterFailedStart();
        return false;
    }
    mSocketFd.store(sockfd, std::memory_order_release);

    mAudioEqMix = 0.0;
    mLimiterEnv = 0.0;
    mAudioEqPreamp = 1.0;
    mEqResetPending.store(false, std::memory_order_relaxed);

    // Start JitterBuffer BEFORE configuring route/burst so reset() never wipes observed burst size
    mJitterBuffer.start();

    if (!useExternalOutput) {
        if (!openOboeStream()) {
            LOGE("Failed to open Oboe stream");
            cleanupAfterFailedStart();
            return false;
        }
    } else {
        mStreamSampleRate.store(48000, std::memory_order_relaxed);
        const bool isBt = mBluetoothRouteActive.load(std::memory_order_acquire);
        mJitterBuffer.onRouteChanged(isBt, isBt ? 480 : 240);
        LOGI("Starting NativeAudioEngine in external AudioTrack output mode (bt=%d)",
             static_cast<int>(isBt));
    }

    mIsRunning.store(true, std::memory_order_release);

    try {
        mReceiverThread = std::thread(&NativeAudioEngine::socketReceiverLoop, this);
    } catch (const std::exception& e) {
        LOGE("Failed to start receiver thread: %s", e.what());
        cleanupAfterFailedStart();
        return false;
    }

    if (!useExternalOutput) {
        if (!startOboeStream()) {
            LOGE("Failed to start Oboe stream playback");
            cleanupAfterFailedStart();
            return false;
        }
    }

    LOGI("NativeAudioEngine started on port %d (externalAudioTrack=%d)", mAudioPort, static_cast<int>(useExternalOutput));
    return true;
}

void NativeAudioEngine::cleanupAfterFailedStart() noexcept {
    mIsRunning.store(false, std::memory_order_release);
    stopAndCloseOboeStream();

    int fd = mSocketFd.exchange(-1, std::memory_order_acq_rel);
    if (fd >= 0) {
        shutdown(fd, SHUT_RDWR);
        close(fd);
    }

    if (mReceiverThread.joinable()) {
        mReceiverThread.join();
    }

    mJitterBuffer.stop();
}

void NativeAudioEngine::stop() {
    mShuttingDown.store(true, std::memory_order_release);
    mIsRunning.store(false, std::memory_order_release);

    // Move reopen thread out under mReopenMutex, then join outside locks to prevent deadlock.
    std::thread reopenToJoin;
    {
        std::lock_guard<std::mutex> reopenLock(mReopenMutex);
        if (mReopenThread.joinable() &&
            mReopenThread.get_id() != std::this_thread::get_id()) {
            reopenToJoin = std::move(mReopenThread);
        }
    }
    if (reopenToJoin.joinable()) {
        reopenToJoin.join();
    }

    std::lock_guard<std::mutex> lock(mStartStopMutex);

    // 1. Unblock UDP recvfrom by shutting down and closing socket
    int fd = mSocketFd.exchange(-1, std::memory_order_acq_rel);
    if (fd >= 0) {
        shutdown(fd, SHUT_RDWR);
        close(fd);
    }

    // 2. Stop Oboe callback delivery and close stream
    stopAndCloseOboeStream();

    // 3. Join receiver thread
    if (mReceiverThread.joinable()) {
        mReceiverThread.join();
    }

    // 4. Stop and join JitterBuffer decode worker
    mJitterBuffer.stop();

    LOGI("NativeAudioEngine stopped cleanly");
}

bool NativeAudioEngine::openOboeStream() {
    std::lock_guard<std::mutex> lock(mStreamMutex);
    const bool btActive = mBluetoothRouteActive.load(std::memory_order_acquire);

    auto tryOpen = [&](oboe::SharingMode sharing, oboe::PerformanceMode perf, oboe::AudioApi api = oboe::AudioApi::Unspecified) -> bool {
        oboe::AudioStreamBuilder builder;
        builder.setDirection(oboe::Direction::Output)
            ->setFormat(oboe::AudioFormat::I16)
            ->setChannelCount(oboe::ChannelCount::Stereo)
            ->setSampleRate(48000)
            ->setFormatConversionAllowed(true)
            ->setSampleRateConversionQuality(
                btActive ? oboe::SampleRateConversionQuality::High : oboe::SampleRateConversionQuality::Medium
            )
            ->setUsage(oboe::Usage::Media)
            ->setContentType(oboe::ContentType::Music)
            ->setPerformanceMode(perf)
            ->setSharingMode(sharing)
            ->setSessionId(oboe::SessionId::Allocate)
            ->setDataCallback(this)
            ->setErrorCallback(this);

        if (api != oboe::AudioApi::Unspecified) {
            builder.setAudioApi(api);
        }

        oboe::Result result = builder.openStream(mAudioStream);
        if (result != oboe::Result::OK) {
            LOGW("Oboe openStream (api=%d, sharing=%d, perf=%d, bt=%d) failed: %s",
                 static_cast<int>(api), static_cast<int>(sharing), static_cast<int>(perf), static_cast<int>(btActive),
                 oboe::convertToText(result));
            mAudioStream.reset();
            return false;
        }

        int32_t burst = std::max<int32_t>(192, mAudioStream->getFramesPerBurst());
        int32_t cap = mAudioStream->getBufferCapacityInFrames();
        const bool effectiveBt = btActive || (burst >= 1920);
        int32_t targetStreamFrames = effectiveBt
            ? std::max(burst * 2, 1920)
            : (perf == oboe::PerformanceMode::LowLatency
                   ? std::max(burst * 3, 480)
                   : std::max(burst * 3, 720));
        if (cap > 0) {
            mAudioStream->setBufferSizeInFrames(std::min(cap, targetStreamFrames));
        }

        auto xrunInit = mAudioStream->getXRunCount();
        mLastOboeXRunCount = xrunInit ? xrunInit.value() : 0;
        mXRunCheckCounter = 0;

        int32_t actualSr = mAudioStream->getSampleRate();
        int32_t resolvedSr = actualSr > 0 ? actualSr : 48000;
        mStreamSampleRate.store(resolvedSr, std::memory_order_relaxed);
        mOpenedBluetoothRoute.store(effectiveBt, std::memory_order_release);
        recomputeEqualizerForSampleRate(resolvedSr);
        mJitterBuffer.onRouteChanged(effectiveBt, burst);

        LOGI("Oboe opened: bt=%d api=%d sharing=%d perf=%d sr=%d burst=%d bufFrames=%d cap=%d",
             static_cast<int>(btActive),
             static_cast<int>(mAudioStream->getAudioApi()),
             static_cast<int>(mAudioStream->getSharingMode()),
             static_cast<int>(mAudioStream->getPerformanceMode()),
             actualSr,
             burst,
             mAudioStream->getBufferSizeInFrames(),
             cap);
        return true;
    };

    // Never use SharingMode::Exclusive (silent MMAP bug on Android 14-17 HALs & breaks MIX_WITH_OTHERS).
    // For Bluetooth, try AAudio (Unspecified) with PerformanceMode::None first before falling back to OpenSLES.
    if (!btActive && mLowLatencyMode.load(std::memory_order_relaxed)) {
        if (tryOpen(oboe::SharingMode::Shared, oboe::PerformanceMode::LowLatency, oboe::AudioApi::Unspecified)) {
            return true;
        }
    }
    if (tryOpen(oboe::SharingMode::Shared, oboe::PerformanceMode::None, oboe::AudioApi::Unspecified)) {
        return true;
    }
    return tryOpen(oboe::SharingMode::Shared, oboe::PerformanceMode::None, oboe::AudioApi::OpenSLES);
}

bool NativeAudioEngine::startOboeStream() {
    std::lock_guard<std::mutex> lock(mStreamMutex);
    if (!mAudioStream) return false;

    oboe::Result result = mAudioStream->requestStart();
    if (result != oboe::Result::OK) {
        LOGE("Failed to start Oboe stream: %s", oboe::convertToText(result));
        return false;
    }
    return true;
}

void NativeAudioEngine::stopAndCloseOboeStream() {
    std::lock_guard<std::mutex> lock(mStreamMutex);
    if (mAudioStream) {
        mAudioStream->stop();
        mAudioStream->close();
        mAudioStream.reset();
    }
}

void NativeAudioEngine::scheduleStreamReopen() {
    std::thread oldReopenThread;
    {
        std::lock_guard<std::mutex> lock(mReopenMutex);
        if (mUseExternalOutput.load(std::memory_order_acquire)) {
            return;
        }
        if (!mIsRunning.load(std::memory_order_acquire) ||
            mShuttingDown.load(std::memory_order_acquire)) {
            return;
        }
        bool expected = false;
        if (!mReopenPending.compare_exchange_strong(expected, true)) {
            mReopenAgain.store(true, std::memory_order_release);
            return;
        }
        if (mReopenThread.joinable() &&
            mReopenThread.get_id() != std::this_thread::get_id()) {
            oldReopenThread = std::move(mReopenThread);
        }
    }

    if (oldReopenThread.joinable()) {
        oldReopenThread.join();
    }

    std::lock_guard<std::mutex> lock(mReopenMutex);
    if (mUseExternalOutput.load(std::memory_order_acquire) ||
        !mIsRunning.load(std::memory_order_acquire) ||
        mShuttingDown.load(std::memory_order_acquire)) {
        mReopenPending.store(false, std::memory_order_release);
        return;
    }

    mReopenThread = std::thread([this]() {
        LOGI("Oboe stream reopen worker started");
        do {
            if (mUseExternalOutput.load(std::memory_order_acquire)) break;
            mReopenAgain.store(false, std::memory_order_release);
            stopAndCloseOboeStream();

            mEqResetPending.store(true, std::memory_order_release);
            for (int retry = 0; retry < 5 && mIsRunning.load(std::memory_order_acquire) && !mShuttingDown.load(std::memory_order_acquire) && !mUseExternalOutput.load(std::memory_order_acquire); ++retry) {
                std::this_thread::sleep_for(std::chrono::milliseconds(120 * (1 << retry)));
                if (!mIsRunning.load(std::memory_order_acquire) || mShuttingDown.load(std::memory_order_acquire) || mUseExternalOutput.load(std::memory_order_acquire)) break;

                if (openOboeStream() && startOboeStream()) {
                    LOGI("Oboe stream successfully reopened on attempt %d", retry + 1);
                    break;
                }
            }
        } while (mReopenAgain.load(std::memory_order_acquire) && mIsRunning.load(std::memory_order_acquire) && !mShuttingDown.load(std::memory_order_acquire) && !mUseExternalOutput.load(std::memory_order_acquire));

        mReopenPending.store(false, std::memory_order_release);
    });
}

void NativeAudioEngine::onErrorAfterClose(oboe::AudioStream* /*stream*/, oboe::Result result) {
    if (mUseExternalOutput.load(std::memory_order_acquire)) {
        return;
    }
    LOGW("onErrorAfterClose fired: %s. Scheduling reopen.", oboe::convertToText(result));
    if (mIsRunning.load(std::memory_order_relaxed)) {
        scheduleStreamReopen();
    }
}

void NativeAudioEngine::processOutputBlock(int16_t* output, int32_t numFrames) {
    auto start_time = std::chrono::steady_clock::now();

    mJitterBuffer.observeCallbackFrames(numFrames);
    mJitterBuffer.readAudio(output, numFrames);

    if (mEqResetPending.exchange(false, std::memory_order_acquire)) {
        std::memset(mEqZ1, 0, sizeof(mEqZ1));
        std::memset(mEqZ2, 0, sizeof(mEqZ2));
        mLimiterEnv = 0.0;
    }

    uint64_t seq1 = mEqSeq.load(std::memory_order_acquire);
    if ((seq1 & 1ULL) == 0 && seq1 != mAudioEqSeq) {
        EqBandCoeffs tempCoeffs[5];
        bool tempEnabled = mEqStagingEnabled;
        double tempPreamp = mEqStagingPreamp;
        for (int b = 0; b < 5; ++b) {
            tempCoeffs[b] = mEqStagingCoeffs[b];
        }
        std::atomic_thread_fence(std::memory_order_acquire);
        uint64_t seq2 = mEqSeq.load(std::memory_order_acquire);
        if (seq1 == seq2) {
            for (int b = 0; b < 5; ++b) {
                mAudioEqCoeffs[b] = tempCoeffs[b];
            }
            mAudioEqEnabled = tempEnabled;
            mAudioEqPreamp = tempPreamp;
            mAudioEqSeq = seq1;
        }
    }

    if (mMuted.load(std::memory_order_relaxed)) {
        std::memset(output, 0, static_cast<size_t>(numFrames) * 2 * sizeof(int16_t));
        std::memset(mEqZ1, 0, sizeof(mEqZ1));
        std::memset(mEqZ2, 0, sizeof(mEqZ2));
        mLimiterEnv = 0.0;
    } else {
        const float gain = mVolumeGain.load(std::memory_order_relaxed);
        const bool applyGain = std::abs(gain - 1.0f) > 0.001f;
        const double sr = static_cast<double>(std::max<int32_t>(8000, mStreamSampleRate.load(std::memory_order_relaxed)));
        const double mixTarget = mAudioEqEnabled ? 1.0 : 0.0;
        const double mixStep = 1.0 / (0.012 * sr); // ~12 ms smooth wet/dry crossfade
        const double attCoeff = std::exp(-1.0 / (0.001 * sr));  // ~1 ms fast attack
        const double relCoeff = std::exp(-1.0 / (0.100 * sr));  // ~100 ms smooth release
        const double limThresh = 0.96;

        if (mAudioEqEnabled || mAudioEqMix > 0.0001 || (applyGain && gain > 1.0f)) {
            const double dGain = static_cast<double>(gain);
            const bool needLimiter = mAudioEqEnabled || mAudioEqMix > 0.0001 || gain > 1.0f;

            for (int n = 0; n < numFrames; ++n) {
                if (mAudioEqMix < mixTarget) {
                    mAudioEqMix = std::min(mixTarget, mAudioEqMix + mixStep);
                } else if (mAudioEqMix > mixTarget) {
                    mAudioEqMix = std::max(mixTarget, mAudioEqMix - mixStep);
                }
                const double wetMix = mAudioEqMix;
                const double dryMix = 1.0 - wetMix;

                double proc[2] = {0.0, 0.0};
                for (int ch = 0; ch < 2; ++ch) {
                    const double dry = output[n * 2 + ch] / 32768.0;
                    double mixed = dry;
                    if (wetMix > 0.0) {
                        double x = dry * mAudioEqPreamp;
                        bool stateOk = true;
                        for (int b = 0; b < 5; ++b) {
                            const auto& c = mAudioEqCoeffs[b];
                            if (!c.active) continue;
                            double y = c.b0 * x + mEqZ1[b][ch];
                            double nz1 = c.b1 * x - c.a1 * y + mEqZ2[b][ch];
                            double nz2 = c.b2 * x - c.a2 * y;
                            if (!std::isfinite(y) || !std::isfinite(nz1) || !std::isfinite(nz2)) {
                                mEqZ1[b][ch] = 0.0;
                                mEqZ2[b][ch] = 0.0;
                                stateOk = false;
                                break;
                            }
                            mEqZ1[b][ch] = nz1;
                            mEqZ2[b][ch] = nz2;
                            x = y;
                        }
                        if (!stateOk) {
                            x = dry;
                        }
                        mixed = dryMix * dry + wetMix * x;
                    }
                    if (applyGain) {
                        mixed *= dGain;
                    }
                    proc[ch] = mixed;
                }

                double limGain = 1.0;
                if (needLimiter) {
                    const double peak = std::max(std::abs(proc[0]), std::abs(proc[1]));
                    if (peak > mLimiterEnv) {
                        mLimiterEnv = attCoeff * mLimiterEnv + (1.0 - attCoeff) * peak;
                    } else {
                        mLimiterEnv = relCoeff * mLimiterEnv + (1.0 - relCoeff) * peak;
                    }
                    if (mLimiterEnv > limThresh) {
                        limGain = limThresh / mLimiterEnv;
                    }
                }

                for (int ch = 0; ch < 2; ++ch) {
                    double s = std::clamp(proc[ch] * limGain, -1.0, 1.0);
                    int32_t clamped = static_cast<int32_t>(s * 32767.0);
                    output[n * 2 + ch] = static_cast<int16_t>(std::clamp(clamped, -32768, 32767));
                }
            }

            for (int b = 0; b < 5; ++b) {
                for (int ch = 0; ch < 2; ++ch) {
                    if (std::abs(mEqZ1[b][ch]) < 1e-18) mEqZ1[b][ch] = 0.0;
                    if (std::abs(mEqZ2[b][ch]) < 1e-18) mEqZ2[b][ch] = 0.0;
                }
            }
        } else if (applyGain) {
            int total_samples = numFrames * 2;
            for (int i = 0; i < total_samples; ++i) {
                int32_t val = static_cast<int32_t>(output[i] * gain);
                output[i] = static_cast<int16_t>(std::clamp(val, -32768, 32767));
            }
        }
    }

    auto end_time = std::chrono::steady_clock::now();
    int64_t elapsed_micros = std::chrono::duration_cast<std::chrono::microseconds>(end_time - start_time).count();
    mTotalCallbackCount.fetch_add(1, std::memory_order_relaxed);
    mTotalCallbackMicros.fetch_add(elapsed_micros, std::memory_order_relaxed);

    int64_t current_max = mMaxCallbackMicros.load(std::memory_order_relaxed);
    while (elapsed_micros > current_max &&
           !mMaxCallbackMicros.compare_exchange_weak(current_max, elapsed_micros, std::memory_order_relaxed)) {}

    int64_t sr = std::max<int64_t>(8000, mStreamSampleRate.load(std::memory_order_relaxed));
    int64_t audio_duration_micros = (static_cast<int64_t>(numFrames) * 1000000LL) / sr;
    int64_t deadline_threshold_micros = audio_duration_micros / 4;
    if (elapsed_micros > deadline_threshold_micros) {
        mDeadlineMisses.fetch_add(1, std::memory_order_relaxed);
    }
}

oboe::DataCallbackResult NativeAudioEngine::onAudioReady(
    oboe::AudioStream* stream,
    void* audioData,
    int32_t numFrames) {
    processOutputBlock(static_cast<int16_t*>(audioData), numFrames);
    if (stream && !mBluetoothRouteActive.load(std::memory_order_relaxed) && ++mXRunCheckCounter >= 50) {
        mXRunCheckCounter = 0;
        auto xrunRes = stream->getXRunCount();
        if (xrunRes) {
            int32_t curXRuns = xrunRes.value();
            if (curXRuns > mLastOboeXRunCount) {
                mLastOboeXRunCount = curXRuns;
                int32_t burst = std::max<int32_t>(192, stream->getFramesPerBurst());
                int32_t cap = stream->getBufferCapacityInFrames();
                int32_t curBuf = stream->getBufferSizeInFrames();
                int32_t maxBuf = std::min(cap, std::max(burst * 6, 1440));
                if (curBuf > 0 && curBuf < maxBuf) {
                    stream->setBufferSizeInFrames(std::min(maxBuf, curBuf + burst));
                }
            }
        }
    }
    return oboe::DataCallbackResult::Continue;
}

int32_t NativeAudioEngine::renderExternalAudio(int16_t* output, int32_t numFrames) {
    if (!output || numFrames <= 0) return 0;
    if (!mIsRunning.load(std::memory_order_acquire) || !mUseExternalOutput.load(std::memory_order_acquire)) {
        std::memset(output, 0, static_cast<size_t>(numFrames) * 2 * sizeof(int16_t));
        return 0;
    }
    processOutputBlock(output, numFrames);
    return numFrames;
}

void NativeAudioEngine::setUseExternalOutput(bool useExternal) {
    bool prev = mUseExternalOutput.exchange(useExternal, std::memory_order_acq_rel);
    if (prev == useExternal) return;

    if (!mIsRunning.load(std::memory_order_acquire)) return;

    if (useExternal) {
        mReopenAgain.store(false, std::memory_order_release);
        std::thread reopenToJoin;
        {
            std::lock_guard<std::mutex> reopenLock(mReopenMutex);
            if (mReopenThread.joinable() && mReopenThread.get_id() != std::this_thread::get_id()) {
                reopenToJoin = std::move(mReopenThread);
            }
        }
        if (reopenToJoin.joinable()) {
            reopenToJoin.join();
        }
        mReopenPending.store(false, std::memory_order_release);
        stopAndCloseOboeStream();
        mEqResetPending.store(true, std::memory_order_release);
        mStreamSampleRate.store(48000, std::memory_order_relaxed);
        const bool isBt = mBluetoothRouteActive.load(std::memory_order_acquire);
        mJitterBuffer.onRouteChanged(isBt, isBt ? 480 : 240);
        LOGI("Switched live output backend -> External Android AudioTrack");
    } else {
        mEqResetPending.store(true, std::memory_order_release);
        LOGI("Switched live output backend -> Native Oboe");
        scheduleStreamReopen();
    }
}

bool NativeAudioEngine::isUsingExternalOutput() const {
    return mUseExternalOutput.load(std::memory_order_acquire);
}

int32_t NativeAudioEngine::getOutputBackendType() const {
    if (!mIsRunning.load(std::memory_order_acquire)) return 0;
    if (mUseExternalOutput.load(std::memory_order_acquire)) return 3;
    std::lock_guard<std::mutex> lock(mStreamMutex);
    if (!mAudioStream) return 0;
    return (mAudioStream->getAudioApi() == oboe::AudioApi::OpenSLES) ? 2 : 1;
}

void NativeAudioEngine::socketReceiverLoop() {
#ifdef __ANDROID__
    setpriority(PRIO_PROCESS, 0, -16);
#endif
    uint8_t buffer[4096];
    struct sockaddr_in client_addr{};
    socklen_t client_len = sizeof(client_addr);

    while (mIsRunning.load(std::memory_order_relaxed)) {
        int fd = mSocketFd.load(std::memory_order_relaxed);
        if (fd < 0) break;

        ssize_t bytes_read = recvfrom(fd, buffer, sizeof(buffer), 0,
                                      (struct sockaddr*)&client_addr, &client_len);
        if (bytes_read <= 0) {
            continue;
        }

        const int activeSlot = mActiveAllowedSlot.load(std::memory_order_acquire) & 1;
        const size_t allowedCount = mAllowedSenderCounts[activeSlot].load(std::memory_order_acquire);
        if (allowedCount > 0) {
            bool matched = false;
            const uint32_t srcIp = client_addr.sin_addr.s_addr;
            for (size_t i = 0; i < allowedCount && i < MAX_ALLOWED_SENDER_IPS; ++i) {
                if (mAllowedSenderIpv4Lists[activeSlot][i].load(std::memory_order_relaxed) == srcIp) {
                    matched = true;
                    break;
                }
            }
            if (!matched) {
                int64_t nowMs = std::chrono::duration_cast<std::chrono::milliseconds>(
                    std::chrono::steady_clock::now().time_since_epoch()).count();
                int64_t lastLog = mLastIpDropLogMs.load(std::memory_order_relaxed);
                if (nowMs - lastLog > 2000 && mLastIpDropLogMs.compare_exchange_strong(lastLog, nowMs, std::memory_order_relaxed)) {
                    char droppedIp[INET_ADDRSTRLEN] = {0};
                    inet_ntop(AF_INET, &(client_addr.sin_addr), droppedIp, INET_ADDRSTRLEN);
                    LOGW("Dropped UDP 5004 audio from %s (not in allowed sender whitelist: %s)",
                         droppedIp, getAllowedSenderIp().c_str());
                }
                continue;
            }
        } else if (mRequireAllowedSender.load(std::memory_order_acquire)) {
            continue;
        }

        // Cache sender IP address for auto-discovery
        char ip_str[INET_ADDRSTRLEN];
        if (inet_ntop(AF_INET, &(client_addr.sin_addr), ip_str, INET_ADDRSTRLEN)) {
            std::lock_guard<std::mutex> lock(mSenderIpMutex);
            mLastSenderIp = ip_str;
        }

        // Optional Party Mode mesh relay with 4-hop TTL loop prevention
        if (mPartyRelayEnabled.load(std::memory_order_relaxed) && bytes_read >= 12) {
            uint8_t rawCodec = buffer[8];
            uint8_t hopCount = (rawCodec >> 4) & 0x07;
            if (hopCount < 4) {
                uint8_t relayBuf[4096];
                std::memcpy(relayBuf, buffer, static_cast<size_t>(bytes_read));
                relayBuf[8] = (rawCodec & 0x8F) | static_cast<uint8_t>(((hopCount + 1) & 0x07) << 4);
                std::lock_guard<std::mutex> pLock(mPartyPeersMutex);
                for (const auto& peerAddr : mPartyPeerAddrs) {
                    if (peerAddr.sin_addr.s_addr != client_addr.sin_addr.s_addr) {
                        sendto(fd, relayBuf, static_cast<size_t>(bytes_read), 0,
                               (const struct sockaddr*)&peerAddr, sizeof(peerAddr));
                    }
                }
            }
        }

        // Deserialize and enqueue packet into bounded jitter buffer
        AudioPacket pkt;
        if (pkt.deserialize(buffer, bytes_read)) {
            mJitterBuffer.pushPacket(pkt);
        }
    }
}

void NativeAudioEngine::setTargetBufferMs(float target_ms) {
    float safe = std::isfinite(target_ms) ? std::clamp(target_ms, 10.0f, 200.0f) : 30.0f;
    mJitterBuffer.setTargetBufferMs(safe);
}

float NativeAudioEngine::getTargetBufferMs() {
    return mJitterBuffer.getTargetBufferMs();
}

void NativeAudioEngine::setAutoMode(bool enabled) {
    mJitterBuffer.setAutoMode(enabled);
}

bool NativeAudioEngine::isAutoMode() {
    return mJitterBuffer.isAutoMode();
}

void NativeAudioEngine::setMuted(bool muted) {
    mMuted.store(muted, std::memory_order_relaxed);
}

bool NativeAudioEngine::isMuted() const {
    return mMuted.load(std::memory_order_relaxed);
}

void NativeAudioEngine::setVolumeGain(float gain) {
    float safe = std::isfinite(gain) ? std::clamp(gain, 0.0f, 2.0f) : 1.0f;
    mVolumeGain.store(safe, std::memory_order_relaxed);
}

float NativeAudioEngine::getVolumeGain() const {
    return mVolumeGain.load(std::memory_order_relaxed);
}

void NativeAudioEngine::setLowLatencyMode(bool lowLatency) {
    bool prev = mLowLatencyMode.exchange(lowLatency, std::memory_order_relaxed);
    if (prev != lowLatency && mIsRunning.load(std::memory_order_relaxed) && !mUseExternalOutput.load(std::memory_order_relaxed)) {
        scheduleStreamReopen();
    }
}

bool NativeAudioEngine::isLowLatencyMode() const {
    return mLowLatencyMode.load(std::memory_order_relaxed);
}

void NativeAudioEngine::setEnableAudioEffects(bool enabled) {
    bool prev = mEnableAudioEffects.exchange(enabled, std::memory_order_relaxed);
    if (prev != enabled && mIsRunning.load(std::memory_order_relaxed) && !mUseExternalOutput.load(std::memory_order_relaxed)) {
        scheduleStreamReopen();
    }
}

bool NativeAudioEngine::isEnableAudioEffects() const {
    return mEnableAudioEffects.load(std::memory_order_relaxed);
}

void NativeAudioEngine::setBluetoothRouteActive(bool isBluetooth, bool forceReopen) {
    bool prev = mBluetoothRouteActive.exchange(isBluetooth, std::memory_order_acq_rel);
    mJitterBuffer.setBluetoothMode(isBluetooth);
    if (mUseExternalOutput.load(std::memory_order_acquire)) {
        if (prev != isBluetooth || forceReopen) {
            mJitterBuffer.onRouteChanged(isBluetooth, isBluetooth ? 480 : 240);
        }
        return;
    }
    if (!mIsRunning.load(std::memory_order_acquire)) {
        return;
    }
    // Avoid force-closing/reopening Oboe when AudioStreamService fires redundant route callbacks
    if (prev == isBluetooth && !forceReopen) {
        return;
    }
    // If Oboe's own onErrorAfterClose already kicked off a reopen, only reopen again if it already
    // opened with the stale Bluetooth flag.
    if (mReopenPending.load(std::memory_order_acquire) &&
        mOpenedBluetoothRoute.load(std::memory_order_acquire) == isBluetooth) {
        LOGI("Bluetooth route updated (%d) while Oboe reopen already pending — skipping redundant reopen",
             static_cast<int>(isBluetooth));
        return;
    }
    LOGI("Audio route changed (bluetooth=%d, force=%d) — reopening Oboe stream",
         static_cast<int>(isBluetooth), static_cast<int>(forceReopen));
    scheduleStreamReopen();
}

bool NativeAudioEngine::isBluetoothRouteActive() const {
    return mBluetoothRouteActive.load(std::memory_order_acquire);
}

void NativeAudioEngine::setPartyRelayEnabled(bool enabled) {
    mPartyRelayEnabled.store(enabled, std::memory_order_relaxed);
}

bool NativeAudioEngine::isPartyRelayEnabled() const {
    return mPartyRelayEnabled.load(std::memory_order_relaxed);
}

void NativeAudioEngine::setPartyPeers(const std::vector<std::string>& peers) {
    std::vector<struct sockaddr_in> addrs;
    for (const auto& p : peers) {
        struct sockaddr_in sa{};
        sa.sin_family = AF_INET;
        sa.sin_port = htons(5004);
        if (inet_pton(AF_INET, p.c_str(), &(sa.sin_addr)) > 0) {
            addrs.push_back(sa);
        }
    }
    std::lock_guard<std::mutex> lock(mPartyPeersMutex);
    mPartyPeerAddrs = std::move(addrs);
}

void NativeAudioEngine::recomputeEqualizerForSampleRate(int32_t sampleRate) {
    float b0 = mEqGainsDb[0].load(std::memory_order_relaxed);
    float b1 = mEqGainsDb[1].load(std::memory_order_relaxed);
    float b2 = mEqGainsDb[2].load(std::memory_order_relaxed);
    float b3 = mEqGainsDb[3].load(std::memory_order_relaxed);
    float b4 = mEqGainsDb[4].load(std::memory_order_relaxed);
    bool en = mEqUserEnabled.load(std::memory_order_relaxed);
    if (en) {
        mStreamSampleRate.store(sampleRate > 0 ? sampleRate : 48000, std::memory_order_relaxed);
        setEqualizerBands(true, b0, b1, b2, b3, b4);
    }
}

void NativeAudioEngine::setEqualizerBands(bool enabled, float b0, float b1, float b2, float b3, float b4) {
    mEqUserEnabled.store(enabled, std::memory_order_relaxed);
    auto sanitize = [](float v) -> float {
        return std::isfinite(v) ? std::clamp(v, -12.0f, 12.0f) : 0.0f;
    };
    float bands[5] = {
        sanitize(b0),
        sanitize(b1),
        sanitize(b2),
        sanitize(b3),
        sanitize(b4)
    };
    float maxPosDb = 0.0f;
    for (int i = 0; i < 5; ++i) {
        mEqGainsDb[i].store(bands[i], std::memory_order_relaxed);
        if (bands[i] > maxPosDb) maxPosDb = bands[i];
    }

    constexpr double PI = 3.14159265358979323846;
    const double freqs[5] = {60.0, 230.0, 910.0, 3600.0, 14000.0};
    const double sr = static_cast<double>(std::max<int32_t>(8000, mStreamSampleRate.load(std::memory_order_relaxed)));
    const double q = 1.15;
    bool any_active = false;
    EqBandCoeffs computed[5];

    for (int i = 0; i < 5; ++i) {
        double gainDb = bands[i];
        if (std::abs(gainDb) <= 0.05) {
            computed[i] = {1.0, 0.0, 0.0, 0.0, 0.0, false};
            continue;
        }
        any_active = true;
        double fc = std::min(freqs[i], 0.45 * sr);
        double A = std::pow(10.0, gainDb / 40.0);
        double w0 = 2.0 * PI * fc / sr;
        double alpha = std::sin(w0) / (2.0 * q);
        double cos_w0 = std::cos(w0);

        double b_0 = 1.0 + alpha * A;
        double b_1 = -2.0 * cos_w0;
        double b_2 = 1.0 - alpha * A;
        double a_0 = 1.0 + alpha / A;
        double a_1 = -2.0 * cos_w0;
        double a_2 = 1.0 - alpha / A;

        computed[i] = {
            b_0 / a_0,
            b_1 / a_0,
            b_2 / a_0,
            a_1 / a_0,
            a_2 / a_0,
            true
        };
    }

    const double preamp = (any_active && maxPosDb > 0.05f)
        ? std::pow(10.0, -0.75 * static_cast<double>(maxPosDb) / 20.0)
        : 1.0;

    std::lock_guard<std::mutex> lock(mEqWriteMutex);
    uint64_t seq = mEqSeq.load(std::memory_order_relaxed);
    mEqSeq.store(seq + 1, std::memory_order_release); // Odd: write in progress
    std::atomic_thread_fence(std::memory_order_release);

    for (int i = 0; i < 5; ++i) {
        mEqStagingCoeffs[i] = computed[i];
    }
    mEqStagingPreamp = preamp;
    mEqStagingEnabled = enabled && any_active;

    mEqSeq.store(seq + 2, std::memory_order_release); // Even: consistent snapshot ready
}

int32_t NativeAudioEngine::getAudioSessionId() const {
    std::lock_guard<std::mutex> lock(mStreamMutex);
    if (mAudioStream) {
        return mAudioStream->getSessionId();
    }
    return 0;
}

JitterStats NativeAudioEngine::getStats() {
    return mJitterBuffer.getStats();
}

AdvancedEngineStats NativeAudioEngine::getAdvancedStats() {
    AdvancedEngineStats adv;
    JitterStatsSnapshot jStats = mJitterBuffer.getStatsSnapshot();

    adv.bufferMs = jStats.bufferMs;
    adv.targetMs = jStats.targetMs;
    adv.underruns = jStats.underruns;
    adv.lostPackets = jStats.lostPackets;
    adv.latePackets = jStats.latePackets;
    adv.duplicatePackets = jStats.duplicatePackets;
    adv.concealedPackets = jStats.concealedPackets;
    adv.intentionalDriftDrops = jStats.intentionalDriftDrops;
    adv.packetQueueOverflowDrops = jStats.packetQueueOverflowDrops;
    adv.pcmRingOverflowDrops = jStats.pcmRingOverflowDrops;
    adv.pcmRingUnderrunFrames = jStats.pcmRingUnderrunFrames;
    adv.pcmRingAvailableFrames = jStats.pcmRingAvailableFrames;
    adv.rxPps = static_cast<double>(jStats.rxPacketsPerSecond);
    adv.activeCodec = jStats.activeCodec;
    adv.autoMode = jStats.autoMode;

    uint64_t count = mTotalCallbackCount.load(std::memory_order_relaxed);
    uint64_t totalMicros = mTotalCallbackMicros.load(std::memory_order_relaxed);
    adv.callbackAverageMicros = (count > 0) ? (static_cast<double>(totalMicros) / static_cast<double>(count)) : 0.0;
    adv.callbackMaxMicros = mMaxCallbackMicros.load(std::memory_order_relaxed);
    adv.callbackDeadlineMisses = mDeadlineMisses.load(std::memory_order_relaxed);

    return adv;
}

std::string NativeAudioEngine::getSenderIp() {
    std::lock_guard<std::mutex> lock(mSenderIpMutex);
    return mLastSenderIp;
}

void NativeAudioEngine::setAllowedSenderIp(const std::string& ip, bool requireMatch) {
    uint32_t parsed[MAX_ALLOWED_SENDER_IPS]{};
    size_t count = 0;
    std::string normalized;

    if (!ip.empty()) {
        std::vector<std::pair<std::string, uint32_t>> entries;
        size_t start = 0;
        while (start <= ip.size()) {
            size_t comma = ip.find(',', start);
            std::string token = (comma == std::string::npos)
                ? ip.substr(start)
                : ip.substr(start, comma - start);
            size_t first = token.find_first_not_of(" \t\r\n");
            size_t last = token.find_last_not_of(" \t\r\n");
            if (first != std::string::npos) {
                token = token.substr(first, last - first + 1);
                if (!token.empty() && token != "0.0.0.0" && token != "255.255.255.255") {
                    struct in_addr addr{};
                    if (inet_pton(AF_INET, token.c_str(), &addr) == 1) {
                        bool dup = false;
                        for (const auto& entry : entries) {
                            if (entry.second == addr.s_addr) {
                                dup = true;
                                break;
                            }
                        }
                        if (!dup) {
                            entries.emplace_back(token, addr.s_addr);
                        }
                    }
                }
            }
            if (comma == std::string::npos) break;
            start = comma + 1;
        }
        std::sort(entries.begin(), entries.end(), [](const auto& a, const auto& b) {
            return a.first < b.first;
        });
        for (const auto& entry : entries) {
            if (count >= MAX_ALLOWED_SENDER_IPS) break;
            parsed[count++] = entry.second;
            if (!normalized.empty()) normalized += ",";
            normalized += entry.first;
        }
    }

    std::lock_guard<std::mutex> lock(mAllowedSenderMutex);
    if (normalized == mAllowedSenderIp &&
        requireMatch == mRequireAllowedSender.load(std::memory_order_relaxed)) {
        return;
    }

    const int nextSlot = 1 - (mActiveAllowedSlot.load(std::memory_order_relaxed) & 1);
    for (size_t i = 0; i < count; ++i) {
        mAllowedSenderIpv4Lists[nextSlot][i].store(parsed[i], std::memory_order_relaxed);
    }
    mAllowedSenderCounts[nextSlot].store(count, std::memory_order_release);
    mRequireAllowedSender.store(requireMatch, std::memory_order_release);
    mActiveAllowedSlot.store(nextSlot, std::memory_order_release);
    mAllowedSenderIp = normalized;

    if (count > 0) {
        LOGI("Source-IP audio filter locked to [%s] (%zu IP(s), requireMatch=%d)",
             mAllowedSenderIp.c_str(), count, static_cast<int>(requireMatch));
    }
}

std::string NativeAudioEngine::getAllowedSenderIp() const {
    std::lock_guard<std::mutex> lock(mAllowedSenderMutex);
    return mAllowedSenderIp;
}
