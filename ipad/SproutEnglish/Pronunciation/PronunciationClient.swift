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

    public func assessPronunciation(
        word: WordItem,
        audioWavData: Data?,
        recognizedTextHint: String?,
        mouthSample: MouthBlendShapeSample?
    ) async throws -> PronunciationAssessmentResponse {
        let spec = visemeCatalog.spec(for: word.primaryVisemeId)
        let mouthFeedback: MouthCoachingFeedback? = {
            guard let sample = mouthSample, let spec else { return nil }
            return evaluator.evaluate(sample: sample, target: spec)
        }()

        let normalizedTarget = word.word.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        let normalizedSpoken = (recognizedTextHint ?? word.word)
            .lowercased()
            .trimmingCharacters(in: .whitespacesAndNewlines)

        let textScore: Double
        if normalizedSpoken == normalizedTarget {
            textScore = 92.0
        } else if normalizedSpoken.contains(normalizedTarget) || normalizedTarget.contains(normalizedSpoken) {
            textScore = 78.0
        } else {
            textScore = 58.0
        }

        let mouthScore = (mouthFeedback?.matchScore ?? 0.80) * 100.0
        let overall = min(100.0, max(35.0, textScore * 0.55 + mouthScore * 0.45))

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
            recognizedText: recognizedTextHint ?? word.word,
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
