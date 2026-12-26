import Foundation

/// Pluggable pronunciation & dialogue backend protocol so the iPad client can switch
/// seamlessly between the FastAPI AI gateway and an offline local preview assessor.
public protocol PronunciationAssessing: Sendable {
    func assessPronunciation(
        word: WordItem,
        audioWavData: Data?,
        recognizedTextHint: String?,
        mouthSample: MouthBlendShapeSample?
    ) async throws -> PronunciationAssessmentResponse

    func submitDialogueTurn(
        unit: LessonUnit,
        turnIndex: Int,
        childUtterance: String
    ) async throws -> DialogueTurnResponse
}

// MARK: - HTTP Client for Sprout FastAPI Relay Gateway (oci-main-sg)

/// HTTP client targeting the mandatory `oci-main-sg` HTTPS FastAPI relay gateway.
/// Because the iPad operates without VPN/proxy access to Google/GCP, all cloud requests
/// flow `iPad -> HTTPS (oci-main-sg FastAPI gateway) -> GCP Vertex AI / Gemini`,
/// and NO GCP credentials are ever shipped to or stored on the iPad.
public struct BackendPronunciationClient: PronunciationAssessing {
    /// Default SG relay gateway placeholder URL (override in Parental Gate settings).
    public static let defaultGatewayBaseURL = URL(string: "https://sprout.oci-main-sg.example.com")!

    /// Returns true if `url` is still pointing at an RFC 2606 `.example.com` placeholder domain.
    public static func isPlaceholderGatewayURL(_ url: URL) -> Bool {
        guard let host = url.host?.lowercased(), !host.isEmpty else { return true }
        return host == "example.com" || host.hasSuffix(".example.com")
    }

    public let baseURL: URL
    /// Optional relay gateway Bearer token (`SPROUT_GATEWAY_TOKEN` on `oci-main-sg`).
    public let gatewayToken: String?
    private let session: URLSession

    public init(
        baseURL: URL = BackendPronunciationClient.defaultGatewayBaseURL,
        gatewayToken: String? = nil,
        session: URLSession = .shared
    ) {
        self.baseURL = baseURL
        let trimmedToken = gatewayToken?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.gatewayToken = (trimmedToken?.isEmpty == false) ? trimmedToken : nil
        self.session = session
    }

    private func applyGatewayHeaders(to request: inout URLRequest) {
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let token = gatewayToken {
            request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
    }

    public func assessPronunciation(
        word: WordItem,
        audioWavData: Data?,
        recognizedTextHint: String?,
        mouthSample: MouthBlendShapeSample?
    ) async throws -> PronunciationAssessmentResponse {
        let endpoint = baseURL.appendingPathComponent("api/v1/assess-pronunciation")
        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        applyGatewayHeaders(to: &request)
        request.timeoutInterval = 12

        let payload = AssessRequestPayload(
            targetWord: word.word,
            unitId: nil,
            primaryVisemeId: word.primaryVisemeId,
            recognizedText: recognizedTextHint,
            audioBase64: audioWavData.flatMap { $0.isEmpty ? nil : $0.base64EncodedString() },
            mouthMetrics: mouthSample.map { MouthMetricsPayload(sample: $0) }
        )

        request.httpBody = try JSONEncoder().encode(payload)
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(PronunciationAssessmentResponse.self, from: data)
    }

    public func submitDialogueTurn(
        unit: LessonUnit,
        turnIndex: Int,
        childUtterance: String
    ) async throws -> DialogueTurnResponse {
        let endpoint = baseURL.appendingPathComponent("api/v1/dialogue/turn")
        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        applyGatewayHeaders(to: &request)
        request.timeoutInterval = 12

        let payload = DialogueRequestPayload(
            unitId: unit.unitId,
            turnIndex: turnIndex,
            childUtterance: childUtterance
        )

        request.httpBody = try JSONEncoder().encode(payload)
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        return try JSONDecoder().decode(DialogueTurnResponse.self, from: data)
    }

    private struct MouthMetricsPayload: Encodable {
        let jawOpen: Double
        let tongueOut: Double
        let mouthPucker: Double
        let mouthFunnel: Double
        let mouthSmile: Double
        let mouthClose: Double
        let mouthRollLower: Double
        let trackingMode: String

        enum CodingKeys: String, CodingKey {
            case jawOpen
            case tongueOut
            case mouthPucker
            case mouthFunnel
            case mouthSmile
            case mouthClose
            case mouthRollLower
            case trackingMode = "tracking_mode"
        }

        init(sample: MouthBlendShapeSample) {
            self.jawOpen = sample.jawOpen
            self.tongueOut = sample.tongueOut
            self.mouthPucker = sample.mouthPucker
            self.mouthFunnel = sample.mouthFunnel
            self.mouthSmile = sample.mouthSmile
            self.mouthClose = sample.mouthClose
            self.mouthRollLower = sample.mouthRollLower
            self.trackingMode = sample.trackingMode.rawValue
        }
    }

    private struct AssessRequestPayload: Encodable {
        let targetWord: String
        let unitId: String?
        let primaryVisemeId: VisemeID
        let recognizedText: String?
        let audioBase64: String?
        let mouthMetrics: MouthMetricsPayload?

        enum CodingKeys: String, CodingKey {
            case targetWord = "target_word"
            case unitId = "unit_id"
            case primaryVisemeId = "primary_viseme_id"
            case recognizedText = "recognized_text"
            case audioBase64 = "audio_base64"
            case mouthMetrics = "mouth_metrics"
        }
    }

    private struct DialogueRequestPayload: Encodable {
        let unitId: String
        let turnIndex: Int
        let childUtterance: String

        enum CodingKeys: String, CodingKey {
            case unitId = "unit_id"
            case turnIndex = "turn_index"
            case childUtterance = "child_utterance"
        }
    }
}

// MARK: - Offline Deterministic Local Preview Assessor

/// Zero-network local assessor used when offline, in Xcode Previews, or if the backend is unreachable.
public struct LocalPreviewAssessor: PronunciationAssessing {
    private let visemeCatalog: PhonemeVisemeCatalog
    private let evaluator: MouthRuleEvaluator

    public init(
        visemeCatalog: PhonemeVisemeCatalog = CurriculumLoader.loadVisemes(),
        evaluator: MouthRuleEvaluator = MouthRuleEvaluator()
    ) {
        self.visemeCatalog = visemeCatalog
        self.evaluator = evaluator
    }

    internal struct WavSpeechAnalysis: Sendable {
        let hasAudibleSpeech: Bool
        let activeSpeechSeconds: Double
        let activeRMS: Double
        let peakRMS: Double
    }

    /// Inspects 16-bit PCM WAV data to verify real voiced energy and reject 0-byte or silent recordings.
    internal static func analyzeWavSpeech(_ wavData: Data?) -> WavSpeechAnalysis {
        guard let rawWavData = wavData, rawWavData.count >= 46 else {
            return WavSpeechAnalysis(hasAudibleSpeech: false, activeSpeechSeconds: 0, activeRMS: 0, peakRMS: 0)
        }
        let data = Data(rawWavData)

        func readUInt16LE(_ offset: Int) -> UInt16? {
            guard offset >= 0, offset + 2 <= data.count else { return nil }
            return UInt16(data[offset]) | (UInt16(data[offset + 1]) << 8)
        }

        func readUInt32LE(_ offset: Int) -> UInt32? {
            guard offset >= 0, offset + 4 <= data.count else { return nil }
            return UInt32(data[offset])
                | (UInt32(data[offset + 1]) << 8)
                | (UInt32(data[offset + 2]) << 16)
                | (UInt32(data[offset + 3]) << 24)
        }

        var sampleRate = 16_000
        var channels = 1
        var bitsPerSample = 16
        var pcmOffset = 44
        var pcmLength = data.count - 44

        let isRiffWave = String(decoding: data[0..<4], as: UTF8.self) == "RIFF"
            && String(decoding: data[8..<12], as: UTF8.self) == "WAVE"
        if isRiffWave {
            var cursor = 12
            var foundDataChunk = false
            while cursor + 8 <= data.count {
                let chunkId = String(decoding: data[cursor..<(cursor + 4)], as: UTF8.self)
                let chunkSize = Int(readUInt32LE(cursor + 4) ?? 0)
                let bodyStart = cursor + 8
                guard chunkSize >= 0 else { break }

                if chunkId == "fmt ", bodyStart + 16 <= data.count {
                    if let ch = readUInt16LE(bodyStart + 2), ch > 0 {
                        channels = Int(ch)
                    }
                    if let sr = readUInt32LE(bodyStart + 4), sr >= 8_000, sr <= 96_000 {
                        sampleRate = Int(sr)
                    }
                    if let bps = readUInt16LE(bodyStart + 14), bps > 0 {
                        bitsPerSample = Int(bps)
                    }
                } else if chunkId == "data" {
                    pcmOffset = bodyStart
                    pcmLength = min(max(0, chunkSize), max(0, data.count - bodyStart))
                    foundDataChunk = true
                    break
                }

                let paddedSize = chunkSize + (chunkSize % 2)
                if bodyStart > data.count - paddedSize { break }
                cursor = bodyStart + paddedSize
            }
            if !foundDataChunk {
                return WavSpeechAnalysis(hasAudibleSpeech: false, activeSpeechSeconds: 0, activeRMS: 0, peakRMS: 0)
            }
        }

        guard bitsPerSample == 16, pcmLength >= 2, pcmOffset + pcmLength <= data.count else {
            return WavSpeechAnalysis(hasAudibleSpeech: false, activeSpeechSeconds: 0, activeRMS: 0, peakRMS: 0)
        }

        let totalSamples = pcmLength / 2
        let samplesPer20MsFrame = max(1, (sampleRate / 50) * max(1, channels))
        guard totalSamples >= samplesPer20MsFrame else {
            return WavSpeechAnalysis(hasAudibleSpeech: false, activeSpeechSeconds: 0, activeRMS: 0, peakRMS: 0)
        }

        let vadThreshold = 0.018
        var voicedFrameCount = 0
        var voicedRMSSum = 0.0
        var peakFrameRMS = 0.0

        var sampleIdx = 0
        while sampleIdx + samplesPer20MsFrame <= totalSamples {
            var sumSquares = 0.0
            for j in 0..<samplesPer20MsFrame {
                let bytePos = pcmOffset + (sampleIdx + j) * 2
                let rawU16 = UInt16(data[bytePos]) | (UInt16(data[bytePos + 1]) << 8)
                let pcmSample = Int16(bitPattern: rawU16)
                let normalized = Double(pcmSample) / 32768.0
                sumSquares += normalized * normalized
            }
            let frameRMS = (sumSquares / Double(samplesPer20MsFrame)).squareRoot()
            if frameRMS > peakFrameRMS {
                peakFrameRMS = frameRMS
            }
            if frameRMS >= vadThreshold {
                voicedFrameCount += 1
                voicedRMSSum += frameRMS
            }
            sampleIdx += samplesPer20MsFrame
        }

        let frameDurationSec = Double(samplesPer20MsFrame) / Double(max(1, sampleRate * max(1, channels)))
        let activeSpeechSeconds = Double(voicedFrameCount) * frameDurationSec
        let activeRMS = voicedFrameCount > 0 ? (voicedRMSSum / Double(voicedFrameCount)) : 0.0
        let hasAudibleSpeech = voicedFrameCount >= 4 && activeSpeechSeconds >= 0.08 && peakFrameRMS >= 0.020

        return WavSpeechAnalysis(
            hasAudibleSpeech: hasAudibleSpeech,
            activeSpeechSeconds: activeSpeechSeconds,
            activeRMS: activeRMS,
            peakRMS: peakFrameRMS
        )
    }

    public func assessPronunciation(
        word: WordItem,
        audioWavData: Data?,
        recognizedTextHint: String?,
        mouthSample: MouthBlendShapeSample?
    ) async throws -> PronunciationAssessmentResponse {
        let spec = visemeCatalog.spec(for: word.primaryVisemeId)
        let mouthFeedback: MouthCoachingFeedback? = {
            guard let sample = mouthSample, sample.trackingMode != .simulated, let spec else { return nil }
            return evaluator.evaluate(sample: sample, target: spec)
        }()

        let normalizedTarget = word.word.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmedHint = (recognizedTextHint ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedHint = trimmedHint.lowercased()

        // When no explicit simulator text hint is supplied (or real WAV audio is provided),
        // verify actual recorded speech energy so 0-byte or silent audio never receives 3 stars.
        if normalizedHint.isEmpty || audioWavData != nil {
            let speech = Self.analyzeWavSpeech(audioWavData)
            if !speech.hasAudibleSpeech {
                let quietOverall = 42.0
                let primaryScore = PhonemeScoreResult(
                    phoneme: spec?.ipa ?? word.ipa,
                    visemeId: word.primaryVisemeId,
                    accuracyScore: quietOverall,
                    needsMouthFocus: true
                )
                return PronunciationAssessmentResponse(
                    provider: "local_preview_offline",
                    targetWord: word.word,
                    recognizedText: "",
                    overallScore: quietOverall,
                    stars: 1,
                    praiseZh: "小芽老师没太听清哦～靠近麦克风，勇敢大声读出这个词吧！",
                    praiseEn: "I couldn't hear clearly—let's try again with a big brave voice!",
                    focusVisemeId: word.primaryVisemeId,
                    mouthTipZh: spec?.kidCueZh ?? "跟着放大镜慢慢做口型吧！",
                    mouthTipEn: spec?.kidCueEn ?? "Follow the mouth magnifier slowly!",
                    phonemeScores: [primaryScore]
                )
            }

            if normalizedHint.isEmpty {
                let acousticScore: Double
                if speech.activeSpeechSeconds < 0.20 || speech.activeRMS < 0.032 {
                    acousticScore = 68.0
                } else {
                    acousticScore = min(88.0, 74.0 + min(14.0, speech.activeRMS * 120.0))
                }

                let overall: Double
                if let mouthScore = mouthFeedback.map({ $0.matchScore * 100.0 }) {
                    overall = min(100.0, max(35.0, acousticScore * 0.55 + mouthScore * 0.45))
                } else {
                    overall = min(100.0, max(35.0, acousticScore))
                }

                return buildPositiveResponse(
                    word: word,
                    spec: spec,
                    recognizedText: word.word,
                    overall: overall
                )
            }
        }

        let textScore: Double
        if normalizedHint == normalizedTarget {
            textScore = 92.0
        } else if normalizedHint.contains(normalizedTarget) || normalizedTarget.contains(normalizedHint) {
            textScore = 78.0
        } else {
            textScore = 58.0
        }

        let overall: Double
        if let mouthScore = mouthFeedback.map({ $0.matchScore * 100.0 }) {
            overall = min(100.0, max(35.0, textScore * 0.55 + mouthScore * 0.45))
        } else {
            overall = min(100.0, max(35.0, textScore))
        }

        return buildPositiveResponse(
            word: word,
            spec: spec,
            recognizedText: trimmedHint,
            overall: overall
        )
    }

    private func buildPositiveResponse(
        word: WordItem,
        spec: PhonemeVisemeSpec?,
        recognizedText: String,
        overall: Double
    ) -> PronunciationAssessmentResponse {
        let stars: Int
        let praiseZh: String
        let praiseEn: String
        if overall >= 82 {
            stars = 3
            praiseZh = "哇塞！读得超级清晰，小嘴巴动作也很标准！"
            praiseEn = "Super clear! Your mouth shape is awesome!"
        } else if overall >= 60 {
            stars = 2
            praiseZh = "很棒的尝试！已经非常接近啦，看看放大镜再试一次吧！"
            praiseEn = "Great try! You are so close—check the mouth magnifier!"
        } else {
            stars = 1
            praiseZh = "勇敢大声读出来最棒了！跟着小芽老师慢动作一起做口型吧！"
            praiseEn = "Brave voice! Let's copy the slow-motion mouth together!"
        }

        let primaryScore = PhonemeScoreResult(
            phoneme: spec?.ipa ?? word.ipa,
            visemeId: word.primaryVisemeId,
            accuracyScore: round(overall * 10) / 10,
            needsMouthFocus: overall < 82
        )

        return PronunciationAssessmentResponse(
            provider: "local_preview_offline",
            targetWord: word.word,
            recognizedText: recognizedText,
            overallScore: round(overall * 10) / 10,
            stars: stars,
            praiseZh: praiseZh,
            praiseEn: praiseEn,
            focusVisemeId: word.primaryVisemeId,
            mouthTipZh: spec?.kidCueZh ?? "跟着放大镜慢慢做口型吧！",
            mouthTipEn: spec?.kidCueEn ?? "Follow the mouth magnifier slowly!",
            phonemeScores: [primaryScore]
        )
    }

    public func submitDialogueTurn(
        unit: LessonUnit,
        turnIndex: Int,
        childUtterance: String
    ) async throws -> DialogueTurnResponse {
        let clampedIdx = max(0, min(turnIndex - 1, max(0, unit.dialogueTurns.count - 1)))
        let script = unit.dialogueTurns[clampedIdx]
        let lower = childUtterance.lowercased()
        let matched = script.expectedKeywords.contains { lower.contains($0.lowercased()) }

        let nextTurn = turnIndex < unit.dialogueTurns.count ? (turnIndex + 1) : nil
        let isComplete = (nextTurn == nil)
        let replyEn = matched ? script.praiseEn : script.gentleRecastEn
        let replyZh = matched ? script.praiseZh : script.gentleRecastZh

        let timeline: [VisemeTimelineCue] = [
            VisemeTimelineCue(startMs: 0, durationMs: 280, visemeId: script.targetVisemeId, intensity: 1.0),
            VisemeTimelineCue(startMs: 280, durationMs: 240, visemeId: .eeWideSmile, intensity: 0.8),
            VisemeTimelineCue(startMs: 520, durationMs: 260, visemeId: script.targetVisemeId, intensity: 0.95),
        ]

        return DialogueTurnResponse(
            unitId: unit.unitId,
            turnIndex: turnIndex,
            nextTurnIndex: nextTurn,
            isUnitComplete: isComplete,
            teacherReplyEn: replyEn,
            teacherReplyZh: replyZh,
            praiseEn: script.praiseEn,
            praiseZh: script.praiseZh,
            stars: matched ? 3 : 2,
            focusVisemeId: script.targetVisemeId,
            visemeTimeline: timeline,
            provider: "local_preview_offline"
        )
    }
}
