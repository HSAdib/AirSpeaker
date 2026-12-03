#include "jitter_buffer.h"
#include <algorithm>
#include <cmath>
#ifdef __ANDROID__
#include <sys/resource.h>
#endif

static inline int32_t seqDiff(uint32_t a, uint32_t b) {
    return static_cast<int32_t>(a - b);
}

static inline int64_t getNowMs() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();
}

static inline void applyStartupRamp(int16_t* decodedBuf, int totalFrames) {
    const int rampFrames = std::min(totalFrames, 96);
    for (int f = 0; f < rampFrames; ++f) {
        const float g = static_cast<float>(f) / static_cast<float>(rampFrames);
        decodedBuf[f * 2] = static_cast<int16_t>(decodedBuf[f * 2] * g);
        decodedBuf[f * 2 + 1] = static_cast<int16_t>(decodedBuf[f * 2 + 1] * g);
    }
}

static inline void applyZeroFadeIn(int16_t* decodedBuf, int totalFrames) {
    const int fadeFrames = std::min(128, totalFrames);
    for (int f = 0; f < fadeFrames; ++f) {
        const float alpha = static_cast<float>(f + 1) / static_cast<float>(fadeFrames);
        for (int ch = 0; ch < 2; ++ch) {
            const size_t idx = static_cast<size_t>(f * 2 + ch);
            decodedBuf[idx] = static_cast<int16_t>(decodedBuf[idx] * alpha);
        }
    }
}

JitterBuffer::JitterBuffer() {
    auto now = std::chrono::steady_clock::now();
    int64_t nowMs = getNowMs();
    mLastPacketRecvTimeMs.store(nowMs, std::memory_order_relaxed);
    mLastPpsCalcTimeMs.store(nowMs, std::memory_order_relaxed);
    mLastUnderrunAdaptTime = now - std::chrono::milliseconds(500);
    mLastDecayAdaptTime = now;

    mOpusDecoder.init(48000, 2);
    mLastValidFrame.resize(480 * 2, 0);
}

JitterBuffer::~JitterBuffer() {
    stop();
}

void JitterBuffer::start() {
    if (mIsRunning.exchange(true, std::memory_order_acq_rel)) return;
    reset();
    mIsRunning.store(true, std::memory_order_release);
    mDecodeThread = std::thread(&JitterBuffer::decodeWorkerLoop, this);
}

void JitterBuffer::stop() {
    if (!mIsRunning.exchange(false, std::memory_order_acq_rel)) return;
    {
        std::lock_guard<std::mutex> lock(mConditionMutex);
        mCondition.notify_all();
    }
    if (mDecodeThread.joinable()) {
        mDecodeThread.join();
    }
    reset();
}

void JitterBuffer::reset() {
    {
        std::lock_guard<std::mutex> lock(mPacketMutex);
        mPacketMap.clear();
        mFirstPacket = true;
        mHighestSeq64 = 0;
        mQueuedPacketCount.store(0, std::memory_order_relaxed);
    }
    mTotalRxPackets.store(0, std::memory_order_relaxed);
    mRxPacketsInterval.store(0, std::memory_order_relaxed);
    mCurrentRxPps.store(0, std::memory_order_relaxed);
    int64_t resetNowMs = getNowMs();
    mLastPpsCalcTimeMs.store(resetNowMs, std::memory_order_relaxed);
    mLastPacketRecvTimeMs.store(resetNowMs, std::memory_order_relaxed);
    mLateCount.store(0, std::memory_order_relaxed);
    mDuplicatePackets.store(0, std::memory_order_relaxed);
    mPacketQueueOverflowDrops.store(0, std::memory_order_relaxed);
    mUnderrunCount.store(0, std::memory_order_relaxed);
    mLostCount.store(0, std::memory_order_relaxed);
    mConcealedPackets.store(0, std::memory_order_relaxed);
    mIntentionalDriftDrops.store(0, std::memory_order_relaxed);
    mStreamResetPending.store(false, std::memory_order_release);
    mRouteResyncPending.store(false, std::memory_order_release);
    mPlayingAudio.store(false, std::memory_order_release);
    mObservedCallbackFrames.store(240, std::memory_order_relaxed);
    mPcmRingBuffer.reset();

    // Reset worker state
    mHasStarted = false;
    mIsPrebuffering = true;
    mHasPlayedAudio = false;
    mExpectedSeq = 0;
    mConsecutiveLosses = 0;
    mCrossfadeNextFrame = false;
    mRecoveringFromUnderrun = false;
    mLastObservedRingUnderrunFrames = 0;
    mHasMissingSeqTracked = false;
    mMissingSeqTracked = 0;
    mMissingSeqStartMs = 0;
    mExcessBufferSinceMs = 0;
    mLastGentleTrimMs = 0;
    mLastUnderrunAdaptTime = std::chrono::steady_clock::now() - std::chrono::milliseconds(500);
    mLastFrameSamplesPerCh = 240;
    mPacketDurationMs.store(5.0f, std::memory_order_relaxed);
    std::fill(mLastValidFrame.begin(), mLastValidFrame.end(), 0);
    mLastRingUnderrunMs = 0;
    mRecentUnderrunCount = 0;
    mLowBufferSinceMs = 0;
    mLastConcealedL = 0;
    mLastConcealedR = 0;
    mLastReadSampleL = 0;
    mLastReadSampleR = 0;

    mWorkerExpectedSeq.store(0, std::memory_order_relaxed);
    float cfg = std::clamp(mConfiguredTargetBufferMs.load(std::memory_order_relaxed), 10.0f, 200.0f);
    bool isAuto = mAutoMode.load(std::memory_order_relaxed);
    bool isBt = mBluetoothMode.load(std::memory_order_acquire);
    float baseline = isAuto
        ? (isBt ? std::max(cfg, 140.0f) : std::max(cfg, 40.0f))
        : cfg;
    mLocalTargetBufferMs = baseline;
    mLastAppliedConfiguredTargetMs = cfg;
    mEffectiveTargetBufferMs.store(baseline, std::memory_order_relaxed);
    mReportedTargetBufferMs.store(baseline, std::memory_order_relaxed);
}

void JitterBuffer::pushPacket(const uint8_t* wireData, size_t size) {
    AudioPacket pkt;
    if (!pkt.deserialize(wireData, size)) return;
    pushPacket(pkt);
}

void JitterBuffer::pushPacket(const AudioPacket& packet) {
    if (packet.payload.empty() || packet.payload.size() > 4096) {
        return;
    }
    mTotalRxPackets.fetch_add(1, std::memory_order_relaxed);

    int64_t nowMs = getNowMs();
    int64_t prevRecvMs = mLastPacketRecvTimeMs.exchange(nowMs, std::memory_order_relaxed);
    int64_t gapSinceLastPacketMs = (prevRecvMs > 0) ? (nowMs - prevRecvMs) : 0;

    // Calculate packets-per-second (PPS) atomically every 250ms
    mRxPacketsInterval.fetch_add(1, std::memory_order_relaxed);
    int64_t lastPpsMs = mLastPpsCalcTimeMs.load(std::memory_order_relaxed);
    int64_t elapsedMs = nowMs - lastPpsMs;
    if (elapsedMs >= 250) {
        if (mLastPpsCalcTimeMs.compare_exchange_strong(lastPpsMs, nowMs, std::memory_order_relaxed)) {
            uint64_t count = mRxPacketsInterval.exchange(0, std::memory_order_relaxed);
            mCurrentRxPps.store((count * 1000) / std::max<int64_t>(1, elapsedMs), std::memory_order_relaxed);
        }
    } else if (mCurrentRxPps.load(std::memory_order_relaxed) == 0) {
        mCurrentRxPps.store(1, std::memory_order_relaxed);
    }

    // Packet insertion and bounded queue management
    {
        std::lock_guard<std::mutex> lock(mPacketMutex);

        uint32_t expected = mWorkerExpectedSeq.load(std::memory_order_relaxed);

        // Detect sender restart (seq reset to 1..15) or true stream stop > 2500ms (do not wipe on brief Wi-Fi stalls)
        if (gapSinceLastPacketMs > 2500 || (expected > 30 && expected < 0xFFFE0000U && packet.header.seq < 15)) {
            mPacketMap.clear();
            mFirstPacket = true;
            mHighestSeq64 = 0;
            mWorkerExpectedSeq.store(packet.header.seq, std::memory_order_relaxed);
            mStreamResetPending.store(true, std::memory_order_release);
            expected = packet.header.seq;
        }

        if (expected > 0) {
            int32_t diff = seqDiff(packet.header.seq, expected);
            if (diff < 0 && diff > -200) {
                mLateCount.fetch_add(1, std::memory_order_relaxed);
                return;
            }
        }

        uint32_t seq32 = packet.header.seq;
        uint64_t seq64;
        if (mFirstPacket) {
            mHighestSeq64 = seq32;
            seq64 = seq32;
            mFirstPacket = false;
        } else {
            int32_t diff = seqDiff(seq32, static_cast<uint32_t>(mHighestSeq64));
            seq64 = static_cast<uint64_t>(static_cast<int64_t>(mHighestSeq64) + diff);
            if (diff > 0) {
                mHighestSeq64 = seq64;
            }
        }

        if (mPacketMap.find(seq64) != mPacketMap.end()) {
            mDuplicatePackets.fetch_add(1, std::memory_order_relaxed);
            return;
        }

        mPacketMap[seq64] = packet;

        // Section 4: Hard capacity bound (256 packets = ~1.28s at 5ms/frame)
        while (mPacketMap.size() > MAX_PACKET_QUEUE_SIZE) {
            mPacketMap.erase(mPacketMap.begin());
            mPacketQueueOverflowDrops.fetch_add(1, std::memory_order_relaxed);
        }

        mQueuedPacketCount.store(mPacketMap.size(), std::memory_order_relaxed);
    }

    // Notify decode worker that data is available
    mCondition.notify_one();
}

int JitterBuffer::readAudio(int16_t* out_samples, int num_frames) {
    if (!out_samples || num_frames <= 0) return 0;
    if (!mPlayingAudio.load(std::memory_order_acquire)) {
        std::memset(out_samples, 0, static_cast<size_t>(num_frames) * 2 * sizeof(int16_t));
        mLastReadSampleL = 0;
        mLastReadSampleR = 0;
        return 0;
    }
    // REAL-TIME SAFE: Delegates directly to lock-free SPSC PCM Ring Buffer.
    // ZERO mutexes, ZERO allocations, ZERO opus decodes.
    int got = mPcmRingBuffer.readFrames(out_samples, num_frames);
    if (got > 0) {
        mLastReadSampleL = out_samples[(got - 1) * 2];
        mLastReadSampleR = out_samples[(got - 1) * 2 + 1];
    }
    if (got < num_frames && (mLastReadSampleL != 0 || mLastReadSampleR != 0)) {
        float l = static_cast<float>(mLastReadSampleL);
        float r = static_cast<float>(mLastReadSampleR);
        for (int f = got; f < num_frames; ++f) {
            l *= 0.90f;
            r *= 0.90f;
            if (std::abs(l) < 1.0f) l = 0.0f;
            if (std::abs(r) < 1.0f) r = 0.0f;
            out_samples[f * 2] = static_cast<int16_t>(std::lround(l));
            out_samples[f * 2 + 1] = static_cast<int16_t>(std::lround(r));
            if (l == 0.0f && r == 0.0f) break;
        }
        mLastReadSampleL = static_cast<int16_t>(std::lround(l));
        mLastReadSampleR = static_cast<int16_t>(std::lround(r));
    }
    return got;
}

void JitterBuffer::decodeWorkerLoop() {
#ifdef __ANDROID__
    setpriority(PRIO_PROCESS, 0, -16);
#endif
    int16_t decoded_buf[960 * 2]; // Scratch buffer for up to 20ms at 48kHz stereo

    while (mIsRunning.load(std::memory_order_acquire)) {
        bool didWork = processPackets(decoded_buf);
        if (!mIsRunning.load(std::memory_order_relaxed)) break;

        if (!didWork) {
            std::unique_lock<std::mutex> lock(mConditionMutex);
            if (mQueuedPacketCount.load(std::memory_order_relaxed) == 0) {
                mCondition.wait_for(lock, std::chrono::milliseconds(5), [this] {
                    return !mIsRunning.load(std::memory_order_relaxed) ||
                           mQueuedPacketCount.load(std::memory_order_relaxed) > 0 ||
                           mRouteResyncPending.load(std::memory_order_acquire);
                });
            } else {
                // Ring buffer is already full or still prebuffering — wake up after 0.5ms to keep PCM topped up
                mCondition.wait_for(lock, std::chrono::microseconds(500), [this] {
                    return !mIsRunning.load(std::memory_order_relaxed) ||
                           mStreamResetPending.load(std::memory_order_acquire) ||
                           mRouteResyncPending.load(std::memory_order_acquire);
                });
            }
        }
    }
}

bool JitterBuffer::processPackets(int16_t* decoded_buf) {
    int64_t nowMs = getNowMs();
    int64_t sinceLastRxMs = nowMs - mLastPacketRecvTimeMs.load(std::memory_order_relaxed);

    if (sinceLastRxMs > 1500) {
        mCurrentRxPps.store(0, std::memory_order_relaxed);
    }

    // Apply cross-thread configuration changes up front so telemetry always matches the active slider
    bool autoMode = mAutoMode.load(std::memory_order_relaxed);
    const bool btMode = mBluetoothMode.load(std::memory_order_acquire);
    float configured = std::clamp(mConfiguredTargetBufferMs.load(std::memory_order_relaxed), 10.0f, 200.0f);
    if (!autoMode || configured != mLastAppliedConfiguredTargetMs) {
        mLocalTargetBufferMs = autoMode
            ? (btMode ? std::max(configured, 140.0f) : std::max(configured, 40.0f))
            : configured;
        mLastAppliedConfiguredTargetMs = configured;
    }
    adaptTargetBuffer();

    const size_t initialSampleRate = (mSampleRate.load(std::memory_order_relaxed) > 0)
        ? static_cast<size_t>(mSampleRate.load(std::memory_order_relaxed))
        : 48000;
    const size_t obsFrames = mObservedCallbackFrames.load(std::memory_order_relaxed);

    auto computeBufferingTargets = [&](size_t sr) -> std::pair<size_t, float> {
        const size_t packetFrames = std::clamp<size_t>(
            static_cast<size_t>(std::llround(
                (static_cast<double>(sr) *
                 std::clamp(mPacketDurationMs.load(std::memory_order_relaxed), 2.5f, 20.0f)) / 1000.0
            )),
            120,
            960
        );
        const size_t callbackFloor = obsFrames + packetFrames;

        if (btMode) {
            // Bluetooth A2DP HALs pull in large bursts (observed up to 5,643 frames = 117.5 ms).
            // Always maintain >= 140 ms (6,720 frames) in the PCM ring on Bluetooth (even when the
            // user leaves Manual 10 ms selected for wired gaming) so a single BT HAL burst never underruns.
            float target = autoMode
                ? std::clamp(std::max(mLocalTargetBufferMs, 140.0f), 10.0f, 200.0f)
                : std::clamp(mLocalTargetBufferMs, 10.0f, 200.0f);
            const size_t btMinFrames = std::max<size_t>(6720, obsFrames + 960);
            size_t desiredRing = static_cast<size_t>(
                std::llround((static_cast<double>(sr) * std::min<double>(std::max(target, 140.0f) * 0.85, 170.0)) / 1000.0)
            );
            size_t lw = std::clamp<size_t>(
                std::max({callbackFloor, btMinFrames, desiredRing}),
                btMinFrames,
                9600
            );
            return {lw, target};
        }

        if (!autoMode) {
            float target = std::clamp(mLocalTargetBufferMs, 10.0f, 200.0f);
            size_t targetFrames = static_cast<size_t>(
                std::llround((static_cast<double>(sr) * static_cast<double>(target)) / 1000.0)
            );
            size_t desiredRing = static_cast<size_t>(
                std::llround((static_cast<double>(sr) * static_cast<double>(target) * 0.80) / 1000.0)
            );
            const size_t routeFloor = (target >= 25.0f)
                ? std::max<size_t>(960, std::max(callbackFloor, obsFrames * 2))
                : callbackFloor;
            size_t lw = std::clamp<size_t>(
                std::max(routeFloor, (target <= 15.0f) ? targetFrames : desiredRing),
                240,
                6144
            );
            return {lw, target};
        }

        float target = std::clamp(std::max(mLocalTargetBufferMs, 40.0f), 10.0f, 200.0f);
        size_t lw;
        if (target <= 42.0f) {
            const size_t minWiredFrames = (target >= 35.0f) ? 1440 : 960;
            lw = std::clamp<size_t>(std::max({callbackFloor, obsFrames * 2, minWiredFrames}), minWiredFrames, 6144);
        } else {
            size_t scaledRing = static_cast<size_t>(
                std::llround((static_cast<double>(sr) * std::min<double>(target * 0.65, 110.0)) / 1000.0)
            );
            lw = std::clamp<size_t>(std::max({callbackFloor, obsFrames * 3, scaledRing}), 960, 5280);
        }
        return {lw, target};
    };

    auto [initialLowWater, initialEffectiveTarget] = computeBufferingTargets(initialSampleRate);
    mEffectiveTargetBufferMs.store(initialEffectiveTarget, std::memory_order_relaxed);
    mReportedTargetBufferMs.store(
        autoMode ? initialEffectiveTarget : std::clamp(configured, 10.0f, 200.0f),
        std::memory_order_relaxed
    );

    uint64_t curRingUnderruns = mPcmRingBuffer.underrunFrames();
    if (!mIsPrebuffering && mHasPlayedAudio && curRingUnderruns > mLastObservedRingUnderrunFrames) {
        mLastObservedRingUnderrunFrames = curRingUnderruns;
        if (mLastRingUnderrunMs > 0 && (nowMs - mLastRingUnderrunMs) <= 350) {
            mRecentUnderrunCount++;
        } else {
            mRecentUnderrunCount = 1;
        }
        mLastRingUnderrunMs = nowMs;

        if (mPcmRingBuffer.getOccupiedFrames() == 0 && mRecentUnderrunCount >= 2) {
            mIsPrebuffering = true;
            mPlayingAudio.store(false, std::memory_order_release);
            mRecentUnderrunCount = 0;
            mLowBufferSinceMs = 0;
        } else if (mPcmRingBuffer.getOccupiedFrames() == 0) {
            mRecoveringFromUnderrun = true;
        }
        if (autoMode) {
            auto nowTp = std::chrono::steady_clock::now();
            auto sinceLastBumpMs = std::chrono::duration_cast<std::chrono::milliseconds>(nowTp - mLastUnderrunAdaptTime).count();
            if (sinceLastBumpMs >= 400) {
                mLocalTargetBufferMs = std::min(160.0f, mLocalTargetBufferMs + 10.0f);
                mLastUnderrunAdaptTime = nowTp;
            }
        }
    }

    if (mRouteResyncPending.exchange(false, std::memory_order_acq_rel) && mHasStarted) {
        mCrossfadeNextFrame = true;
        mExcessBufferSinceMs = 0;
        mLastGentleTrimMs = 0;
        const size_t keepFrames = std::max<size_t>(initialLowWater, 480);
        mPcmRingBuffer.trimOccupiedTo(keepFrames);
        {
            std::lock_guard<std::mutex> lock(mPacketMutex);
            float pktMs = std::clamp(mPacketDurationMs.load(std::memory_order_relaxed), 2.5f, 60.0f);
            const float initialSafetyMs =
                (static_cast<float>(initialLowWater) * 1000.0f) / static_cast<float>(initialSampleRate);
            const float resyncTargetMs = std::max(initialEffectiveTarget, initialSafetyMs);
            const size_t keepPkts = std::max<size_t>(
                2,
                static_cast<size_t>(std::ceil((resyncTargetMs + 20.0f) / pktMs))
            );
            while (mPacketMap.size() > keepPkts) {
                mPacketMap.erase(mPacketMap.begin());
                mIntentionalDriftDrops.fetch_add(1, std::memory_order_relaxed);
            }
            mQueuedPacketCount.store(mPacketMap.size(), std::memory_order_relaxed);
            if (!mPacketMap.empty()) {
                uint64_t nextSeq = mPacketMap.begin()->first;
                if (nextSeq > mExpectedSeq) {
                    mExpectedSeq = nextSeq;
                    mWorkerExpectedSeq.store(static_cast<uint32_t>(mExpectedSeq), std::memory_order_relaxed);
                }
            }
        }
        if (mPcmRingBuffer.getOccupiedFrames() > 0) {
            mIsPrebuffering = false;
            mHasPlayedAudio = true;
            mPlayingAudio.store(true, std::memory_order_release);
        }
    }

    bool resetReq = mStreamResetPending.exchange(false, std::memory_order_acq_rel);
    if (!mHasStarted || resetReq || sinceLastRxMs > 2500) {
        const bool wasStarted = mHasStarted;
        mHasStarted = false;
        mIsPrebuffering = true;
        mPlayingAudio.store(false, std::memory_order_release);
        mHasPlayedAudio = false;
        mCrossfadeNextFrame = false;
        mRecoveringFromUnderrun = false;
        mHasMissingSeqTracked = false;
        mMissingSeqTracked = 0;
        mMissingSeqStartMs = 0;
        mExcessBufferSinceMs = 0;
        mLastGentleTrimMs = 0;
        mLastRingUnderrunMs = 0;
        mRecentUnderrunCount = 0;
        mLowBufferSinceMs = 0;
        mLastConcealedL = 0;
        mLastConcealedR = 0;
        if (resetReq) {
            mPcmRingBuffer.flushFromProducer();
        }
        std::lock_guard<std::mutex> lock(mPacketMutex);
        if (mPacketMap.empty()) return false;

        if (resetReq && wasStarted && mPacketMap.size() > 6) {
            auto keepFrom = mPacketMap.end();
            std::advance(keepFrom, -4);
            mPacketMap.erase(mPacketMap.begin(), keepFrom);
            mQueuedPacketCount.store(mPacketMap.size(), std::memory_order_relaxed);
        }

        // Initialize from first available packet
        auto first = mPacketMap.begin();
        mExpectedSeq = first->first;
        mWorkerExpectedSeq.store(static_cast<uint32_t>(mExpectedSeq), std::memory_order_relaxed);
        mCurrentCodec = first->second.header.codec;
        mActiveCodec.store(mCurrentCodec, std::memory_order_relaxed);
        int sr = 48000;
        if (first->second.header.sample_rate_div100 > 0) {
            sr = first->second.header.sample_rate_div100 * 100;
            mSampleRate.store(sr, std::memory_order_relaxed);
        }
        // Inspect actual packet duration before prebuffering so 10ms/20ms streams don't over-buffer
        int detectedFrames = 0;
        if (first->second.header.codec == CODEC_PCM16) {
            int pktCh = (first->second.header.channels == 1) ? 1 : 2;
            detectedFrames = std::clamp(
                static_cast<int>(first->second.payload.size() / (pktCh * sizeof(int16_t))),
                0,
                960
            );
        } else if (!first->second.payload.empty()) {
#if defined(HAS_OPUS) || defined(__ANDROID__)
            int nb = opus_packet_get_nb_samples(
                first->second.payload.data(),
                static_cast<opus_int32>(first->second.payload.size()),
                sr
            );
            if (nb > 0 && nb <= 960) {
                detectedFrames = nb;
            }
#endif
        }
        if (detectedFrames > 0) {
            mLastFrameSamplesPerCh = detectedFrames;
            mPacketDurationMs.store(
                std::clamp((detectedFrames * 1000.0f) / static_cast<float>(sr), 2.5f, 60.0f),
                std::memory_order_relaxed
            );
        }
        mHasStarted = true;
    }

    const size_t sampleRate = (mSampleRate.load(std::memory_order_relaxed) > 0)
        ? static_cast<size_t>(mSampleRate.load(std::memory_order_relaxed))
        : 48000;
    auto [lowWaterFrames, effectiveTargetMs] = computeBufferingTargets(sampleRate);
    const size_t packetFramesForHw = std::clamp<size_t>(
        static_cast<size_t>(std::llround(
            (static_cast<double>(sampleRate) *
             std::clamp(mPacketDurationMs.load(std::memory_order_relaxed), 2.5f, 20.0f)) / 1000.0
        )),
        120,
        960
    );
    const size_t highWaterFrames = std::min<size_t>(
        PcmRingBuffer::CAPACITY_FRAMES - 960,
        lowWaterFrames + std::max(obsFrames, packetFramesForHw)
    );
    const size_t urgentDecodeFrames = std::min<size_t>(
        (lowWaterFrames > 240) ? (lowWaterFrames - 240) : lowWaterFrames,
        btMode ? std::max<size_t>(obsFrames + 480, 1440) : std::max<size_t>(obsFrames + 240, 480)
    );

    mEffectiveTargetBufferMs.store(effectiveTargetMs, std::memory_order_relaxed);
    mReportedTargetBufferMs.store(
        autoMode ? effectiveTargetMs : std::clamp(configured, 10.0f, 200.0f),
        std::memory_order_relaxed
    );

    float ringOccupiedMs = mPcmRingBuffer.getOccupiedMs(static_cast<int>(sampleRate));
    size_t packetQueueSize = mQueuedPacketCount.load(std::memory_order_relaxed);
    float pktDurMs = std::clamp(mPacketDurationMs.load(std::memory_order_relaxed), 2.5f, 60.0f);
    float totalQueuedMs = (packetQueueSize * pktDurMs) + ringOccupiedMs;
    const float safetyMs = (static_cast<float>(lowWaterFrames) * 1000.0f) / static_cast<float>(sampleRate);
    const float operationalTargetMs = std::max(effectiveTargetMs, safetyMs);
    const size_t minStartPackets = (operationalTargetMs <= pktDurMs) ? 1 : 2;

    const bool ultraLowManual = (!autoMode && !btMode && operationalTargetMs <= 20.0f);
    const float emergencyHeadroomMs = btMode
        ? 140.0f
        : (ultraLowManual ? 28.0f : std::clamp(operationalTargetMs * 0.75f, 35.0f, 60.0f));
    const float gentleHeadroomMs = btMode
        ? 60.0f
        : (ultraLowManual ? 10.0f : std::max(25.0f, operationalTargetMs * 0.35f));

    // Prebuffering: full target on startup, fast resume (<= 60ms) after mid-stream Wi-Fi stall
    if (mIsPrebuffering) {
        float requestedStart = mHasPlayedAudio ? std::min(effectiveTargetMs, 60.0f) : effectiveTargetMs;
        float startThreshold = std::max(requestedStart, safetyMs);
        if (totalQueuedMs < startThreshold || packetQueueSize < minStartPackets) {
            return false;
        }
        const bool wasMidStream = mHasPlayedAudio;
        mIsPrebuffering = false;
        mHasPlayedAudio = true;
        mConsecutiveLosses = 0;
        mLastObservedRingUnderrunFrames = mPcmRingBuffer.underrunFrames();
        mHasMissingSeqTracked = false;
        mMissingSeqTracked = 0;
        mMissingSeqStartMs = 0;
        mExcessBufferSinceMs = 0;
        std::lock_guard<std::mutex> lock(mPacketMutex);
        // Trim excess older packets before resuming playout so we always start live
        const size_t minKeepOnResume = std::max<size_t>(
            minStartPackets,
            static_cast<size_t>(std::ceil(operationalTargetMs / pktDurMs))
        );
        while (mPacketMap.size() > minKeepOnResume &&
               ((mPacketMap.size() * pktDurMs) + ringOccupiedMs) > (operationalTargetMs + gentleHeadroomMs)) {
            mPacketMap.erase(mPacketMap.begin());
            mIntentionalDriftDrops.fetch_add(1, std::memory_order_relaxed);
        }
        mQueuedPacketCount.store(mPacketMap.size(), std::memory_order_relaxed);
        if (!mPacketMap.empty()) {
            uint64_t nextAvailSeq = mPacketMap.begin()->first;
            if (wasMidStream && nextAvailSeq > mExpectedSeq) {
                uint64_t skipped = nextAvailSeq - mExpectedSeq;
                if (skipped < 2000) {
                    mLostCount.fetch_add(skipped, std::memory_order_relaxed);
                }
            }
            mExpectedSeq = nextAvailSeq;
            mWorkerExpectedSeq.store(static_cast<uint32_t>(mExpectedSeq), std::memory_order_relaxed);
        }
    }

    const size_t minMapKeep = ultraLowManual ? 1 : (btMode ? 4 : 2);
    const int64_t gentleSustainMs = ultraLowManual ? 350 : 800;
    bool gentleTimeCompress = false;
    // Two-tier drift control outside decode loop:
    // Tier 1 immediately caps true sink stalls; Tier 2 smoothly micro-resamples sustained drift without dropping packets.
    {
        std::lock_guard<std::mutex> lock(mPacketMutex);
        float currentQueuedMs = (mPacketMap.size() * pktDurMs)
            + mPcmRingBuffer.getOccupiedMs(static_cast<int>(sampleRate));

        if (currentQueuedMs > (operationalTargetMs + emergencyHeadroomMs)) {
            const size_t maxRingFrames = std::max<size_t>(
                240,
                static_cast<size_t>(std::llround(
                    (static_cast<double>(sampleRate) * static_cast<double>(operationalTargetMs + emergencyHeadroomMs)) / 1000.0
                ))
            );
            mPcmRingBuffer.trimOccupiedTo(maxRingFrames);
            while (currentQueuedMs > (operationalTargetMs + emergencyHeadroomMs) && mPacketMap.size() > minMapKeep) {
                auto oldest = mPacketMap.begin();
                mExpectedSeq = oldest->first + 1;
                mWorkerExpectedSeq.store(static_cast<uint32_t>(mExpectedSeq), std::memory_order_relaxed);
                mPacketMap.erase(oldest);
                mIntentionalDriftDrops.fetch_add(1, std::memory_order_relaxed);
                mCrossfadeNextFrame = true;
                mHasMissingSeqTracked = false;
                mMissingSeqTracked = 0;
                mMissingSeqStartMs = 0;
                currentQueuedMs = (mPacketMap.size() * pktDurMs)
                    + mPcmRingBuffer.getOccupiedMs(static_cast<int>(sampleRate));
            }
            mExcessBufferSinceMs = 0;
        } else if (currentQueuedMs > (operationalTargetMs + gentleHeadroomMs)) {
            if (mExcessBufferSinceMs == 0) {
                mExcessBufferSinceMs = nowMs;
            } else if ((nowMs - mExcessBufferSinceMs) >= gentleSustainMs) {
                gentleTimeCompress = true;
            }
        } else {
            mExcessBufferSinceMs = 0;
        }
        mQueuedPacketCount.store(mPacketMap.size(), std::memory_order_relaxed);
    }

    bool gentleTimeExpand = false;
    if (!btMode && !gentleTimeCompress && !mIsPrebuffering) {
        float liveQueuedMs = (mQueuedPacketCount.load(std::memory_order_relaxed) * pktDurMs)
            + mPcmRingBuffer.getOccupiedMs(static_cast<int>(sampleRate));
        if (liveQueuedMs < (operationalTargetMs * 0.72f) &&
            mPcmRingBuffer.getOccupiedFrames() < lowWaterFrames) {
            if (mLowBufferSinceMs == 0) {
                mLowBufferSinceMs = nowMs;
            } else if ((nowMs - mLowBufferSinceMs) >= 120) {
                gentleTimeExpand = true;
            }
        } else {
            mLowBufferSinceMs = 0;
        }
    }

    bool decodedAny = false;

    // Decode ahead of the callback by one burst (high-water) so 10ms targets cannot run the ring dry
    while (mPcmRingBuffer.getOccupiedFrames() < highWaterFrames &&
           mPcmRingBuffer.getOccupiedFrames() + 960 <= PcmRingBuffer::CAPACITY_FRAMES) {

        bool has_packet = false;
        AudioPacket pkt;
        bool has_next_fec_candidate = false;
        AudioPacket next_pkt;

        {
            std::lock_guard<std::mutex> lock(mPacketMutex);
            if (mPacketMap.empty()) {
                if (mPcmRingBuffer.getOccupiedFrames() == 0 &&
                    (sinceLastRxMs >= 250 || mConsecutiveLosses >= 16)) {
                    mIsPrebuffering = true;
                    mPlayingAudio.store(false, std::memory_order_release);
                }
                break;
            }

            // If sequence is far behind, catch up to prevent stale playout
            uint64_t earliestSeq = mPacketMap.begin()->first;
            int64_t gap = static_cast<int64_t>(earliestSeq) - static_cast<int64_t>(mExpectedSeq);
            if (gap > 20 || gap < -20) {
                if (gap > 0) {
                    mLostCount.fetch_add(static_cast<uint64_t>(gap), std::memory_order_relaxed);
                }
                mExpectedSeq = earliestSeq;
                mWorkerExpectedSeq.store(static_cast<uint32_t>(mExpectedSeq), std::memory_order_relaxed);
                mCrossfadeNextFrame = true;
            }

            auto it = mPacketMap.find(mExpectedSeq);
            if (it != mPacketMap.end()) {
                pkt = it->second;
                mPacketMap.erase(it);
                mQueuedPacketCount.store(mPacketMap.size(), std::memory_order_relaxed);
                has_packet = true;
            } else {
                // Gap detected: check if next packet N+1 is available for Opus in-band FEC
                if (mCurrentCodec != CODEC_PCM16) {
                    auto nextIt = mPacketMap.find(mExpectedSeq + 1);
                    if (nextIt != mPacketMap.end() && !nextIt->second.payload.empty()) {
                        next_pkt = nextIt->second;
                        has_next_fec_candidate = true;
                    }
                }
            }
        }

        if (has_packet) {
            mHasMissingSeqTracked = false;
            mMissingSeqTracked = 0;
            mMissingSeqStartMs = 0;
            mCurrentCodec = pkt.header.codec;
            mActiveCodec.store(mCurrentCodec, std::memory_order_relaxed);
            if (pkt.header.sample_rate_div100 > 0) {
                mSampleRate.store(pkt.header.sample_rate_div100 * 100, std::memory_order_relaxed);
            }

            // Normal decode
            int total_frames = 0;
            const int pktChannels = (pkt.header.channels == 1) ? 1 : 2;

            if (pkt.header.codec == CODEC_PCM16) {
                int frame_count = static_cast<int>(pkt.payload.size() / (pktChannels * sizeof(int16_t)));
                frame_count = std::clamp(frame_count, 0, 960);
                if (frame_count <= 0) {
                    total_frames = 0;
                } else {
                    mLastFrameSamplesPerCh = frame_count;
                    mPacketDurationMs.store(
                        std::clamp((frame_count * 1000.0f) / static_cast<float>(std::max<int>(8000, mSampleRate.load(std::memory_order_relaxed))), 2.5f, 60.0f),
                        std::memory_order_relaxed
                    );
                    total_frames = frame_count;

                    if (pktChannels == 2) {
                        int copyBytes = std::min(static_cast<size_t>(frame_count * 2 * sizeof(int16_t)), pkt.payload.size());
                        std::memcpy(decoded_buf, pkt.payload.data(), copyBytes);
                    } else {
                        const int16_t* monoPtr = reinterpret_cast<const int16_t*>(pkt.payload.data());
                        int availMono = std::min(frame_count, static_cast<int>(pkt.payload.size() / sizeof(int16_t)));
                        for (int i = 0; i < availMono; i++) {
                            decoded_buf[i * 2] = monoPtr[i];
                            decoded_buf[i * 2 + 1] = monoPtr[i];
                        }
                    }
                }
            } else {
                int max_frames = 960;
                int decoded = mOpusDecoder.decode(pkt.payload.data(), pkt.payload.size(), decoded_buf, max_frames, false);
                if (decoded > 0) {
                    mLastFrameSamplesPerCh = decoded;
                    mPacketDurationMs.store(
                        std::clamp((decoded * 1000.0f) / static_cast<float>(std::max<int>(8000, mSampleRate.load(std::memory_order_relaxed))), 2.5f, 60.0f),
                        std::memory_order_relaxed
                    );
                    total_frames = decoded;
                } else {
                    total_frames = mLastFrameSamplesPerCh;
                    std::memset(decoded_buf, 0, total_frames * 2 * sizeof(int16_t));
                }
            }

            // Fade smoothly from 0 after ring underrun (hardware output was zero-filled);
            // otherwise stereo-coherent crossfade from mLastValidFrame on packet loss/drift trim.
            if (mRecoveringFromUnderrun && total_frames > 0) {
                applyZeroFadeIn(decoded_buf, total_frames);
            } else if (mCurrentCodec == CODEC_PCM16 && mConsecutiveLosses > 0 && total_frames > 0) {
                const int fadeFrames = std::min(64, total_frames);
                const float startL = static_cast<float>(mLastConcealedL);
                const float startR = static_cast<float>(mLastConcealedR);
                for (int f = 0; f < fadeFrames; ++f) {
                    const float alpha = static_cast<float>(f + 1) / static_cast<float>(fadeFrames);
                    decoded_buf[f * 2] = static_cast<int16_t>(
                        std::lround(startL * (1.0f - alpha) + static_cast<float>(decoded_buf[f * 2]) * alpha)
                    );
                    decoded_buf[f * 2 + 1] = static_cast<int16_t>(
                        std::lround(startR * (1.0f - alpha) + static_cast<float>(decoded_buf[f * 2 + 1]) * alpha)
                    );
                }
            } else if ((mConsecutiveLosses > 0 || mCrossfadeNextFrame) && total_frames > 0 && !mLastValidFrame.empty()) {
                int fade_frames = std::min({128, total_frames, static_cast<int>(mLastValidFrame.size() / 2)});
                if (fade_frames > 0) {
                    size_t tailOffset = mLastValidFrame.size() - static_cast<size_t>(fade_frames * 2);
                    for (size_t f = 0; f < static_cast<size_t>(fade_frames); ++f) {
                        const float alpha = static_cast<float>(f + 1) / static_cast<float>(fade_frames);
                        for (int ch = 0; ch < 2; ++ch) {
                            size_t idx = f * 2 + ch;
                            decoded_buf[idx] = static_cast<int16_t>(
                                mLastValidFrame[tailOffset + idx] * (1.0f - alpha) + decoded_buf[idx] * alpha
                            );
                        }
                    }
                }
            }
            mRecoveringFromUnderrun = false;
            mCrossfadeNextFrame = false;

            if (gentleTimeCompress && total_frames >= 120) {
                const int dropSamples = 1;
                const int outFrames = total_frames - dropSamples;
                for (int f = 0; f < outFrames; ++f) {
                    const double srcPos = (static_cast<double>(f) * static_cast<double>(total_frames)) / static_cast<double>(outFrames);
                    const int idx0 = std::min(total_frames - 1, static_cast<int>(srcPos));
                    const int idx1 = std::min(total_frames - 1, idx0 + 1);
                    const float frac = static_cast<float>(srcPos - static_cast<double>(idx0));
                    for (int ch = 0; ch < 2; ++ch) {
                        const float s0 = static_cast<float>(decoded_buf[idx0 * 2 + ch]);
                        const float s1 = static_cast<float>(decoded_buf[idx1 * 2 + ch]);
                        decoded_buf[f * 2 + ch] = static_cast<int16_t>(std::lround(s0 + (s1 - s0) * frac));
                    }
                }
                total_frames = outFrames;
            } else if (gentleTimeExpand && total_frames >= 120 && total_frames < 960) {
                const int outFrames = total_frames + 1;
                for (int f = outFrames - 1; f >= 0; --f) {
                    const double srcPos = (static_cast<double>(f) * static_cast<double>(total_frames - 1)) / static_cast<double>(outFrames - 1);
                    const int idx0 = std::min(total_frames - 1, static_cast<int>(srcPos));
                    const int idx1 = std::min(total_frames - 1, idx0 + 1);
                    const float frac = static_cast<float>(srcPos - static_cast<double>(idx0));
                    for (int ch = 0; ch < 2; ++ch) {
                        const float s0 = static_cast<float>(decoded_buf[idx0 * 2 + ch]);
                        const float s1 = static_cast<float>(decoded_buf[idx1 * 2 + ch]);
                        decoded_buf[f * 2 + ch] = static_cast<int16_t>(std::lround(s0 + (s1 - s0) * frac));
                    }
                }
                total_frames = outFrames;
            }

            if (total_frames > 0) {
                if (!mPlayingAudio.load(std::memory_order_relaxed) && mPcmRingBuffer.getOccupiedFrames() == 0) {
                    applyStartupRamp(decoded_buf, total_frames);
                }
                mLastValidFrame.assign(decoded_buf, decoded_buf + total_frames * 2);
                mPcmRingBuffer.writeFrames(decoded_buf, total_frames);
                decodedAny = true;
            }

            mConsecutiveLosses = 0;
            mExpectedSeq++;
            mWorkerExpectedSeq.store(static_cast<uint32_t>(mExpectedSeq), std::memory_order_relaxed);
        } else {
            // Reorder hold: wait briefly for delayed packets only when ring buffer has safe cushion
            // and gap is tiny; otherwise repair immediately via Opus In-Band FEC / PLC.
            size_t ringNowFrames = mPcmRingBuffer.getOccupiedFrames();
            size_t mapCountNow = 0;
            uint64_t aheadSpan = 0;
            {
                std::lock_guard<std::mutex> lock(mPacketMutex);
                mapCountNow = mPacketMap.size();
                if (!mPacketMap.empty() && mPacketMap.rbegin()->first > mExpectedSeq) {
                    aheadSpan = mPacketMap.rbegin()->first - mExpectedSeq;
                }
            }
            int64_t waitNowMs = getNowMs();
            if (!mHasMissingSeqTracked) {
                mHasMissingSeqTracked = true;
                mMissingSeqTracked = mExpectedSeq;
                mMissingSeqStartMs = waitNowMs;
            }
            const int64_t waitMs = waitNowMs - mMissingSeqStartMs;
            const int64_t baseReorderWaitMs = (!autoMode && operationalTargetMs <= 15.0f)
                ? 0
                : (btMode
                      ? 30
                      : std::clamp<int64_t>(static_cast<int64_t>(std::llround(operationalTargetMs * 0.35f)), 4, 12));
            const float ringHeadroomMs = (ringNowFrames > urgentDecodeFrames)
                ? (static_cast<float>(ringNowFrames - urgentDecodeFrames) * 1000.0f / static_cast<float>(sampleRate))
                : 0.0f;
            const int64_t safeWaitMs = btMode
                ? baseReorderWaitMs
                : std::min<int64_t>(baseReorderWaitMs, static_cast<int64_t>(std::floor(std::max(0.0f, ringHeadroomMs - 2.0f))));
            const uint64_t maxAheadSpan = std::clamp<uint64_t>(
                static_cast<uint64_t>(std::llround((operationalTargetMs * 0.35f) / pktDurMs)),
                2,
                8
            );
            if (safeWaitMs > 0 &&
                ringNowFrames > urgentDecodeFrames &&
                aheadSpan <= maxAheadSpan &&
                mapCountNow < 24 &&
                waitMs < safeWaitMs) {
                break;
            }

            // Gap detected: frame mExpectedSeq is missing (keep missing timer active until real packet arrives)
            mLostCount.fetch_add(1, std::memory_order_relaxed);

            int total_frames = 0;

            // Opus In-Band FEC Sequencing:
            // When packet N is missing and N+1 is present, decode N+1 with decode_fec=true for frame N.
            // Packet N+1 remains in mPacketMap to be decoded normally with decode_fec=false on the next iteration!
            if (has_next_fec_candidate) {
                int fec_decoded = mOpusDecoder.decode(next_pkt.payload.data(), next_pkt.payload.size(),
                                                      decoded_buf, mLastFrameSamplesPerCh, /*decode_fec=*/true);
                if (fec_decoded > 0) {
                    total_frames = fec_decoded;
                    mConcealedPackets.fetch_add(1, std::memory_order_relaxed);
                }
            }

            if (total_frames <= 0) {
                // Fallback PLC concealment (no N+1 available or PCM mode)
                if (mCurrentCodec != CODEC_PCM16) {
                    int plc_decoded = mOpusDecoder.decode(nullptr, 0, decoded_buf, mLastFrameSamplesPerCh, false);
                    if (plc_decoded > 0) {
                        total_frames = plc_decoded;
                    } else {
                        total_frames = mLastFrameSamplesPerCh;
                        std::memset(decoded_buf, 0, total_frames * 2 * sizeof(int16_t));
                    }
                } else {
                    total_frames = mLastFrameSamplesPerCh;
                    concealPcmGap(total_frames, decoded_buf);
                }
                mConcealedPackets.fetch_add(1, std::memory_order_relaxed);
            }

            if (total_frames > 0) {
                if (mRecoveringFromUnderrun) {
                    applyZeroFadeIn(decoded_buf, total_frames);
                    mRecoveringFromUnderrun = false;
                    mCrossfadeNextFrame = false;
                } else if (!mPlayingAudio.load(std::memory_order_relaxed) && mPcmRingBuffer.getOccupiedFrames() == 0) {
                    applyStartupRamp(decoded_buf, total_frames);
                }
                if (mCurrentCodec != CODEC_PCM16) {
                    mLastValidFrame.assign(decoded_buf, decoded_buf + total_frames * 2);
                } else {
                    mLastConcealedL = decoded_buf[(total_frames - 1) * 2];
                    mLastConcealedR = decoded_buf[(total_frames - 1) * 2 + 1];
                }
                mPcmRingBuffer.writeFrames(decoded_buf, total_frames);
                decodedAny = true;
            }

            mConsecutiveLosses++;
            mExpectedSeq++;
            mWorkerExpectedSeq.store(static_cast<uint32_t>(mExpectedSeq), std::memory_order_relaxed);

            if (mPcmRingBuffer.getOccupiedFrames() == 0 &&
                mQueuedPacketCount.load(std::memory_order_relaxed) == 0 &&
                (sinceLastRxMs >= 400 || mConsecutiveLosses >= 24)) {
                mIsPrebuffering = true;
                mPlayingAudio.store(false, std::memory_order_release);
                break;
            }
        }
    }
    if (!mIsPrebuffering && !mPlayingAudio.load(std::memory_order_relaxed) &&
        mPcmRingBuffer.getOccupiedFrames() >= lowWaterFrames) {
        mPlayingAudio.store(true, std::memory_order_release);
    }
    return decodedAny;
}

void JitterBuffer::concealPcmGap(int frames, int16_t* out_buf) {
    int total_samples = frames * mChannels;
    if (mConsecutiveLosses >= 4 || mLastValidFrame.size() < static_cast<size_t>(mChannels)) {
        std::memset(out_buf, 0, total_samples * sizeof(int16_t));
        return;
    }

    const int srcFrames = static_cast<int>(mLastValidFrame.size()) / mChannels;
    const float startGain = std::pow(0.65f, static_cast<float>(mConsecutiveLosses));
    const float endGain = (mConsecutiveLosses >= 3)
        ? 0.0f
        : std::pow(0.65f, static_cast<float>(mConsecutiveLosses + 1));

    const bool reversePass = (mConsecutiveLosses % 2) == 0;
    for (int f = 0; f < frames; ++f) {
        const float t = (frames > 1) ? (static_cast<float>(f) / static_cast<float>(frames - 1)) : 1.0f;
        const float g = startGain + (endGain - startGain) * t;
        const int offset = f % srcFrames;
        const int srcIdx = reversePass ? ((srcFrames - 1) - offset) : offset;
        for (int ch = 0; ch < mChannels; ++ch) {
            out_buf[f * mChannels + ch] = static_cast<int16_t>(
                std::lround(static_cast<float>(mLastValidFrame[srcIdx * mChannels + ch]) * g)
            );
        }
    }
}

void JitterBuffer::adaptTargetBuffer() {
    if (!mAutoMode.load(std::memory_order_relaxed)) return;
    auto now = std::chrono::steady_clock::now();
    auto noUnderrunSec = std::chrono::duration_cast<std::chrono::seconds>(now - mLastUnderrunAdaptTime).count();
    auto decayIntervalSec = std::chrono::duration_cast<std::chrono::seconds>(now - mLastDecayAdaptTime).count();

    if (noUnderrunSec >= 10 && decayIntervalSec >= 10) {
        float cfgFloor = mConfiguredTargetBufferMs.load(std::memory_order_relaxed);
        float floorTarget = mBluetoothMode.load(std::memory_order_acquire)
            ? std::max(140.0f, cfgFloor)
            : std::max(40.0f, cfgFloor);
        mLocalTargetBufferMs = std::max(floorTarget, mLocalTargetBufferMs - 2.5f);
        mLastDecayAdaptTime = now;
    }
}

void JitterBuffer::setTargetBufferMs(float target_ms) {
    float safe = std::isfinite(target_ms) ? std::clamp(target_ms, 10.0f, 200.0f) : 30.0f;
    mConfiguredTargetBufferMs.store(safe, std::memory_order_relaxed);
    if (!mAutoMode.load(std::memory_order_relaxed)) {
        mEffectiveTargetBufferMs.store(safe, std::memory_order_relaxed);
        mReportedTargetBufferMs.store(safe, std::memory_order_relaxed);
    } else {
        float preview = mBluetoothMode.load(std::memory_order_acquire) ? std::max(140.0f, safe) : std::max(40.0f, safe);
        mEffectiveTargetBufferMs.store(preview, std::memory_order_relaxed);
        mReportedTargetBufferMs.store(preview, std::memory_order_relaxed);
    }
}

float JitterBuffer::getTargetBufferMs() const {
    return mEffectiveTargetBufferMs.load(std::memory_order_relaxed);
}

void JitterBuffer::setAutoMode(bool enabled) {
    mAutoMode.store(enabled, std::memory_order_relaxed);
    float safe = std::clamp(mConfiguredTargetBufferMs.load(std::memory_order_relaxed), 10.0f, 200.0f);
    if (!enabled) {
        mEffectiveTargetBufferMs.store(safe, std::memory_order_relaxed);
        mReportedTargetBufferMs.store(safe, std::memory_order_relaxed);
    } else {
        float preview = mBluetoothMode.load(std::memory_order_acquire) ? std::max(140.0f, safe) : std::max(40.0f, safe);
        mEffectiveTargetBufferMs.store(preview, std::memory_order_relaxed);
        mReportedTargetBufferMs.store(preview, std::memory_order_relaxed);
    }
}

bool JitterBuffer::isAutoMode() const {
    return mAutoMode.load(std::memory_order_relaxed);
}

void JitterBuffer::setBluetoothMode(bool enabled) {
    const bool old = mBluetoothMode.exchange(enabled, std::memory_order_acq_rel);
    if (old != enabled) {
        mRouteResyncPending.store(true, std::memory_order_release);
        mCondition.notify_one();
    }
}

bool JitterBuffer::isBluetoothMode() const {
    return mBluetoothMode.load(std::memory_order_acquire);
}

void JitterBuffer::onRouteChanged(bool isBluetooth, int32_t burstFrames) {
    const bool prev = mBluetoothMode.exchange(isBluetooth, std::memory_order_acq_rel);
    size_t initBurst = (burstFrames > 0) ? static_cast<size_t>(burstFrames) : 240;
    const size_t maxBurst = isBluetooth ? 8192 : 960;
    mObservedCallbackFrames.store(std::clamp<size_t>(initBurst, 192, maxBurst), std::memory_order_relaxed);
    if (prev != isBluetooth || burstFrames > 0) {
        mRouteResyncPending.store(true, std::memory_order_release);
        mCondition.notify_one();
    }
}

void JitterBuffer::observeCallbackFrames(int32_t numFrames) {
    if (numFrames <= 0) return;
    const bool bt = mBluetoothMode.load(std::memory_order_acquire);
    const size_t maxBurst = bt ? 8192 : 960;
    size_t clamped = std::clamp<size_t>(static_cast<size_t>(numFrames), 96, maxBurst);
    size_t cur = mObservedCallbackFrames.load(std::memory_order_relaxed);
    while (true) {
        size_t next;
        if (clamped > cur) {
            next = clamped;
        } else {
            next = (cur * 3 + clamped) / 4;
            if (next < clamped) next = clamped;
        }
        if (next == cur) break;
        if (mObservedCallbackFrames.compare_exchange_weak(cur, next, std::memory_order_relaxed)) break;
    }
}

JitterStatsSnapshot JitterBuffer::getStatsSnapshot() const {
    JitterStatsSnapshot stats;
    size_t packetCount = mQueuedPacketCount.load(std::memory_order_relaxed);
    float ringMs = mPcmRingBuffer.getOccupiedMs(mSampleRate.load(std::memory_order_relaxed));

    stats.bufferMs = (packetCount * mPacketDurationMs.load(std::memory_order_relaxed)) + ringMs;
    stats.targetMs = mReportedTargetBufferMs.load(std::memory_order_relaxed);
    stats.underruns = mUnderrunCount.load(std::memory_order_relaxed) + (mPcmRingBuffer.underrunFrames() / 240);
    stats.lostPackets = mLostCount.load(std::memory_order_relaxed);
    stats.latePackets = mLateCount.load(std::memory_order_relaxed);
    stats.duplicatePackets = mDuplicatePackets.load(std::memory_order_relaxed);
    stats.concealedPackets = mConcealedPackets.load(std::memory_order_relaxed);
    stats.intentionalDriftDrops = mIntentionalDriftDrops.load(std::memory_order_relaxed);
    stats.packetQueueOverflowDrops = mPacketQueueOverflowDrops.load(std::memory_order_relaxed);
    stats.pcmRingOverflowDrops = mPcmRingBuffer.overflowDroppedFrames();
    stats.pcmRingUnderrunFrames = mPcmRingBuffer.underrunFrames();
    stats.pcmRingAvailableFrames = mPcmRingBuffer.availableFrames();
    stats.rxPacketsPerSecond = mCurrentRxPps.load(std::memory_order_relaxed);
    stats.activeCodec = mActiveCodec.load(std::memory_order_relaxed);
    stats.autoMode = mAutoMode.load(std::memory_order_relaxed);
    stats.rxPackets = mTotalRxPackets.load(std::memory_order_relaxed);

    return stats;
}
