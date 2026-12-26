import Foundation
#if canImport(AVFoundation)
import AVFoundation
#endif

// MARK: - Offline Audio Manifest Models (`assets/audio/manifest.json`)

public struct AudioWordBoundary: Codable, Equatable, Sendable {
    public let text: String
    public let startMs: Int
    public let durationMs: Int

    enum CodingKeys: String, CodingKey {
        case text
        case startMs = "start_ms"
        case durationMs = "duration_ms"
    }
}

public struct AudioManifestItem: Codable, Equatable, Sendable {
    public let audioId: String
    public let kind: String
    public let unitId: String
    public let text: String
    public let rate: String
    public let voice: String
    public let relativePath: String
    public let url: String
    public let fileSizeBytes: Int
    public let durationMs: Int
    public let focusVisemeId: VisemeID
    public let wordBoundaries: [AudioWordBoundary]
    public let visemeTimeline: [VisemeTimelineCue]
    public let wordId: String?
    public let word: String?
    public let turnIndex: Int?

    enum CodingKeys: String, CodingKey {
        case audioId = "audio_id"
        case kind
        case unitId = "unit_id"
        case text
        case rate
        case voice
        case relativePath = "relative_path"
        case url
        case fileSizeBytes = "file_size_bytes"
        case durationMs = "duration_ms"
        case focusVisemeId = "focus_viseme_id"
        case wordBoundaries = "word_boundaries"
        case visemeTimeline = "viseme_timeline"
        case wordId = "word_id"
        case word
        case turnIndex = "turn_index"
    }
}

public struct AudioManifest: Codable, Equatable, Sendable {
    public let schemaVersion: String
    public let engine: String
    public let voice: String
    public let generatedAt: String
    public let trackCount: Int
    public let totalSizeBytes: Int
    public let items: [String: AudioManifestItem]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case engine
        case voice
        case generatedAt = "generated_at"
        case trackCount = "track_count"
        case totalSizeBytes = "total_size_bytes"
        case items
    }
}

// MARK: - Offline-First Lesson Audio Player with 60Hz Viseme Lip-Sync

/// Plays pre-generated offline MP3 tracks (preferring App Bundle, then local disk cache,
/// then downloading from the `oci-main-sg` `/assets/audio/...` static endpoint) and drives
/// millisecond-aligned `viseme_timeline` updates via a 60Hz timer.
/// Falls back gracefully to `AVSpeechSynthesizer` when an offline track is unavailable.
@MainActor
public final class LessonAudioPlayer: ObservableObject {
    @Published public private(set) var isPlaying: Bool = false
    @Published public private(set) var activeTrackId: String?
    @Published public private(set) var isManifestLoaded: Bool = false
    @Published public private(set) var allowRemoteFetch: Bool = true

    public var onVisemeChange: ((VisemeID) -> Void)?
    public var onPlaybackStateChange: ((Bool) -> Void)?

    private var manifest: AudioManifest?
    private var gatewayBaseURL: URL
    private let bundle: Bundle
    private let session: URLSession
    private let cacheDirectory: URL

    private var activeTimeline: [VisemeTimelineCue] = []
    private var lastEmittedViseme: VisemeID?
    private var syncTimer: Timer?
    private var loadTask: Task<Void, Never>?

    #if canImport(AVFoundation)
    private var audioPlayer: AVAudioPlayer?
    private var playerDelegate: PlayerDelegateProxy?
    private let speechSynthesizer = AVSpeechSynthesizer()
    private var speechDelegate: SpeechSynthesizerDelegateProxy?
    private var activeUtterance: AVSpeechUtterance?
    #endif

    public init(
        gatewayBaseURL: URL = BackendPronunciationClient.defaultGatewayBaseURL,
        allowRemoteFetch: Bool = true,
        bundle: Bundle = .main,
        session: URLSession = .shared
    ) {
        self.gatewayBaseURL = gatewayBaseURL
        self.allowRemoteFetch = allowRemoteFetch
        self.bundle = bundle
        self.session = session

        let baseCache = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
        self.cacheDirectory = baseCache.appendingPathComponent("SproutAudioCache", isDirectory: true)

        #if canImport(AVFoundation)
        let delegate = SpeechSynthesizerDelegateProxy(
            onStart: { [weak self] utterance in
                self?.handleSpeechUtteranceStarted(utterance)
            },
            onFinish: { [weak self] utterance in
                self?.handleSpeechUtteranceEnded(utterance)
            }
        )
        self.speechDelegate = delegate
        self.speechSynthesizer.delegate = delegate
        #endif

        loadLocalManifest()
    }

    public func configureGateway(baseURL: URL, allowRemoteFetch: Bool = true) {
        self.gatewayBaseURL = baseURL
        self.allowRemoteFetch = allowRemoteFetch
    }

    public func setRemoteFetchEnabled(_ enabled: Bool) {
        self.allowRemoteFetch = enabled
    }

    /// Loads `assets/audio/manifest.json` from bundle or disk cache, and refreshes from SG `/assets/audio/manifest.json`.
    public func refreshManifestFromGateway() async {
        guard allowRemoteFetch else { return }
        let manifestURL = gatewayBaseURL.appendingPathComponent("assets/audio/manifest.json")
        var request = URLRequest(url: manifestURL)
        request.timeoutInterval = 8

        guard let (data, response) = try? await session.data(for: request),
              let http = response as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              let decoded = try? JSONDecoder().decode(AudioManifest.self, from: data) else {
            return
        }

        self.manifest = decoded
        self.isManifestLoaded = true
        saveToCache(data: data, relativePath: "manifest.json")
    }

    // MARK: - High-Level Lesson Playback API

    public func playWord(_ word: WordItem, slow: Bool) {
        let audioId = "word:\(word.wordId):\(slow ? "slow" : "normal")"
        playTrack(
            audioId: audioId,
            fallbackText: word.word,
            fallbackSlowRate: slow,
            fallbackViseme: word.primaryVisemeId
        )
    }

    public func playSentence(for word: WordItem) {
        let audioId = "sentence:\(word.wordId)"
        playTrack(
            audioId: audioId,
            fallbackText: word.exampleSentence,
            fallbackSlowRate: false,
            fallbackViseme: word.primaryVisemeId
        )
    }

    public func playDialoguePrompt(
        unitId: String,
        turnIndex: Int,
        fallbackText: String,
        focusViseme: VisemeID
    ) {
        let audioId = "dialogue:\(unitId):turn_\(turnIndex)"
        playTrack(
            audioId: audioId,
            fallbackText: fallbackText,
            fallbackSlowRate: false,
            fallbackViseme: focusViseme
        )
    }

    /// Plays a manifest track by ID if available locally or via SG `/assets/audio/...` cache;
    /// falls back cleanly to `AVSpeechSynthesizer` if offline audio cannot be loaded.
    public func playTrack(
        audioId: String,
        fallbackText: String,
        fallbackSlowRate: Bool,
        fallbackViseme: VisemeID? = nil
    ) {
        stop()
        loadTask?.cancel()

        loadTask = Task { [weak self] in
            guard let self else { return }
            if self.manifest == nil, self.allowRemoteFetch {
                await self.refreshManifestFromGateway()
            }
            if Task.isCancelled { return }

            guard let item = self.manifest?.items[audioId],
                  let audioData = await self.resolveAudioData(for: item) else {
                if let viseme = fallbackViseme {
                    self.onVisemeChange?(viseme)
                }
                self.speakWithSystemTTS(fallbackText, slowRate: fallbackSlowRate)
                return
            }

            if Task.isCancelled { return }
            self.startAudioPlayback(data: audioData, item: item, fallbackText: fallbackText, fallbackSlowRate: fallbackSlowRate)
        }
    }

    /// Direct system TTS fallback for dynamic replies (e.g. live Gemini feedback sentences).
    public func speakWithSystemTTS(_ text: String, slowRate: Bool) {
        stopAudioEngineOnly()
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }

        #if canImport(AVFoundation)
        activeUtterance = nil
        if speechSynthesizer.isSpeaking {
            speechSynthesizer.stopSpeaking(at: .immediate)
        }

        let audioSession = AVAudioSession.sharedInstance()
        try? audioSession.setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
        try? audioSession.setActive(true)

        let utterance = AVSpeechUtterance(string: trimmed)
        utterance.voice = AVSpeechSynthesisVoice(language: "en-US")
        utterance.rate = slowRate ? 0.36 : 0.44
        utterance.pitchMultiplier = 1.12

        activeUtterance = utterance
        if !isPlaying {
            isPlaying = true
            onPlaybackStateChange?(true)
        }
        speechSynthesizer.speak(utterance)
        #endif
    }

    public func stop() {
        loadTask?.cancel()
        loadTask = nil
        #if canImport(AVFoundation)
        activeUtterance = nil
        if speechSynthesizer.isSpeaking {
            speechSynthesizer.stopSpeaking(at: .immediate)
        }
        #endif
        stopAudioEngineOnly()
    }

    // MARK: - Internal Playback & 60Hz Viseme Driver

    private func stopAudioEngineOnly() {
        syncTimer?.invalidate()
        syncTimer = nil
        activeTimeline = []
        lastEmittedViseme = nil
        activeTrackId = nil

        #if canImport(AVFoundation)
        audioPlayer?.stop()
        audioPlayer = nil
        playerDelegate = nil
        #endif

        if isPlaying {
            isPlaying = false
            onPlaybackStateChange?(false)
        }
    }

    private func startAudioPlayback(
        data: Data,
        item: AudioManifestItem,
        fallbackText: String,
        fallbackSlowRate: Bool
    ) {
        #if canImport(AVFoundation)
        do {
            let audioSession = AVAudioSession.sharedInstance()
            try? audioSession.setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
            try? audioSession.setActive(true)

            let player = try AVAudioPlayer(data: data)
            let delegate = PlayerDelegateProxy { [weak self] in
                self?.handleAudioPlaybackCompleted(focusViseme: item.focusVisemeId)
            }
            player.delegate = delegate
            player.prepareToPlay()

            self.audioPlayer = player
            self.playerDelegate = delegate
            self.activeTimeline = item.visemeTimeline
            self.activeTrackId = item.audioId
            self.lastEmittedViseme = nil

            guard player.play() else {
                speakWithSystemTTS(fallbackText, slowRate: fallbackSlowRate)
                return
            }

            self.isPlaying = true
            self.onPlaybackStateChange?(true)
            self.start60HzVisemeSyncTimer(fallbackViseme: item.focusVisemeId)
        } catch {
            speakWithSystemTTS(fallbackText, slowRate: fallbackSlowRate)
        }
        #else
        onVisemeChange?(item.focusVisemeId)
        #endif
    }

    private func start60HzVisemeSyncTimer(fallbackViseme: VisemeID) {
        syncTimer?.invalidate()
        syncTimer = Timer.scheduledTimer(withTimeInterval: 1.0 / 60.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.tickVisemeSync(fallbackViseme: fallbackViseme)
            }
        }
        if let timer = syncTimer {
            RunLoop.main.add(timer, forMode: .common)
        }
    }

    private func tickVisemeSync(fallbackViseme: VisemeID) {
        #if canImport(AVFoundation)
        guard let player = audioPlayer, player.isPlaying else {
            return
        }
        let currentMs = Int(player.currentTime * 1000.0)
        if let cue = Self.activeCue(at: currentMs, in: activeTimeline) {
            if cue.visemeId != lastEmittedViseme {
                lastEmittedViseme = cue.visemeId
                onVisemeChange?(cue.visemeId)
            }
        } else if lastEmittedViseme == nil {
            lastEmittedViseme = fallbackViseme
            onVisemeChange?(fallbackViseme)
        }
        #endif
    }

    private func handleAudioPlaybackCompleted(focusViseme: VisemeID) {
        stopAudioEngineOnly()
        onVisemeChange?(focusViseme)
    }

    #if canImport(AVFoundation)
    private func handleSpeechUtteranceStarted(_ utterance: AVSpeechUtterance) {
        guard activeUtterance === utterance else { return }
        if !isPlaying {
            isPlaying = true
            onPlaybackStateChange?(true)
        }
    }

    private func handleSpeechUtteranceEnded(_ utterance: AVSpeechUtterance) {
        guard activeUtterance === utterance else { return }
        activeUtterance = nil
        if audioPlayer == nil, isPlaying {
            isPlaying = false
            onPlaybackStateChange?(false)
        }
    }
    #endif

    /// Pure lookup helper for locating the active Viseme cue at `timeMs`.
    nonisolated public static func activeCue(
        at timeMs: Int,
        in timeline: [VisemeTimelineCue]
    ) -> VisemeTimelineCue? {
        guard !timeline.isEmpty else { return nil }
        for cue in timeline {
            if timeMs >= cue.startMs && timeMs < cue.startMs + cue.durationMs {
                return cue
            }
        }
        // Hold the most recently passed cue between gaps so the mouth transitions smoothly.
        return timeline.last(where: { $0.startMs <= timeMs }) ?? timeline.first
    }

    // MARK: - Bundle & Disk Cache Resolution

    private func loadLocalManifest() {
        // 1. Check App Bundle (`assets/audio/manifest.json`, `audio/manifest.json`, or root `manifest.json`)
        let candidateURLs: [URL?] = [
            bundle.url(forResource: "manifest", withExtension: "json", subdirectory: "audio"),
            bundle.url(forResource: "manifest", withExtension: "json", subdirectory: "assets/audio"),
            bundle.url(forResource: "manifest", withExtension: "json"),
            cacheDirectory.appendingPathComponent("manifest.json"),
        ]
        for candidate in candidateURLs.compactMap({ $0 }) {
            if let data = try? Data(contentsOf: candidate),
               let decoded = try? JSONDecoder().decode(AudioManifest.self, from: data) {
                self.manifest = decoded
                self.isManifestLoaded = true
                return
            }
        }
    }

    /// Splits a manifest `relative_path` (e.g. `"words/u1_thanks_normal.mp3"`) into
    /// `(subDir, fileName, fileExt)` without `URL(fileURLWithPath:)` CWD contamination.
    nonisolated internal static func splitRelativeResourcePath(
        _ relativePath: String
    ) -> (subDir: String, fileName: String, fileExt: String) {
        let trimmed = relativePath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let components = trimmed.split(separator: "/").map(String.init)
        let lastComponent = components.last ?? trimmed
        let subDir = components.dropLast().joined(separator: "/")

        let dotParts = lastComponent.split(separator: ".", omittingEmptySubsequences: false)
        if dotParts.count >= 2, let rawExt = dotParts.last, !rawExt.isEmpty {
            let stem = dotParts.dropLast().joined(separator: ".")
            if !stem.isEmpty {
                return (subDir, stem, String(rawExt))
            }
        }
        return (subDir, lastComponent, "mp3")
    }

    private func resolveAudioData(for item: AudioManifestItem) async -> Data? {
        // 1. Check App Bundle
        let parsed = Self.splitRelativeResourcePath(item.relativePath)
        let fileName = parsed.fileName
        let fileExt = parsed.fileExt
        let subDir = parsed.subDir
        let audioSubdir = subDir.isEmpty ? "audio" : "audio/\(subDir)"
        let assetsAudioSubdir = subDir.isEmpty ? "assets/audio" : "assets/audio/\(subDir)"

        let bundleCandidates: [URL?] = [
            bundle.url(forResource: fileName, withExtension: fileExt, subdirectory: audioSubdir),
            bundle.url(forResource: fileName, withExtension: fileExt, subdirectory: assetsAudioSubdir),
            bundle.url(forResource: fileName, withExtension: fileExt, subdirectory: subDir.isEmpty ? nil : subDir),
            bundle.url(forResource: fileName, withExtension: fileExt),
        ]
        for url in bundleCandidates.compactMap({ $0 }) {
            if let data = try? Data(contentsOf: url), !data.isEmpty {
                return data
            }
        }

        // 2. Check Local Disk Cache
        let cachedURL = cacheDirectory.appendingPathComponent(item.relativePath)
        if let data = try? Data(contentsOf: cachedURL), !data.isEmpty {
            return data
        }

        // 3. Respect offline mode before making any remote network request
        guard allowRemoteFetch else {
            return nil
        }

        // 4. Download once from `oci-main-sg` static `/assets/audio/...` endpoint (anonymous, 0 GCP cost)
        let remotePath = item.url.hasPrefix("/") ? String(item.url.dropFirst()) : item.url
        let remoteURL = gatewayBaseURL.appendingPathComponent(remotePath)
        var request = URLRequest(url: remoteURL)
        request.timeoutInterval = 10

        guard let (data, response) = try? await session.data(for: request),
              let http = response as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              !data.isEmpty else {
            return nil
        }

        saveToCache(data: data, relativePath: item.relativePath)
        return data
    }

    private func saveToCache(data: Data, relativePath: String) {
        let dest = cacheDirectory.appendingPathComponent(relativePath)
        let parent = dest.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: parent, withIntermediateDirectories: true)
        try? data.write(to: dest, options: .atomic)
    }

    deinit {
        syncTimer?.invalidate()
        loadTask?.cancel()
    }
}

#if canImport(AVFoundation)
private final class PlayerDelegateProxy: NSObject, AVAudioPlayerDelegate, @unchecked Sendable {
    private let onFinish: @Sendable () -> Void

    init(onFinish: @escaping @MainActor () -> Void) {
        self.onFinish = {
            Task { @MainActor in
                onFinish()
            }
        }
    }

    func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        onFinish()
    }
}

private final class SpeechSynthesizerDelegateProxy: NSObject, AVSpeechSynthesizerDelegate, @unchecked Sendable {
    private let onStart: @Sendable (AVSpeechUtterance) -> Void
    private let onFinish: @Sendable (AVSpeechUtterance) -> Void

    init(
        onStart: @escaping @MainActor (AVSpeechUtterance) -> Void,
        onFinish: @escaping @MainActor (AVSpeechUtterance) -> Void
    ) {
        self.onStart = { utterance in
            Task { @MainActor in
                onStart(utterance)
            }
        }
        self.onFinish = { utterance in
            Task { @MainActor in
                onFinish(utterance)
            }
        }
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didStart utterance: AVSpeechUtterance) {
        onStart(utterance)
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        onFinish(utterance)
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        onFinish(utterance)
    }
}
#endif
