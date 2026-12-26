import Foundation
#if canImport(AVFoundation)
import AVFoundation
#endif
#if canImport(Security)
import Security
#endif

/// Persists parent-configured SG relay gateway settings (`UserDefaults` for URL/toggle,
/// iOS Keychain for `SPROUT_GATEWAY_TOKEN` Bearer secret).
internal struct ParentalGatewaySettingsStore {
    private static let baseURLDefaultsKey = "com.sprout.english.gatewayBaseURL"
    private static let useRemoteDefaultsKey = "com.sprout.english.useRemoteBackend"
    private static let fallbackTokenDefaultsKey = "com.sprout.english.gatewayTokenFallback"
    private static let keychainService = "com.sprout.english.gateway"
    private static let keychainAccount = "sprout_gateway_token"

    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    func loadBaseURLString(defaultValue: String) -> String {
        guard let stored = defaults.string(forKey: Self.baseURLDefaultsKey)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
              !stored.isEmpty else {
            return defaultValue
        }
        return stored
    }

    func saveBaseURLString(_ value: String) {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            defaults.removeObject(forKey: Self.baseURLDefaultsKey)
        } else {
            defaults.set(trimmed, forKey: Self.baseURLDefaultsKey)
        }
    }

    func loadUseRemoteBackend(defaultValue: Bool) -> Bool {
        guard defaults.object(forKey: Self.useRemoteDefaultsKey) != nil else {
            return defaultValue
        }
        return defaults.bool(forKey: Self.useRemoteDefaultsKey)
    }

    func saveUseRemoteBackend(_ value: Bool) {
        defaults.set(value, forKey: Self.useRemoteDefaultsKey)
    }

    func loadGatewayToken() -> String {
        #if canImport(Security)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: Self.keychainService,
            kSecAttrAccount as String: Self.keychainAccount,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecSuccess,
           let data = result as? Data,
           let token = String(data: data, encoding: .utf8) {
            return token.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if status == errSecItemNotFound {
            return ""
        }
        #endif
        return (defaults.string(forKey: Self.fallbackTokenDefaultsKey) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func saveGatewayToken(_ rawToken: String) {
        let trimmed = rawToken.trimmingCharacters(in: .whitespacesAndNewlines)
        #if canImport(Security)
        let baseQuery: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: Self.keychainService,
            kSecAttrAccount as String: Self.keychainAccount,
        ]
        guard !trimmed.isEmpty, let tokenData = trimmed.data(using: .utf8) else {
            SecItemDelete(baseQuery as CFDictionary)
            defaults.removeObject(forKey: Self.fallbackTokenDefaultsKey)
            return
        }

        let updateAttrs: [String: Any] = [
            kSecValueData as String: tokenData,
        ]
        var status = SecItemUpdate(baseQuery as CFDictionary, updateAttrs as CFDictionary)
        if status == errSecItemNotFound {
            var addQuery = baseQuery
            addQuery[kSecValueData as String] = tokenData
            addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            status = SecItemAdd(addQuery as CFDictionary, nil)
        }
        if status == errSecSuccess {
            defaults.removeObject(forKey: Self.fallbackTokenDefaultsKey)
            return
        }
        #endif
        if trimmed.isEmpty {
            defaults.removeObject(forKey: Self.fallbackTokenDefaultsKey)
        } else {
            defaults.set(trimmed, forKey: Self.fallbackTokenDefaultsKey)
        }
    }
}

/// Phases of a 5–8 minute Sprout enlightenment lesson.
public enum LessonStage: Equatable {
    case unitPicker
    case demo
    case mouthPractice
    case feedback
    case dialogue
    case celebration
}

/// Complete lesson state machine driving the virtual teacher, on-device mouth coaching,
/// pronunciation assessment, 3-turn micro-dialogue, star collection, and 10-minute eye-care guard.
@MainActor
public final class LessonSessionViewModel: ObservableObject {
    @Published public var stage: LessonStage = .unitPicker
    @Published public var units: [LessonUnit]
    @Published public var visemeCatalog: PhonemeVisemeCatalog

    @Published public var currentUnit: LessonUnit
    @Published public var currentWordIndex: Int = 0
    @Published public var currentDialogueTurnIndex: Int = 1

    @Published public var teacherMood: TeacherMood = .welcoming
    @Published public var activeViseme: VisemeID = .eeWideSmile
    @Published public var showMouthMagnifier: Bool = true
    @Published public var isSlowMotionDemo: Bool = false
    @Published public var isTeacherSpeaking: Bool = false

    @Published public var totalStars: Int = 0
    @Published public var liveMouthSample: MouthBlendShapeSample = .neutral
    @Published public var liveMouthFeedback: MouthCoachingFeedback?
    @Published public var latestAssessment: PronunciationAssessmentResponse?
    @Published public var latestDialogueResponse: DialogueTurnResponse?
    @Published public var activeTrackingMode: MouthTrackingMode = .simulated

    @Published public var isEvaluating: Bool = false
    /// Mandatory SG HTTPS relay gateway URL (`oci-main-sg` FastAPI gateway; iPad never connects to GCP directly).
    @Published public var backendBaseURLString: String {
        didSet {
            settingsStore.saveBaseURLString(backendBaseURLString)
            configureAudioPlayerGateway()
            scheduleAudioGatewayAndManifestSync()
        }
    }
    /// Optional Bearer token matching `SPROUT_GATEWAY_TOKEN` on the `oci-main-sg` relay gateway.
    @Published public var gatewayToken: String {
        didSet {
            settingsStore.saveGatewayToken(gatewayToken)
        }
    }
    @Published public var useRemoteBackend: Bool {
        didSet {
            settingsStore.saveUseRemoteBackend(useRemoteBackend)
            configureAudioPlayerGateway()
            if useRemoteBackend {
                scheduleAudioGatewayAndManifestSync()
            } else {
                manifestSyncTask?.cancel()
                manifestSyncTask = nil
            }
        }
    }

    // Eye-care protection (10-minute gentle break reminder)
    @Published public var elapsedActiveSeconds: Int = 0
    @Published public var eyeCareBreakRequired: Bool = false
    public let eyeCareLimitSeconds: Int

    public let recorder = AudioRecorderService()
    public let audioPlayer = LessonAudioPlayer()
    private let mouthEvaluator = MouthRuleEvaluator()
    private let localAssessor: LocalPreviewAssessor
    private let settingsStore: ParentalGatewaySettingsStore
    private var mouthAnalyzer: (any MouthShapeAnalyzer)?

    private var bestSpeechMouthSample: (sample: MouthBlendShapeSample, score: Double)?
    private var bestRecordingMouthSample: (sample: MouthBlendShapeSample, score: Double)?

    private var eyeCareTimerTask: Task<Void, Never>?
    private var visemeTimelineTask: Task<Void, Never>?
    private var manifestSyncTask: Task<Void, Never>?

    public init(
        unitsCatalog: CurriculumCatalog = CurriculumLoader.loadUnits(),
        visemeCatalog: PhonemeVisemeCatalog = CurriculumLoader.loadVisemes(),
        userDefaults: UserDefaults = .standard
    ) {
        let store = ParentalGatewaySettingsStore(defaults: userDefaults)
        self.settingsStore = store
        self.backendBaseURLString = store.loadBaseURLString(
            defaultValue: BackendPronunciationClient.defaultGatewayBaseURL.absoluteString
        )
        self.gatewayToken = store.loadGatewayToken()
        self.useRemoteBackend = store.loadUseRemoteBackend(defaultValue: true)

        self.units = unitsCatalog.units
        self.visemeCatalog = visemeCatalog
        self.currentUnit = unitsCatalog.units.first ?? CurriculumLoader.fallbackCurriculumCatalog.units[0]
        self.eyeCareLimitSeconds = max(60, unitsCatalog.eyeCareBreakMinutes * 60)
        self.localAssessor = LocalPreviewAssessor(visemeCatalog: visemeCatalog)

        configureAudioPlayerGateway()
        audioPlayer.onVisemeChange = { [weak self] viseme in
            self?.activeViseme = viseme
        }
        audioPlayer.onPlaybackStateChange = { [weak self] playing in
            self?.isTeacherSpeaking = playing
        }
        startEyeCareTimer()
        Task { [weak self] in
            await self?.syncAudioPlayerGatewayAndManifest()
        }
    }

    public var currentWord: WordItem {
        let safeIdx = min(max(currentWordIndex, 0), max(0, currentUnit.words.count - 1))
        return currentUnit.words[safeIdx]
    }

    public var currentDialogueScript: DialogueTurnScript? {
        let idx = currentDialogueTurnIndex - 1
        guard currentUnit.dialogueTurns.indices.contains(idx) else { return nil }
        return currentUnit.dialogueTurns[idx]
    }

    public var currentVisemeSpec: PhonemeVisemeSpec? {
        visemeCatalog.spec(for: activeViseme)
    }

    public var eyeCareRemainingMinutes: Int {
        max(0, (eyeCareLimitSeconds - elapsedActiveSeconds + 59) / 60)
    }

    // MARK: - Lesson Flow Transitions

    public func selectUnit(_ unit: LessonUnit) {
        cancelVisemeTimeline()
        audioPlayer.stop()
        resetMouthCoachingState()
        currentUnit = unit
        currentWordIndex = 0
        currentDialogueTurnIndex = 1
        latestAssessment = nil
        latestDialogueResponse = nil
        enterWordDemo()
    }

    public func enterWordDemo() {
        cancelVisemeTimeline()
        resetMouthCoachingState()
        stage = .demo
        teacherMood = .demonstrating
        activeViseme = currentWord.primaryVisemeId
        showMouthMagnifier = true
        isSlowMotionDemo = true
        playCurrentWord(slow: true)
    }

    public func enterMouthPractice() {
        cancelVisemeTimeline()
        audioPlayer.stop()
        resetMouthCoachingState()
        stage = .mouthPractice
        teacherMood = .listening
        activeViseme = currentWord.primaryVisemeId
        showMouthMagnifier = true
        isSlowMotionDemo = true
        startMouthTrackingIfAvailable()
    }

    public func toggleSlowMotionDemo() {
        isSlowMotionDemo.toggle()
        playCurrentWord(slow: isSlowMotionDemo)
    }

    public func playCurrentWord(slow: Bool) {
        configureAudioPlayerGateway()
        cancelVisemeTimeline()
        audioPlayer.playWord(currentWord, slow: slow)
    }

    public func playCurrentExampleSentence() {
        configureAudioPlayerGateway()
        cancelVisemeTimeline()
        audioPlayer.playSentence(for: currentWord)
    }

    public func startHoldToSpeak() {
        guard !isEvaluating else { return }
        cancelVisemeTimeline()
        audioPlayer.stop()
        bestSpeechMouthSample = nil
        bestRecordingMouthSample = nil
        isSlowMotionDemo = false
        teacherMood = .listening
        do {
            try recorder.startRecording()
        } catch {
            // Gracefully stay in interactive mode even on iOS simulator without mic permissions
            teacherMood = .encouraging
        }
    }

    public func finishHoldToSpeak(simulatedSpokenText: String? = nil) async {
        guard !isEvaluating else { return }
        let wavData = recorder.stopRecording()
        let recordedSpeechSample = bestSpeechMouthSample?.sample
        let recordedWindowSample = bestRecordingMouthSample?.sample
        bestSpeechMouthSample = nil
        bestRecordingMouthSample = nil

        isEvaluating = true
        defer { isEvaluating = false }

        let assessor = activeAssessor()
        // Never fabricate textbook-ideal mouth telemetry when camera tracking is unavailable (.simulated),
        // and prefer speech-active articulation frames over the post-speech resting stop-tap frame.
        let sampleToSend: MouthBlendShapeSample? = (activeTrackingMode == .simulated)
            ? nil
            : (recordedSpeechSample ?? recordedWindowSample)
        let audioPayload: Data? = wavData.isEmpty ? nil : wavData

        do {
            let result = try await assessor.assessPronunciation(
                word: currentWord,
                audioWavData: audioPayload,
                recognizedTextHint: simulatedSpokenText,
                mouthSample: sampleToSend
            )
            applyAssessmentResult(result)
        } catch {
            // Automatic resilient fallback to offline evaluator using real recorded WAV & mouth metrics
            if let fallback = try? await localAssessor.assessPronunciation(
                word: currentWord,
                audioWavData: audioPayload,
                recognizedTextHint: simulatedSpokenText,
                mouthSample: sampleToSend
            ) {
                applyAssessmentResult(fallback)
            }
        }
    }

    public func advanceAfterFeedback() {
        stopMouthTracking()
        resetMouthCoachingState()
        if currentWordIndex + 1 < currentUnit.words.count {
            currentWordIndex += 1
            enterWordDemo()
        } else {
            enterDialogueStage()
        }
    }

    public func enterDialogueStage() {
        cancelVisemeTimeline()
        resetMouthCoachingState()
        stage = .dialogue
        currentDialogueTurnIndex = 1
        latestDialogueResponse = nil
        teacherMood = .welcoming
        if let firstTurn = currentDialogueScript {
            activeViseme = firstTurn.targetVisemeId
            showMouthMagnifier = false
            playDialoguePrompt(firstTurn)
        }
    }

    public func submitDialogueReply(_ childUtterance: String) async {
        guard !isEvaluating, latestDialogueResponse == nil else { return }
        isEvaluating = true
        defer { isEvaluating = false }

        let assessor = activeAssessor()
        do {
            let response = try await assessor.submitDialogueTurn(
                unit: currentUnit,
                turnIndex: currentDialogueTurnIndex,
                childUtterance: childUtterance
            )
            applyDialogueResponse(response)
        } catch {
            if let fallback = try? await localAssessor.submitDialogueTurn(
                unit: currentUnit,
                turnIndex: currentDialogueTurnIndex,
                childUtterance: childUtterance
            ) {
                applyDialogueResponse(fallback)
            }
        }
    }

    public func advanceDialogueTurn() {
        cancelVisemeTimeline()
        if let next = latestDialogueResponse?.nextTurnIndex {
            currentDialogueTurnIndex = next
            latestDialogueResponse = nil
            if let script = currentDialogueScript {
                activeViseme = script.targetVisemeId
                teacherMood = .welcoming
                playDialoguePrompt(script)
            }
        } else {
            stage = .celebration
            teacherMood = .celebrating
            activeViseme = .eeWideSmile
            showMouthMagnifier = false
            speakTeacherPrompt("Hooray! You earned so many stars today!", slowRate: false)
        }
    }

    public func returnToUnitPicker() {
        cancelVisemeTimeline()
        audioPlayer.stop()
        if recorder.isRecording {
            _ = recorder.stopRecording()
        }
        stopMouthTracking()
        resetMouthCoachingState()
        stage = .unitPicker
        teacherMood = .welcoming
        showMouthMagnifier = false
        isSlowMotionDemo = false
    }

    // MARK: - On-Device Mouth Coaching (Camera Never Leaves Device)

    public func startMouthTrackingIfAvailable() {
        guard mouthAnalyzer == nil else { return }
        guard let analyzer = MouthAnalyzerFactory.makeBestAvailableAnalyzer() else {
            activeTrackingMode = .simulated
            return
        }
        analyzer.onSample = { [weak self] sample in
            self?.handleMouthSample(sample)
        }
        do {
            try analyzer.start()
            mouthAnalyzer = analyzer
            activeTrackingMode = analyzer.trackingMode
        } catch {
            activeTrackingMode = .simulated
        }
    }

    public func stopMouthTracking() {
        mouthAnalyzer?.stop()
        mouthAnalyzer = nil
    }

    public func handleMouthSample(_ sample: MouthBlendShapeSample) {
        guard sample.trackingMode != .simulated else { return }
        liveMouthSample = sample
        let targetViseme = (stage == .mouthPractice) ? currentWord.primaryVisemeId : activeViseme
        let feedback: MouthCoachingFeedback?
        if let spec = visemeCatalog.spec(for: targetViseme) {
            let evaluated = mouthEvaluator.evaluate(sample: sample, target: spec)
            liveMouthFeedback = evaluated
            feedback = evaluated
        } else {
            feedback = nil
        }

        if recorder.isRecording {
            let score = feedback?.matchScore ?? sample.jawOpen
            if bestRecordingMouthSample == nil || score >= (bestRecordingMouthSample?.score ?? -1.0) {
                bestRecordingMouthSample = (sample, score)
            }
            if recorder.isSpeechDetected || recorder.normalizedLevel >= 0.08 {
                if bestSpeechMouthSample == nil || score >= (bestSpeechMouthSample?.score ?? -1.0) {
                    bestSpeechMouthSample = (sample, score)
                }
            }
        }
    }

    private func resetMouthCoachingState() {
        liveMouthSample = .neutral
        liveMouthFeedback = nil
        bestSpeechMouthSample = nil
        bestRecordingMouthSample = nil
    }

    // MARK: - Eye-Care Timer (10-Minute Gentle Rest)

    public func dismissEyeCareBreakAndReset() {
        elapsedActiveSeconds = 0
        eyeCareBreakRequired = false
        switch stage {
        case .mouthPractice:
            teacherMood = .listening
            startMouthTrackingIfAvailable()
        case .demo:
            teacherMood = .demonstrating
        case .feedback:
            teacherMood = (latestAssessment?.stars ?? 2) >= 3 ? .celebrating : .encouraging
        case .celebration:
            teacherMood = .celebrating
        case .unitPicker, .dialogue:
            teacherMood = .welcoming
        }
    }

    private func startEyeCareTimer() {
        eyeCareTimerTask?.cancel()
        eyeCareTimerTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                guard let self else { break }
                guard !self.eyeCareBreakRequired else { continue }
                self.elapsedActiveSeconds += 1
                if self.elapsedActiveSeconds >= self.eyeCareLimitSeconds {
                    self.eyeCareBreakRequired = true
                    self.cancelVisemeTimeline()
                    self.audioPlayer.stop()
                    if self.recorder.isRecording {
                        _ = self.recorder.stopRecording()
                    }
                    self.stopMouthTracking()
                    self.teacherMood = .resting
                }
            }
        }
    }

    // MARK: - Helpers

    private func validGatewayURL() -> URL? {
        let trimmed = backendBaseURLString.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed),
              let scheme = url.scheme?.lowercased(),
              (scheme == "https" || scheme == "http"),
              let host = url.host,
              !host.isEmpty else {
            return nil
        }
        return url
    }

    private func activeAssessor() -> any PronunciationAssessing {
        if useRemoteBackend,
           let url = validGatewayURL(),
           !BackendPronunciationClient.isPlaceholderGatewayURL(url) {
            return BackendPronunciationClient(baseURL: url, gatewayToken: gatewayToken)
        }
        return localAssessor
    }

    private func applyAssessmentResult(_ result: PronunciationAssessmentResponse) {
        latestAssessment = result
        totalStars += result.stars
        activeViseme = result.focusVisemeId
        stage = .feedback
        teacherMood = result.stars >= 3 ? .celebrating : .encouraging
        showMouthMagnifier = true
        isSlowMotionDemo = result.stars < 3
        speakTeacherPrompt(result.praiseEn, slowRate: false)
    }

    private func applyDialogueResponse(_ response: DialogueTurnResponse) {
        latestDialogueResponse = response
        totalStars += response.stars
        activeViseme = response.focusVisemeId
        teacherMood = response.stars >= 3 ? .celebrating : .encouraging
        playVisemeTimeline(response.visemeTimeline)
        speakTeacherPrompt(response.teacherReplyEn, slowRate: false)
    }

    private func cancelVisemeTimeline() {
        visemeTimelineTask?.cancel()
        visemeTimelineTask = nil
    }

    private func playVisemeTimeline(_ cues: [VisemeTimelineCue]) {
        cancelVisemeTimeline()
        guard !cues.isEmpty else { return }
        visemeTimelineTask = Task { [weak self] in
            guard let self else { return }
            self.isTeacherSpeaking = true
            var previousEndMs = 0
            for cue in cues {
                let waitMs = max(0, cue.startMs - previousEndMs)
                if waitMs > 0 {
                    try? await Task.sleep(for: .milliseconds(waitMs))
                }
                if Task.isCancelled { return }
                self.activeViseme = cue.visemeId
                try? await Task.sleep(for: .milliseconds(max(80, cue.durationMs)))
                if Task.isCancelled { return }
                previousEndMs = cue.startMs + cue.durationMs
            }
            if !Task.isCancelled, !self.audioPlayer.isPlaying {
                self.isTeacherSpeaking = false
            }
        }
    }

    public func playDialoguePrompt(_ script: DialogueTurnScript) {
        configureAudioPlayerGateway()
        cancelVisemeTimeline()
        audioPlayer.playDialoguePrompt(
            unitId: currentUnit.unitId,
            turnIndex: script.turnIndex,
            fallbackText: script.teacherPromptEn,
            focusViseme: script.targetVisemeId
        )
    }

    public func speakTeacherPrompt(_ text: String, slowRate: Bool) {
        audioPlayer.speakWithSystemTTS(text, slowRate: slowRate)
    }

    public func syncGatewaySettingsNow() {
        manifestSyncTask?.cancel()
        manifestSyncTask = nil
        configureAudioPlayerGateway()
        guard useRemoteBackend else { return }
        manifestSyncTask = Task { [weak self] in
            await self?.syncAudioPlayerGatewayAndManifest()
        }
    }

    private func scheduleAudioGatewayAndManifestSync() {
        manifestSyncTask?.cancel()
        guard useRemoteBackend else {
            manifestSyncTask = nil
            return
        }
        manifestSyncTask = Task { [weak self] in
            try? await Task.sleep(for: .milliseconds(350))
            guard !Task.isCancelled else { return }
            await self?.syncAudioPlayerGatewayAndManifest()
        }
    }

    private var canUseRemoteGateway: Bool {
        guard useRemoteBackend,
              let url = validGatewayURL(),
              !BackendPronunciationClient.isPlaceholderGatewayURL(url) else {
            return false
        }
        return true
    }

    private func configureAudioPlayerGateway() {
        let resolvedURL = validGatewayURL() ?? BackendPronunciationClient.defaultGatewayBaseURL
        audioPlayer.configureGateway(baseURL: resolvedURL, allowRemoteFetch: canUseRemoteGateway)
    }

    private func syncAudioPlayerGatewayAndManifest() async {
        configureAudioPlayerGateway()
        if canUseRemoteGateway {
            await audioPlayer.refreshManifestFromGateway()
        }
    }

    deinit {
        eyeCareTimerTask?.cancel()
        visemeTimelineTask?.cancel()
        manifestSyncTask?.cancel()
    }
}
