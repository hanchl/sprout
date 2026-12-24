import Foundation

/// Visual emotion state of the virtual English teacher avatar.
public enum TeacherMood: String, Codable, Sendable {
    case welcoming
    case demonstrating
    case listening
    case encouraging
    case celebrating
    case resting
}

/// Active on-device mouth tracking capability.
public enum MouthTrackingMode: String, Codable, Sendable {
    case arkitTrueDepth = "arkit_truedepth"
    case vision2DFallback = "vision_2d_fallback"
    case simulated = "simulated"

    public var displayNameZh: String {
        switch self {
        case .arkitTrueDepth: return "ARKit TrueDepth 3D 精准模式"
        case .vision2DFallback: return "Vision 2D 通用兼容模式"
        case .simulated: return "无摄像头演练模式"
        }
    }
}

/// Anonymized numeric-only mouth feature snapshot (all coefficients normalized 0...1).
/// Never contains images, depth maps, or identifiable face geometry.
public struct MouthBlendShapeSample: Codable, Equatable, Sendable {
    public let jawOpen: Double
    public let tongueOut: Double
    public let mouthPucker: Double
    public let mouthFunnel: Double
    public let mouthSmile: Double
    public let mouthClose: Double
    public let mouthRollLower: Double
    public let trackingMode: MouthTrackingMode
    public let timestamp: TimeInterval

    public init(
        jawOpen: Double = 0,
        tongueOut: Double = 0,
        mouthPucker: Double = 0,
        mouthFunnel: Double = 0,
        mouthSmile: Double = 0,
        mouthClose: Double = 0,
        mouthRollLower: Double = 0,
        trackingMode: MouthTrackingMode = .arkitTrueDepth,
        timestamp: TimeInterval = 0
    ) {
        self.jawOpen = Self.clamp(jawOpen)
        self.tongueOut = Self.clamp(tongueOut)
        self.mouthPucker = Self.clamp(mouthPucker)
        self.mouthFunnel = Self.clamp(mouthFunnel)
        self.mouthSmile = Self.clamp(mouthSmile)
        self.mouthClose = Self.clamp(mouthClose)
        self.mouthRollLower = Self.clamp(mouthRollLower)
        self.trackingMode = trackingMode
        self.timestamp = timestamp
    }

    enum CodingKeys: String, CodingKey {
        case jawOpen
        case tongueOut
        case mouthPucker
        case mouthFunnel
        case mouthSmile
        case mouthClose
        case mouthRollLower
        case trackingMode = "tracking_mode"
        case timestamp
    }

    public static let neutral = MouthBlendShapeSample(mouthClose: 0.35, trackingMode: .simulated)

    public func value(for featureKey: String) -> Double? {
        switch featureKey {
        case "jawOpen": return jawOpen
        case "tongueOut": return tongueOut
        case "mouthPucker": return mouthPucker
        case "mouthFunnel": return mouthFunnel
        case "mouthSmile": return mouthSmile
        case "mouthClose": return mouthClose
        case "mouthRollLower": return mouthRollLower
        default: return nil
        }
    }

    /// Generates an idealized blendshape sample for demos and simulator previews.
    public static func idealSample(for viseme: VisemeID) -> MouthBlendShapeSample {
        switch viseme {
        case .thTongue:
            return MouthBlendShapeSample(jawOpen: 0.25, tongueOut: 0.65, trackingMode: .simulated)
        case .fVBite:
            return MouthBlendShapeSample(jawOpen: 0.16, mouthRollLower: 0.60, trackingMode: .simulated)
        case .aeBigOpen:
            return MouthBlendShapeSample(jawOpen: 0.78, mouthSmile: 0.48, trackingMode: .simulated)
        case .eeWideSmile:
            return MouthBlendShapeSample(jawOpen: 0.18, mouthSmile: 0.80, trackingMode: .simulated)
        case .ooRoundLips:
            return MouthBlendShapeSample(jawOpen: 0.15, mouthPucker: 0.80, mouthFunnel: 0.62, trackingMode: .simulated)
        case .rCurl:
            return MouthBlendShapeSample(jawOpen: 0.26, mouthPucker: 0.48, mouthFunnel: 0.60, trackingMode: .simulated)
        case .lTipUp:
            return MouthBlendShapeSample(jawOpen: 0.38, tongueOut: 0.08, mouthSmile: 0.35, trackingMode: .simulated)
        case .sZTeeth:
            return MouthBlendShapeSample(jawOpen: 0.12, tongueOut: 0.02, mouthSmile: 0.55, trackingMode: .simulated)
        case .mBPClosed:
            return MouthBlendShapeSample(jawOpen: 0.03, mouthClose: 0.85, trackingMode: .simulated)
        case .shChFunnel:
            return MouthBlendShapeSample(jawOpen: 0.20, mouthPucker: 0.55, mouthFunnel: 0.75, trackingMode: .simulated)
        }
    }

    private static func clamp(_ v: Double) -> Double {
        min(max(v, 0.0), 1.0)
    }
}

/// Real-time on-device mouth coaching evaluation result (always positive: 1...3 stars).
public struct MouthCoachingFeedback: Equatable, Sendable {
    public let visemeId: VisemeID
    public let matchScore: Double
    public let stars: Int
    public let isTargetAchieved: Bool
    public let cueZh: String
    public let cueEn: String
    public let confidenceNote: String?

    public init(
        visemeId: VisemeID,
        matchScore: Double,
        stars: Int,
        isTargetAchieved: Bool,
        cueZh: String,
        cueEn: String,
        confidenceNote: String? = nil
    ) {
        self.visemeId = visemeId
        self.matchScore = matchScore
        self.stars = max(1, min(3, stars))
        self.isTargetAchieved = isTargetAchieved
        self.cueZh = cueZh
        self.cueEn = cueEn
        self.confidenceNote = confidenceNote
    }
}

public struct PhonemeScoreResult: Codable, Identifiable, Equatable, Sendable {
    public let phoneme: String
    public let visemeId: VisemeID
    public let accuracyScore: Double
    public let needsMouthFocus: Bool

    public var id: String { "\(phoneme)_\(visemeId.rawValue)" }

    enum CodingKeys: String, CodingKey {
        case phoneme
        case visemeId = "viseme_id"
        case accuracyScore = "accuracy_score"
        case needsMouthFocus = "needs_mouth_focus"
    }
}

public struct PronunciationAssessmentResponse: Codable, Equatable, Sendable {
    public let provider: String
    public let targetWord: String
    public let recognizedText: String
    public let overallScore: Double
    public let stars: Int
    public let praiseZh: String
    public let praiseEn: String
    public let focusVisemeId: VisemeID
    public let mouthTipZh: String
    public let mouthTipEn: String
    public let phonemeScores: [PhonemeScoreResult]
    public let budgetFallback: Bool

    public init(
        provider: String,
        targetWord: String,
        recognizedText: String,
        overallScore: Double,
        stars: Int,
        praiseZh: String,
        praiseEn: String,
        focusVisemeId: VisemeID,
        mouthTipZh: String,
        mouthTipEn: String,
        phonemeScores: [PhonemeScoreResult],
        budgetFallback: Bool = false
    ) {
        self.provider = provider
        self.targetWord = targetWord
        self.recognizedText = recognizedText
        self.overallScore = overallScore
        self.stars = stars
        self.praiseZh = praiseZh
        self.praiseEn = praiseEn
        self.focusVisemeId = focusVisemeId
        self.mouthTipZh = mouthTipZh
        self.mouthTipEn = mouthTipEn
        self.phonemeScores = phonemeScores
        self.budgetFallback = budgetFallback
    }

    enum CodingKeys: String, CodingKey {
        case provider
        case targetWord = "target_word"
        case recognizedText = "recognized_text"
        case overallScore = "overall_score"
        case stars
        case praiseZh = "praise_zh"
        case praiseEn = "praise_en"
        case focusVisemeId = "focus_viseme_id"
        case mouthTipZh = "mouth_tip_zh"
        case mouthTipEn = "mouth_tip_en"
        case phonemeScores = "phoneme_scores"
        case budgetFallback = "budget_fallback"
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.provider = try container.decode(String.self, forKey: .provider)
        self.targetWord = try container.decode(String.self, forKey: .targetWord)
        self.recognizedText = try container.decode(String.self, forKey: .recognizedText)
        self.overallScore = try container.decode(Double.self, forKey: .overallScore)
        self.stars = try container.decode(Int.self, forKey: .stars)
        self.praiseZh = try container.decode(String.self, forKey: .praiseZh)
        self.praiseEn = try container.decode(String.self, forKey: .praiseEn)
        self.focusVisemeId = try container.decode(VisemeID.self, forKey: .focusVisemeId)
        self.mouthTipZh = try container.decode(String.self, forKey: .mouthTipZh)
        self.mouthTipEn = try container.decode(String.self, forKey: .mouthTipEn)
        self.phonemeScores = try container.decode([PhonemeScoreResult].self, forKey: .phonemeScores)
        self.budgetFallback = try container.decodeIfPresent(Bool.self, forKey: .budgetFallback) ?? false
    }
}

public struct VisemeTimelineCue: Codable, Identifiable, Equatable, Sendable {
    public let startMs: Int
    public let durationMs: Int
    public let visemeId: VisemeID
    public let intensity: Double

    public var id: String { "\(startMs)_\(visemeId.rawValue)" }

    enum CodingKeys: String, CodingKey {
        case startMs = "start_ms"
        case durationMs = "duration_ms"
        case visemeId = "viseme_id"
        case intensity
    }
}

public struct DialogueTurnResponse: Codable, Equatable, Sendable {
    public let unitId: String
    public let turnIndex: Int
    public let nextTurnIndex: Int?
    public let isUnitComplete: Bool
    public let teacherReplyEn: String
    public let teacherReplyZh: String
    public let praiseEn: String
    public let praiseZh: String
    public let stars: Int
    public let focusVisemeId: VisemeID
    public let visemeTimeline: [VisemeTimelineCue]
    public let provider: String
    public let budgetFallback: Bool

    public init(
        unitId: String,
        turnIndex: Int,
        nextTurnIndex: Int?,
        isUnitComplete: Bool,
        teacherReplyEn: String,
        teacherReplyZh: String,
        praiseEn: String,
        praiseZh: String,
        stars: Int,
        focusVisemeId: VisemeID,
        visemeTimeline: [VisemeTimelineCue],
        provider: String,
        budgetFallback: Bool = false
    ) {
        self.unitId = unitId
        self.turnIndex = turnIndex
        self.nextTurnIndex = nextTurnIndex
        self.isUnitComplete = isUnitComplete
        self.teacherReplyEn = teacherReplyEn
        self.teacherReplyZh = teacherReplyZh
        self.praiseEn = praiseEn
        self.praiseZh = praiseZh
        self.stars = stars
        self.focusVisemeId = focusVisemeId
        self.visemeTimeline = visemeTimeline
        self.provider = provider
        self.budgetFallback = budgetFallback
    }

    enum CodingKeys: String, CodingKey {
        case unitId = "unit_id"
        case turnIndex = "turn_index"
        case nextTurnIndex = "next_turn_index"
        case isUnitComplete = "is_unit_complete"
        case teacherReplyEn = "teacher_reply_en"
        case teacherReplyZh = "teacher_reply_zh"
        case praiseEn = "praise_en"
        case praiseZh = "praise_zh"
        case stars
        case focusVisemeId = "focus_viseme_id"
        case visemeTimeline = "viseme_timeline"
        case provider
        case budgetFallback = "budget_fallback"
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.unitId = try container.decode(String.self, forKey: .unitId)
        self.turnIndex = try container.decode(Int.self, forKey: .turnIndex)
        self.nextTurnIndex = try container.decodeIfPresent(Int.self, forKey: .nextTurnIndex)
        self.isUnitComplete = try container.decode(Bool.self, forKey: .isUnitComplete)
        self.teacherReplyEn = try container.decode(String.self, forKey: .teacherReplyEn)
        self.teacherReplyZh = try container.decode(String.self, forKey: .teacherReplyZh)
        self.praiseEn = try container.decode(String.self, forKey: .praiseEn)
        self.praiseZh = try container.decode(String.self, forKey: .praiseZh)
        self.stars = try container.decode(Int.self, forKey: .stars)
        self.focusVisemeId = try container.decode(VisemeID.self, forKey: .focusVisemeId)
        self.visemeTimeline = try container.decode([VisemeTimelineCue].self, forKey: .visemeTimeline)
        self.provider = try container.decode(String.self, forKey: .provider)
        self.budgetFallback = try container.decodeIfPresent(Bool.self, forKey: .budgetFallback) ?? false
    }
}
