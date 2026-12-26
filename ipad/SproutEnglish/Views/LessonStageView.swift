import SwiftUI

/// Landscape-first, zero-reading-dependency iPad learning stage for 6-year-olds.
/// Left column: Virtual Teacher + Mouth Magnifier + live mouth coaching cue.
/// Right column: Giant friendly stage cards for Demo, Hold-to-Speak, Positive Star Feedback, and Dialogue.
public struct LessonStageView: View {
    @ObservedObject public var viewModel: LessonSessionViewModel
    @State private var showParentalGate = false

    public init(viewModel: LessonSessionViewModel) {
        self.viewModel = viewModel
    }

    public var body: some View {
        ZStack {
            LinearGradient(
                colors: [
                    Color(red: 0.96, green: 0.99, blue: 0.96),
                    Color(red: 1.0, green: 0.97, blue: 0.90),
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            .ignoresSafeArea()

            VStack(spacing: 16) {
                topBar

                HStack(spacing: 24) {
                    leftTeacherColumn
                        .frame(maxWidth: 380)

                    rightInteractionColumn
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
                .padding(.horizontal, 24)
                .padding(.bottom, 20)
            }

            if viewModel.eyeCareBreakRequired {
                eyeCareOverlay
            }
        }
        .sheet(isPresented: $showParentalGate) {
            ParentalGateView(viewModel: viewModel)
        }
    }

    // MARK: - Top Navigation Bar

    private var topBar: some View {
        HStack(spacing: 16) {
            Button {
                viewModel.returnToUnitPicker()
            } label: {
                HStack(spacing: 10) {
                    Text("🌱")
                        .font(.title2)
                    Text("Sprout 小芽英语")
                        .font(.title3.bold())
                        .foregroundStyle(Color(red: 0.14, green: 0.34, blue: 0.28))
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 10)
                .background(.white.opacity(0.92), in: Capsule())
            }
            .buttonStyle(.plain)

            Spacer()

            // Star treasure counter
            HStack(spacing: 8) {
                Image(systemName: "star.fill")
                    .foregroundStyle(.yellow)
                    .font(.title2)
                Text("\(viewModel.totalStars)")
                    .font(.title2.bold())
                    .foregroundStyle(Color(red: 0.38, green: 0.24, blue: 0.04))
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 8)
            .background(Color(red: 1.0, green: 0.95, blue: 0.78), in: Capsule())

            // Eye-care friendly indicator
            HStack(spacing: 6) {
                Image(systemName: "eye.fill")
                    .foregroundStyle(Color(red: 0.18, green: 0.62, blue: 0.52))
                Text("护眼 \(viewModel.eyeCareRemainingMinutes)m")
                    .font(.subheadline.weight(.semibold))
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
            .background(.white.opacity(0.85), in: Capsule())

            // Parental Gate Lock Button
            Button {
                showParentalGate = true
            } label: {
                Label("家长", systemImage: "lock.fill")
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(.white.opacity(0.85), in: Capsule())
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 24)
        .padding(.top, 14)
    }

    // MARK: - Left Column: Virtual Teacher & Mouth Magnifier

    private var leftTeacherColumn: some View {
        VStack(spacing: 18) {
            Spacer(minLength: 4)

            VirtualTeacherView(
                activeViseme: viewModel.activeViseme,
                mood: viewModel.teacherMood,
                isSpeaking: viewModel.isTeacherSpeaking,
                showMouthMagnifier: viewModel.showMouthMagnifier,
                isSlowMotionDemo: viewModel.isSlowMotionDemo,
                visemeSpec: viewModel.currentVisemeSpec
            )

            if let spec = viewModel.currentVisemeSpec, viewModel.showMouthMagnifier {
                VStack(spacing: 6) {
                    Text("\(spec.ipa) · \(spec.displayNameZh)")
                        .font(.headline)
                        .foregroundStyle(Color(red: 0.14, green: 0.42, blue: 0.36))
                    Text(spec.kidCueZh)
                        .font(.body.weight(.semibold))
                        .multilineTextAlignment(.center)
                    Text(spec.kidCueEn)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                }
                .padding(16)
                .frame(maxWidth: .infinity)
                .background(.white.opacity(0.94), in: RoundedRectangle(cornerRadius: 20))
                .shadow(color: .black.opacity(0.05), radius: 8, y: 4)
            }

            if let live = viewModel.liveMouthFeedback, viewModel.stage == .mouthPractice {
                HStack(spacing: 10) {
                    Text(String(repeating: "⭐️", count: live.stars))
                    Text(live.cueZh)
                        .font(.subheadline.weight(.medium))
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(Color(red: 0.89, green: 0.98, blue: 0.93), in: Capsule())
            }

            Spacer(minLength: 4)
        }
        .padding(20)
        .background(.white.opacity(0.55), in: RoundedRectangle(cornerRadius: 32))
    }

    // MARK: - Right Column: Stage Content

    @ViewBuilder
    private var rightInteractionColumn: some View {
        switch viewModel.stage {
        case .unitPicker:
            unitPickerStage
        case .demo:
            wordDemoStage
        case .mouthPractice:
            mouthPracticeStage
        case .feedback:
            positiveFeedbackStage
        case .dialogue:
            dialogueStage
        case .celebration:
            celebrationStage
        }
    }

    private var unitPickerStage: some View {
        VStack(alignment: .leading, spacing: 20) {
            Text("选一个今天想玩的小世界吧！")
                .font(.largeTitle.bold())
                .foregroundStyle(Color(red: 0.14, green: 0.28, blue: 0.24))

            ForEach(viewModel.units) { unit in
                Button {
                    viewModel.selectUnit(unit)
                } label: {
                    HStack(spacing: 20) {
                        Text(unit.iconEmoji)
                            .font(.system(size: 56))
                            .frame(width: 84, height: 84)
                            .background(Color(red: 1.0, green: 0.96, blue: 0.84), in: RoundedRectangle(cornerRadius: 22))

                        VStack(alignment: .leading, spacing: 6) {
                            Text("Unit \(unit.unitNumber) · \(unit.titleEn)")
                                .font(.title2.bold())
                                .foregroundStyle(.primary)
                            Text(unit.titleZh)
                                .font(.headline)
                                .foregroundStyle(Color(red: 0.18, green: 0.54, blue: 0.46))
                            Text(unit.summaryZh)
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }

                        Spacer()

                        Image(systemName: "play.circle.fill")
                            .font(.system(size: 46))
                            .foregroundStyle(Color(red: 0.22, green: 0.67, blue: 0.56))
                    }
                    .padding(20)
                    .background(.white, in: RoundedRectangle(cornerRadius: 28))
                    .shadow(color: .black.opacity(0.06), radius: 10, y: 5)
                }
                .buttonStyle(.plain)
            }
            Spacer()
        }
        .padding(24)
    }

    @ViewBuilder
    private func wordCardArtwork(for word: WordItem, size: CGFloat) -> some View {
        if let cardImage = SproutBundleArtwork.wordCardImage(wordId: word.wordId) {
            cardImage
                .resizable()
                .scaledToFill()
                .frame(width: size, height: size)
                .clipShape(RoundedRectangle(cornerRadius: size * 0.18, style: .continuous))
                .padding(6)
                .background(
                    LinearGradient(
                        colors: [
                            Color(red: 0.88, green: 0.63, blue: 0.33),
                            Color(red: 0.70, green: 0.43, blue: 0.16),
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    ),
                    in: RoundedRectangle(cornerRadius: size * 0.22, style: .continuous)
                )
                .overlay(
                    RoundedRectangle(cornerRadius: size * 0.22, style: .continuous)
                        .stroke(Color(red: 0.21, green: 0.14, blue: 0.06), lineWidth: 3.5)
                )
                .shadow(color: .black.opacity(0.14), radius: 8, y: 4)
        } else {
            Text(word.emoji)
                .font(.system(size: size * 0.62))
                .frame(width: size, height: size)
                .background(
                    Color(red: 1.0, green: 0.96, blue: 0.80),
                    in: RoundedRectangle(cornerRadius: size * 0.22, style: .continuous)
                )
        }
    }

    private var wordDemoStage: some View {
        let word = viewModel.currentWord
        return VStack(spacing: 22) {
            Text("第 \(viewModel.currentWordIndex + 1) / \(viewModel.currentUnit.words.count) 个单词 · 听示范看口型")
                .font(.headline)
                .foregroundStyle(.secondary)

            wordCardArtwork(for: word, size: 156)

            Text(word.word)
                .font(.system(size: 56, weight: .heavy, design: .rounded))
                .foregroundStyle(Color(red: 0.14, green: 0.28, blue: 0.24))

            HStack(spacing: 10) {
                ForEach(word.phonicsChunks, id: \.self) { chunk in
                    Text(chunk)
                        .font(.title2.bold())
                        .padding(.horizontal, 16)
                        .padding(.vertical, 8)
                        .background(Color(red: 1.0, green: 0.93, blue: 0.72), in: Capsule())
                }
            }

            Text("\(word.ipa)  ·  \(word.zhMeaning)")
                .font(.title3.weight(.semibold))
                .foregroundStyle(.secondary)

            HStack(spacing: 20) {
                Button {
                    viewModel.toggleSlowMotionDemo()
                } label: {
                    Label(viewModel.isSlowMotionDemo ? "正在慢放口型" : "慢放口型示范", systemImage: "speaker.wave.3.fill")
                        .font(.title3.bold())
                        .frame(minWidth: 210, minHeight: 68)
                }
                .buttonStyle(.bordered)
                .tint(.orange)

                Button {
                    viewModel.enterMouthPractice()
                } label: {
                    Label("我来跟着读！", systemImage: "mic.fill")
                        .font(.title3.bold())
                        .frame(minWidth: 220, minHeight: 68)
                }
                .buttonStyle(.borderedProminent)
                .tint(Color(red: 0.18, green: 0.65, blue: 0.54))
            }
        }
        .padding(28)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.white, in: RoundedRectangle(cornerRadius: 32))
        .shadow(color: .black.opacity(0.06), radius: 12, y: 6)
    }

    private var mouthPracticeStage: some View {
        let word = viewModel.currentWord
        return VStack(spacing: 22) {
            Text("看着左边的放大镜，大声说出这个词！")
                .font(.title3.bold())
                .foregroundStyle(Color(red: 0.16, green: 0.45, blue: 0.38))

            HStack(spacing: 16) {
                wordCardArtwork(for: word, size: 92)
                VStack(alignment: .leading) {
                    Text(word.word)
                        .font(.system(size: 46, weight: .heavy, design: .rounded))
                    Text(word.ipa)
                        .font(.title3)
                        .foregroundStyle(.secondary)
                }
            }

            // Giant Tap-to-Speak button with live volume pulse
            Button {
                if viewModel.recorder.isRecording {
                    Task { await viewModel.finishHoldToSpeak() }
                } else {
                    viewModel.startHoldToSpeak()
                }
            } label: {
                ZStack {
                    Circle()
                        .fill(
                            viewModel.recorder.isRecording
                                ? Color.orange.opacity(0.22 + viewModel.recorder.normalizedLevel * 0.35)
                                : Color(red: 0.18, green: 0.65, blue: 0.54).opacity(0.16)
                        )
                        .frame(width: 172, height: 172)

                    Circle()
                        .fill(viewModel.recorder.isRecording ? Color.orange : Color(red: 0.18, green: 0.65, blue: 0.54))
                        .frame(width: 132, height: 132)

                    VStack(spacing: 6) {
                        Image(systemName: viewModel.recorder.isRecording ? "stop.fill" : "mic.fill")
                            .font(.system(size: 42))
                        Text(viewModel.recorder.isRecording ? "说完点这里" : "点我开始说")
                            .font(.headline)
                    }
                    .foregroundStyle(.white)
                }
            }
            .buttonStyle(.plain)
            .disabled(viewModel.isEvaluating)

            if viewModel.isEvaluating {
                ProgressView("小芽老师正在仔细听你的发音…")
                    .font(.headline)
            } else {
                Text("端侧隐私保护：摄像头仅在本地引导口型，绝不上传")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }
        }
        .padding(28)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.white, in: RoundedRectangle(cornerRadius: 32))
        .shadow(color: .black.opacity(0.06), radius: 12, y: 6)
    }

    private var positiveFeedbackStage: some View {
        let result = viewModel.latestAssessment
        let stars = max(1, min(3, result?.stars ?? 2))

        return VStack(spacing: 20) {
            HStack(spacing: 14) {
                ForEach(1...3, id: \.self) { index in
                    Image(systemName: index <= stars ? "star.fill" : "star")
                        .font(.system(size: 58))
                        .foregroundStyle(index <= stars ? .yellow : Color.gray.opacity(0.25))
                }
            }

            Text(result?.praiseZh ?? "太棒啦！勇敢开口就是小冠军！")
                .font(.title2.bold())
                .multilineTextAlignment(.center)

            Text(result?.praiseEn ?? "Awesome try!")
                .font(.headline)
                .foregroundStyle(.secondary)

            if let tipZh = result?.mouthTipZh {
                VStack(spacing: 6) {
                    Text("小嘴巴魔法秘籍")
                        .font(.caption.bold())
                        .foregroundStyle(Color(red: 0.16, green: 0.52, blue: 0.44))
                    Text(tipZh)
                        .font(.title3.weight(.semibold))
                        .multilineTextAlignment(.center)
                }
                .padding(16)
                .frame(maxWidth: .infinity)
                .background(Color(red: 0.92, green: 0.98, blue: 0.95), in: RoundedRectangle(cornerRadius: 20))
            }

            HStack(spacing: 18) {
                Button {
                    viewModel.enterMouthPractice()
                } label: {
                    Label("再试一次拿 3 星", systemImage: "arrow.counterclockwise")
                        .font(.title3.bold())
                        .frame(minWidth: 210, minHeight: 64)
                }
                .buttonStyle(.bordered)

                Button {
                    viewModel.advanceAfterFeedback()
                } label: {
                    Label("下一个！", systemImage: "arrow.right.circle.fill")
                        .font(.title3.bold())
                        .frame(minWidth: 210, minHeight: 64)
                }
                .buttonStyle(.borderedProminent)
                .tint(Color(red: 0.18, green: 0.65, blue: 0.54))
            }
        }
        .padding(28)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.white, in: RoundedRectangle(cornerRadius: 32))
        .shadow(color: .black.opacity(0.06), radius: 12, y: 6)
    }

    private var dialogueStage: some View {
        let script = viewModel.currentDialogueScript
        return VStack(spacing: 20) {
            Text("情景微对话 · 第 \(viewModel.currentDialogueTurnIndex) / \(viewModel.currentUnit.dialogueTurns.count) 轮")
                .font(.headline)
                .foregroundStyle(Color(red: 0.18, green: 0.54, blue: 0.46))

            if let script {
                VStack(spacing: 8) {
                    Text(script.teacherPromptEn)
                        .font(.title2.bold())
                        .multilineTextAlignment(.center)
                    Text(script.teacherPromptZh)
                        .font(.body)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                }
                .padding(18)
                .frame(maxWidth: .infinity)
                .background(Color(red: 1.0, green: 0.96, blue: 0.85), in: RoundedRectangle(cornerRadius: 22))

                if let reply = viewModel.latestDialogueResponse {
                    VStack(spacing: 10) {
                        Text(String(repeating: "⭐️", count: reply.stars))
                            .font(.largeTitle)
                        Text(reply.teacherReplyEn)
                            .font(.title3.bold())
                            .multilineTextAlignment(.center)
                        Text(reply.teacherReplyZh)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        Button {
                            viewModel.advanceDialogueTurn()
                        } label: {
                            Label(reply.isUnitComplete ? "领取本课奖杯！" : "继续下一轮", systemImage: "sparkles")
                                .font(.title3.bold())
                                .frame(minWidth: 220, minHeight: 64)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(Color(red: 0.18, green: 0.65, blue: 0.54))
                    }
                } else {
                    Text("点一张回复卡片大声跟读回应老师：")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.secondary)

                    HStack(spacing: 16) {
                        ForEach(script.sampleChildReplies, id: \.self) { sample in
                            Button {
                                Task { await viewModel.submitDialogueReply(sample) }
                            } label: {
                                Text("💬 \(sample)")
                                    .font(.title3.bold())
                                    .padding(.horizontal, 22)
                                    .frame(minHeight: 68)
                                    .background(Color(red: 0.88, green: 0.97, blue: 0.94), in: RoundedRectangle(cornerRadius: 22))
                                    .opacity(viewModel.isEvaluating ? 0.55 : 1.0)
                            }
                            .buttonStyle(.plain)
                            .disabled(viewModel.isEvaluating)
                        }
                    }

                    if viewModel.isEvaluating {
                        ProgressView("小芽老师正在认真听你的回答…")
                            .font(.headline)
                    }
                }
            }
            Spacer(minLength: 4)
        }
        .padding(28)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.white, in: RoundedRectangle(cornerRadius: 32))
        .shadow(color: .black.opacity(0.06), radius: 12, y: 6)
    }

    private var celebrationStage: some View {
        VStack(spacing: 22) {
            Text("🏆🎉⭐️")
                .font(.system(size: 72))

            Text("太厉害啦！你完成了「\(viewModel.currentUnit.titleZh)」！")
                .font(.largeTitle.bold())
                .multilineTextAlignment(.center)

            Text("累计收获 \(viewModel.totalStars) 颗闪亮小星星！")
                .font(.title2.weight(.semibold))
                .foregroundStyle(.orange)

            Button {
                viewModel.returnToUnitPicker()
            } label: {
                Label("再去玩下一个单元", systemImage: "house.fill")
                    .font(.title3.bold())
                    .frame(minWidth: 260, minHeight: 70)
            }
            .buttonStyle(.borderedProminent)
            .tint(Color(red: 0.18, green: 0.65, blue: 0.54))
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.white, in: RoundedRectangle(cornerRadius: 32))
        .shadow(color: .black.opacity(0.06), radius: 12, y: 6)
    }

    // MARK: - 10-Minute Eye-Care Guard Modal

    private var eyeCareOverlay: some View {
        ZStack {
            Color.black.opacity(0.45).ignoresSafeArea()
            VStack(spacing: 20) {
                Text("👀🌿✨")
                    .font(.system(size: 64))
                Text("小眼睛休息时间到啦！")
                    .font(.largeTitle.bold())
                Text("你已经认真学习了 10 分钟，真是超级棒！\n现在看看窗外远处的绿树，眨眨眼睛喝口水吧。")
                    .font(.title3)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(.secondary)
                Button {
                    viewModel.dismissEyeCareBreakAndReset()
                } label: {
                    Text("我休息好啦，继续玩！")
                        .font(.title3.bold())
                        .frame(minWidth: 260, minHeight: 68)
                }
                .buttonStyle(.borderedProminent)
                .tint(Color(red: 0.18, green: 0.65, blue: 0.54))
            }
            .padding(36)
            .frame(maxWidth: 520)
            .background(.white, in: RoundedRectangle(cornerRadius: 32))
            .shadow(radius: 20)
        }
    }
}
