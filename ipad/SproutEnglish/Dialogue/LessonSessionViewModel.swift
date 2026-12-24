import Foundation
#if canImport(AVFoundation)
import AVFoundation
#endif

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
    @Published public var backendBaseURLString: String = BackendPronunciationClient.defaultGatewayBaseURL.absoluteString
    /// Optional Bearer token matching `SPROUT_GATEWAY_TOKEN` on the `oci-main-sg` relay gateway.
    @Published public var gatewayToken: String = ""
    @Published public var useRemoteBackend: Bool = true

    // Eye-care protection (10-minute gentle break reminder)
    @Published public var elapsedActiveSeconds: Int = 0
    @Published public var eyeCareBreakRequired: Bool = false
    public let eyeCareLimitSeconds: Int

    public let recorder = AudioRecorderService()
    public let audioPlayer = LessonAudioPlayer()
    private let mouthEvaluator = MouthRuleEvaluator()
    private let localAssessor: LocalPreviewAssessor
    private var mouthAnalyzer: (any MouthShapeAnalyzer)?

    private var eyeCareTimerTask: Task<Void, Never>?
    private var visemeTimelineTask: Task<Void, Never>?

    public init(
        unitsCatalog: CurriculumCatalog = CurriculumLoader.loadUnits(),
        visemeCatalog: PhonemeVisemeCatalog = CurriculumLoader.loadVisemes()
    ) {
        self.units = unitsCatalog.units
        self.visemeCatalog = visemeCatalog
        self.currentUnit = unitsCatalog.units.first ?? CurriculumLoader.fallbackCurriculumCatalog.units[0]
        self.eyeCareLimitSeconds = max(60, unitsCatalog.eyeCareBreakMinutes * 60)
        self.localAssessor = LocalPreviewAssessor(visemeCatalog: visemeCatalog)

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
        currentUnit = unit
        currentWordIndex = 0
        currentDialogueTurnIndex = 1
        latestAssessment = nil
        latestDialogueResponse = nil
        enterWordDemo()
    }

    public func enterWordDemo() {
        stage = .demo
        teacherMood = .demonstrating
        activeViseme = currentWord.primaryVisemeId
        showMouthMagnifier = true
        isSlowMotionDemo = true
        playCurrentWord(slow: true)
    }

    public func enterMouthPractice() {
        audioPlayer.stop()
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
        visemeTimelineTask?.cancel()
        audioPlayer.playWord(currentWord, slow: slow)
    }

    public func playCurrentExampleSentence() {
        configureAudioPlayerGateway()
        visemeTimelineTask?.cancel()
        audioPlayer.playSentence(for: currentWord)
    }

    public func startHoldToSpeak() {
        audioPlayer.stop()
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
        let wavData = recorder.stopRecording()
        isEvaluating = true
        defer { isEvaluating = false }

        let assessor = activeAssessor()
        let sampleToSend = activeTrackingMode == .simulated
            ? MouthBlendShapeSample.idealSample(for: currentWord.primaryVisemeId)
            : liveMouthSample

        do {
            let result = try await assessor.assessPronunciation(
                word: currentWord,
                audioWavData: wavData.isEmpty ? nil : wavData,
                recognizedTextHint: simulatedSpokenText,
                mouthSample: sampleToSend
            )
            applyAssessmentResult(result)
        } catch {
            // Automatic resilient fallback to offline evaluator so child never sees a technical error screen
            if let fallback = try? await localAssessor.assessPronunciation(
                word: currentWord,
                audioWavData: nil,
                recognizedTextHint: simulatedSpokenText ?? currentWord.word,
                mouthSample: sampleToSend
            ) {
                applyAssessmentResult(fallback)
            }
        }
    }

    public func advanceAfterFeedback() {
        stopMouthTracking()
        if currentWordIndex + 1 < currentUnit.words.count {
            currentWordIndex += 1
            enterWordDemo()
        } else {
            enterDialogueStage()
        }
    }

    public func enterDialogueStage() {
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
        audioPlayer.stop()
        stopMouthTracking()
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
        liveMouthSample = sample
        if let spec = visemeCatalog.spec(for: activeViseme) {
            liveMouthFeedback = mouthEvaluator.evaluate(sample: sample, target: spec)
        }
    }

    // MARK: - Eye-Care Timer (10-Minute Gentle Rest)

    public func dismissEyeCareBreakAndReset() {
        elapsedActiveSeconds = 0
        eyeCareBreakRequired = false
        teacherMood = .welcoming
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
                    self.teacherMood = .resting
                    self.stopMouthTracking()
                }
            }
        }
    }

    // MARK: - Helpers

    private func activeAssessor() -> any PronunciationAssessing {
        if useRemoteBackend, let url = URL(string: backendBaseURLString.trimmingCharacters(in: .whitespacesAndNewlines)) {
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

    private func playVisemeTimeline(_ cues: [VisemeTimelineCue]) {
        visemeTimelineTask?.cancel()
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
                if Task.isCancelled { break }
                self.activeViseme = cue.visemeId
                try? await Task.sleep(for: .milliseconds(max(80, cue.durationMs)))
                previousEndMs = cue.startMs + cue.durationMs
            }
            self.isTeacherSpeaking = false
        }
    }

    public func playDialoguePrompt(_ script: DialogueTurnScript) {
        configureAudioPlayerGateway()
        visemeTimelineTask?.cancel()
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

    private func configureAudioPlayerGateway() {
        let trimmed = backendBaseURLString.trimmingCharacters(in: .whitespacesAndNewlines)
        if let url = URL(string: trimmed) {
            audioPlayer.configureGateway(baseURL: url)
        }
    }

    private func syncAudioPlayerGatewayAndManifest() async {
        configureAudioPlayerGateway()
        if useRemoteBackend {
            await audioPlayer.refreshManifestFromGateway()
        }
    }

    deinit {
        eyeCareTimerTask?.cancel()
        visemeTimelineTask?.cancel()
    }
}
