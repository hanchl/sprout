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
    }
}
