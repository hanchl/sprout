import SwiftUI

/// Simple adult multiplication parental gate protecting settings, backend URL,
/// and privacy controls from accidental taps by a 6-year-old child.
public struct ParentalGateView: View {
    @ObservedObject public var viewModel: LessonSessionViewModel
    @Environment(\.dismiss) private var dismiss

    @State private var factorA: Int = Int.random(in: 6...9)
    @State private var factorB: Int = Int.random(in: 4...9)
    @State private var enteredAnswer: String = ""
    @State private var isUnlocked: Bool = false
    @State private var gentleHint: String?

    public init(viewModel: LessonSessionViewModel) {
        self.viewModel = viewModel
    }

    public var body: some View {
        NavigationStack {
            Group {
                if isUnlocked {
                    parentSettingsForm
                } else {
                    multiplicationGate
                }
            }
            .navigationTitle(isUnlocked ? "家长设置与隐私保护" : "家长验证")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") {
                        if isUnlocked {
                            viewModel.syncGatewaySettingsNow()
                        }
                        dismiss()
                    }
                }
            }
            .onDisappear {
                if isUnlocked {
                    viewModel.syncGatewaySettingsNow()
                }
            }
        }
    }

    private var multiplicationGate: some View {
        VStack(spacing: 24) {
            Image(systemName: "lock.shield.fill")
                .font(.system(size: 48))
                .foregroundStyle(Color(red: 0.16, green: 0.56, blue: 0.48))

            Text("请家长回答下面这道乘法题以进入设置")
                .font(.title3.weight(.semibold))

            Text("\(factorA) × \(factorB) = ?")
                .font(.system(size: 44, weight: .bold, design: .rounded))
                .foregroundStyle(.primary)

            Text(enteredAnswer.isEmpty ? "请输入答案" : enteredAnswer)
                .font(.system(size: 32, weight: .bold, design: .rounded))
                .frame(width: 200, height: 56)
                .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 14))

            if let hint = gentleHint {
                Text(hint)
                    .font(.subheadline)
                    .foregroundStyle(.orange)
            }

            numberPad

            HStack(spacing: 16) {
                Button("换一题") {
                    regenerateQuestion()
                }
                .buttonStyle(.bordered)

                Button("确认进入") {
                    verifyAnswer()
                }
                .buttonStyle(.borderedProminent)
                .disabled(enteredAnswer.isEmpty)
            }
        }
        .padding(32)
    }

    private var numberPad: some View {
        let rows = [
            ["1", "2", "3"],
            ["4", "5", "6"],
            ["7", "8", "9"],
            ["清除", "0", "退格"],
        ]

        return VStack(spacing: 12) {
            ForEach(rows, id: \.self) { row in
                HStack(spacing: 12) {
                    ForEach(row, id: \.self) { key in
                        Button {
                            handleKey(key)
                        } label: {
                            Text(key)
                                .font(.title2.weight(.semibold))
                                .frame(width: 84, height: 52)
                                .background(Color(.tertiarySystemFill), in: RoundedRectangle(cornerRadius: 12))
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
    }

    private var parentSettingsForm: some View {
        Form {
            Section("儿童隐私安全承诺（COPPA / Apple Kids）") {
                Label("前置摄像头画面 100% 在本台 iPad 端侧处理，绝不上传或保存视频。", systemImage: "camera.viewfinder")
                Label("仅在孩子按住说话按钮时采集语音，绝不后台静默录音。", systemImage: "mic.fill")
                Label("当前口型追踪引擎：\(viewModel.activeTrackingMode.displayNameZh)", systemImage: "faceid")
            }

            Section("SG 中转网关配置（iPad 无翻墙安全架构）") {
                Toggle("启用 oci-main-sg HTTPS 中转网关", isOn: $viewModel.useRemoteBackend)
                TextField("SG 网关地址 (例如 https://sprout.your-domain.com)", text: $viewModel.backendBaseURLString)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                    .onSubmit {
                        viewModel.syncGatewaySettingsNow()
                    }
                SecureField("中转网关 Bearer Token（对应 SPROUT_GATEWAY_TOKEN，可选）", text: $viewModel.gatewayToken)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Text("iPad 不直连 Google/GCP 且不保存任何 GCP 密钥；所有云端请求均经 HTTPS 转发至 oci-main-sg 网关（配置自动加密持久化保存）。关闭或网络不可达时自动降级为零费用离线评测器。")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
            }

            Section("护眼守卫") {
                HStack {
                    Text("本次学习已用时")
                    Spacer()
                    Text("\(viewModel.elapsedActiveSeconds / 60) 分 \(viewModel.elapsedActiveSeconds % 60) 秒")
                        .foregroundStyle(.secondary)
                }
                Button("重置 10 分钟护眼计时器") {
                    viewModel.dismissEyeCareBreakAndReset()
                }
            }
        }
    }

    private func handleKey(_ key: String) {
        gentleHint = nil
        switch key {
        case "清除":
            enteredAnswer = ""
        case "退格":
            if !enteredAnswer.isEmpty { enteredAnswer.removeLast() }
        default:
            if enteredAnswer.count < 3 {
                enteredAnswer.append(key)
            }
        }
    }

    private func verifyAnswer() {
        if Int(enteredAnswer) == factorA * factorB {
            isUnlocked = true
            gentleHint = nil
        } else {
            gentleHint = "答案不对哦，已为您换了一道新题。"
            regenerateQuestion()
        }
    }

    private func regenerateQuestion() {
        factorA = Int.random(in: 6...9)
        factorB = Int.random(in: 4...9)
        enteredAnswer = ""
    }
}
