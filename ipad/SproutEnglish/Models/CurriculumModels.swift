import Foundation

/// Canonical viseme identifiers shared between `curriculum/phoneme_visemes.json`,
/// the iPad SwiftUI app, and the Python FastAPI gateway.
public enum VisemeID: String, Codable, CaseIterable, Identifiable, Hashable, Sendable {
    case thTongue = "TH_TONGUE"
    case fVBite = "F_V_BITE"
    case aeBigOpen = "AE_BIG_OPEN"
    case eeWideSmile = "EE_WIDE_SMILE"
    case ooRoundLips = "OO_ROUND_LIPS"
    case rCurl = "R_CURL"
    case lTipUp = "L_TIP_UP"
    case sZTeeth = "S_Z_TEETH"
    case mBPClosed = "M_B_P_CLOSED"
    case shChFunnel = "SH_CH_FUNNEL"

    public var id: String { rawValue }
}

public struct BlendShapeTargetRange: Codable, Equatable, Sendable {
    public let min: Double
    public let max: Double
    public let weight: Double

    public init(min: Double, max: Double, weight: Double) {
        self.min = min
        self.max = max
        self.weight = weight
    }
}

public struct PhonemeVisemeSpec: Codable, Identifiable, Equatable, Sendable {
    public let visemeId: VisemeID
    public let ipa: String
    public let ipaVariants: [String]
    public let displayNameEn: String
    public let displayNameZh: String
    public let exampleWords: [String]
    public let kidCueZh: String
    public let kidCueEn: String
    public let commonCnPitfallZh: String
    public let visualFocus: String
    public let blendshapeTargets: [String: BlendShapeTargetRange]

    public var id: VisemeID { visemeId }

    enum CodingKeys: String, CodingKey {
        case visemeId = "viseme_id"
        case ipa
        case ipaVariants = "ipa_variants"
        case displayNameEn = "display_name_en"
        case displayNameZh = "display_name_zh"
        case exampleWords = "example_words"
        case kidCueZh = "kid_cue_zh"
        case kidCueEn = "kid_cue_en"
        case commonCnPitfallZh = "common_cn_pitfall_zh"
        case visualFocus = "visual_focus"
        case blendshapeTargets = "blendshape_targets"
    }
}

public struct PhonemeVisemeCatalog: Codable, Equatable, Sendable {
    public let schemaVersion: String
    public let visemes: [PhonemeVisemeSpec]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case visemes
    }

    public func spec(for id: VisemeID) -> PhonemeVisemeSpec? {
        visemes.first { $0.visemeId == id }
    }
}

public struct WordItem: Codable, Identifiable, Equatable, Sendable {
    public let wordId: String
    public let word: String
    public let zhMeaning: String
    public let emoji: String
    public let ipa: String
    public let phonicsChunks: [String]
    public let primaryVisemeId: VisemeID
    public let visemeSequence: [VisemeID]
    public let exampleSentence: String
    public let exampleSentenceZh: String

    public var id: String { wordId }

    enum CodingKeys: String, CodingKey {
        case wordId = "word_id"
        case word
        case zhMeaning = "zh_meaning"
        case emoji
        case ipa
        case phonicsChunks = "phonics_chunks"
        case primaryVisemeId = "primary_viseme_id"
        case visemeSequence = "viseme_sequence"
        case exampleSentence = "example_sentence"
        case exampleSentenceZh = "example_sentence_zh"
    }
}

public struct DialogueTurnScript: Codable, Identifiable, Equatable, Sendable {
    public let turnIndex: Int
    public let teacherPromptEn: String
    public let teacherPromptZh: String
    public let expectedKeywords: [String]
    public let targetVisemeId: VisemeID
    public let sampleChildReplies: [String]
    public let gentleRecastEn: String
    public let gentleRecastZh: String
    public let praiseEn: String
    public let praiseZh: String

    public var id: Int { turnIndex }

    enum CodingKeys: String, CodingKey {
        case turnIndex = "turn_index"
        case teacherPromptEn = "teacher_prompt_en"
        case teacherPromptZh = "teacher_prompt_zh"
        case expectedKeywords = "expected_keywords"
        case targetVisemeId = "target_viseme_id"
        case sampleChildReplies = "sample_child_replies"
        case gentleRecastEn = "gentle_recast_en"
        case gentleRecastZh = "gentle_recast_zh"
        case praiseEn = "praise_en"
        case praiseZh = "praise_zh"
    }
}

public struct LessonUnit: Codable, Identifiable, Equatable, Sendable {
    public let unitId: String
    public let unitNumber: Int
    public let titleEn: String
    public let titleZh: String
    public let themeColorHex: String
    public let iconEmoji: String
    public let summaryZh: String
    public let words: [WordItem]
    public let dialogueTurns: [DialogueTurnScript]

    public var id: String { unitId }

    enum CodingKeys: String, CodingKey {
        case unitId = "unit_id"
        case unitNumber = "unit_number"
        case titleEn = "title_en"
        case titleZh = "title_zh"
        case themeColorHex = "theme_color_hex"
        case iconEmoji = "icon_emoji"
        case summaryZh = "summary_zh"
        case words
        case dialogueTurns = "dialogue_turns"
    }
}

public struct CurriculumCatalog: Codable, Equatable, Sendable {
    public let schemaVersion: String
    public let targetAge: Int
    public let recommendedSessionMinutes: Int
    public let eyeCareBreakMinutes: Int
    public let units: [LessonUnit]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case targetAge = "target_age"
        case recommendedSessionMinutes = "recommended_session_minutes"
        case eyeCareBreakMinutes = "eye_care_break_minutes"
        case units
    }
}

/// Loads bundled curriculum JSON resources (packaged by XcodeGen from `../curriculum/`),
/// falling back to a minimal embedded preview dataset if invoked outside an app bundle.
public enum CurriculumLoader {
    public static func loadVisemes(from bundle: Bundle = .main) -> PhonemeVisemeCatalog {
        if let url = bundle.url(forResource: "phoneme_visemes", withExtension: "json"),
           let data = try? Data(contentsOf: url),
           let decoded = try? JSONDecoder().decode(PhonemeVisemeCatalog.self, from: data) {
            return decoded
        }
        return fallbackVisemeCatalog
    }

    public static func loadUnits(from bundle: Bundle = .main) -> CurriculumCatalog {
        if let url = bundle.url(forResource: "units", withExtension: "json"),
           let data = try? Data(contentsOf: url),
           let decoded = try? JSONDecoder().decode(CurriculumCatalog.self, from: data) {
            return decoded
        }
        return fallbackCurriculumCatalog
    }

    public static let fallbackVisemeCatalog = PhonemeVisemeCatalog(
        schemaVersion: "1.0.0-fallback",
        visemes: [
            PhonemeVisemeSpec(
                visemeId: .thTongue,
                ipa: "/θ/",
                ipaVariants: ["/θ/", "/ð/"],
                displayNameEn: "Tiny Tongue Tip",
                displayNameZh: "轻咬舌尖音",
                exampleWords: ["thanks", "three"],
                kidCueZh: "小舌头轻轻探出门，牙齿轻轻碰一碰",
                kidCueEn: "Show a tiny tongue tip gently between your teeth!",
                commonCnPitfallZh: "容易用 /s/ 替代，忘记把舌尖探出。",
                visualFocus: "tongue_between_teeth",
                blendshapeTargets: [
                    "tongueOut": BlendShapeTargetRange(min: 0.35, max: 1.0, weight: 0.65),
                    "jawOpen": BlendShapeTargetRange(min: 0.12, max: 0.42, weight: 0.35),
                ]
            ),
            PhonemeVisemeSpec(
                visemeId: .aeBigOpen,
                ipa: "/æ/",
                ipaVariants: ["/æ/"],
                displayNameEn: "Big Apple Bite",
                displayNameZh: "大口吃苹果音",
                exampleWords: ["apple", "happy"],
                kidCueZh: "张大嘴巴，像咬一口大红苹果",
                kidCueEn: "Open wide like biting a big crunchy apple!",
                commonCnPitfallZh: "下巴张开幅度不够。",
                visualFocus: "wide_open_jaw",
                blendshapeTargets: [
                    "jawOpen": BlendShapeTargetRange(min: 0.55, max: 1.0, weight: 0.7),
                    "mouthSmile": BlendShapeTargetRange(min: 0.25, max: 0.85, weight: 0.3),
                ]
            ),
            PhonemeVisemeSpec(
                visemeId: .fVBite,
                ipa: "/f/",
                ipaVariants: ["/f/", "/v/"],
                displayNameEn: "Bunny Teeth Lip",
                displayNameZh: "上齿轻碰下唇音",
                exampleWords: ["fine", "fish"],
                kidCueZh: "小白兔门牙，轻轻咬住下嘴唇吹风",
                kidCueEn: "Bunny teeth gently touch your bottom lip and blow!",
                commonCnPitfallZh: "上牙未轻搭下唇。",
                visualFocus: "upper_teeth_lower_lip",
                blendshapeTargets: [
                    "mouthRollLower": BlendShapeTargetRange(min: 0.3, max: 0.9, weight: 0.65),
                    "jawOpen": BlendShapeTargetRange(min: 0.05, max: 0.28, weight: 0.35),
                ]
            ),
        ]
    )

    public static let fallbackCurriculumCatalog = CurriculumCatalog(
        schemaVersion: "1.0.0-fallback",
        targetAge: 6,
        recommendedSessionMinutes: 6,
        eyeCareBreakMinutes: 10,
        units: [
            LessonUnit(
                unitId: "unit_1_hello_feelings",
                unitNumber: 1,
                titleEn: "Hello & Feelings",
                titleZh: "你好与心情",
                themeColorHex: "#FFB703",
                iconEmoji: "👋",
                summaryZh: "学会微笑打招呼与表达心情。",
                words: [
                    WordItem(
                        wordId: "u1_thanks",
                        word: "thanks",
                        zhMeaning: "谢谢",
                        emoji: "🙏",
                        ipa: "/θæŋks/",
                        phonicsChunks: ["th", "a", "nk", "s"],
                        primaryVisemeId: .thTongue,
                        visemeSequence: [.thTongue, .aeBigOpen, .sZTeeth],
                        exampleSentence: "Thanks, my friend!",
                        exampleSentenceZh: "谢谢你，我的朋友！"
                    ),
                    WordItem(
                        wordId: "u1_happy",
                        word: "happy",
                        zhMeaning: "开心的",
                        emoji: "😄",
                        ipa: "/ˈhæpi/",
                        phonicsChunks: ["h", "a", "pp", "y"],
                        primaryVisemeId: .aeBigOpen,
                        visemeSequence: [.aeBigOpen, .mBPClosed, .eeWideSmile],
                        exampleSentence: "I am happy today!",
                        exampleSentenceZh: "我今天很开心！"
                    ),
                ],
                dialogueTurns: [
                    DialogueTurnScript(
                        turnIndex: 1,
                        teacherPromptEn: "Hello, little star! Are you happy today?",
                        teacherPromptZh: "你好呀小星星！你今天开心吗？",
                        expectedKeywords: ["happy", "hello"],
                        targetVisemeId: .aeBigOpen,
                        sampleChildReplies: ["I am happy!"],
                        gentleRecastEn: "Yay! Open wide and say happy!",
                        gentleRecastZh: "太棒啦！张大嘴巴说 happy！",
                        praiseEn: "Super bright smile!",
                        praiseZh: "笑容超级灿烂！"
                    ),
                ]
            ),
        ]
    )
}
