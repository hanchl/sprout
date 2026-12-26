import SwiftUI
#if canImport(UIKit)
import UIKit
#elseif canImport(AppKit)
import AppKit
#endif

/// Resolves offline garden cartoon PNG artwork packaged as folder resources
/// (`assets/teacher`, `assets/cards`) inside the iPad app bundle, returning `nil`
/// cleanly when invoked outside an app bundle so views fall back to vectors/emoji.
public enum SproutBundleArtwork {
    private enum CachedArtworkEntry {
        case loaded(Image)
        case missing
    }

    private static let cacheLock = NSLock()
    private static var artworkCache: [String: CachedArtworkEntry] = [:]

    public static func loadPNG(
        named resourceName: String,
        subdirectory: String? = nil,
        bundle: Bundle = .main
    ) -> Image? {
        let cacheKey = "\(bundle.bundlePath)|\(subdirectory ?? "")|\(resourceName)"
        cacheLock.lock()
        if let cached = artworkCache[cacheKey] {
            cacheLock.unlock()
            switch cached {
            case .loaded(let image):
                return image
            case .missing:
                return nil
            }
        }
        cacheLock.unlock()

        let candidateURLs: [URL?] = [
            subdirectory.flatMap { bundle.url(forResource: resourceName, withExtension: "png", subdirectory: $0) },
            subdirectory.flatMap { bundle.resourceURL?.appendingPathComponent("\($0)/\(resourceName).png") },
            bundle.url(forResource: resourceName, withExtension: "png"),
        ]

        var loadedImage: Image?
        for candidate in candidateURLs {
            guard let url = candidate, FileManager.default.fileExists(atPath: url.path) else {
                continue
            }
            #if canImport(UIKit)
            if let uiImage = UIImage(contentsOfFile: url.path) {
                loadedImage = Image(uiImage: uiImage)
                break
            }
            #elseif canImport(AppKit)
            if let nsImage = NSImage(contentsOf: url) {
                loadedImage = Image(nsImage: nsImage)
                break
            }
            #endif
        }

        cacheLock.lock()
        artworkCache[cacheKey] = loadedImage.map(CachedArtworkEntry.loaded) ?? .missing
        cacheLock.unlock()
        return loadedImage
    }

    public static func teacherImage(
        mood: TeacherMood,
        activeViseme: VisemeID,
        isSpeaking: Bool,
        isSlowMotionDemo: Bool,
        bundle: Bundle = .main
    ) -> Image? {
        switch mood {
        case .listening:
            if let img = loadPNG(named: "listening", subdirectory: "teacher/expressions", bundle: bundle) {
                return img
            }
        case .celebrating:
            if let img = loadPNG(named: "cheering", subdirectory: "teacher/expressions", bundle: bundle) {
                return img
            }
        case .demonstrating:
            if let visemeImg = teacherVisemeExpression(for: activeViseme, bundle: bundle) {
                return visemeImg
            }
        case .resting:
            if let idleImg = loadPNG(named: "idle", subdirectory: "teacher/expressions", bundle: bundle) {
                return idleImg
            }
        case .welcoming, .encouraging:
            if (isSpeaking || isSlowMotionDemo),
               let visemeImg = teacherVisemeExpression(for: activeViseme, bundle: bundle) {
                return visemeImg
            }
        }

        if let hero = loadPNG(named: "teacher_sunny_sprout", subdirectory: "teacher", bundle: bundle) {
            return hero
        }
        return loadPNG(named: "idle", subdirectory: "teacher/expressions", bundle: bundle)
    }

    public static func wordCardImage(wordId: String, bundle: Bundle = .main) -> Image? {
        loadPNG(named: wordId, subdirectory: "cards", bundle: bundle)
    }

    private static func teacherVisemeExpression(for viseme: VisemeID, bundle: Bundle) -> Image? {
        let name: String
        switch viseme {
        case .thTongue, .sZTeeth:
            name = "viseme_th"
        case .aeBigOpen, .lTipUp, .ooRoundLips, .rCurl, .shChFunnel:
            name = "viseme_ae"
        case .fVBite:
            name = "viseme_f"
        case .eeWideSmile:
            name = "cheering"
        case .mBPClosed:
            name = "idle"
        }
        return loadPNG(named: name, subdirectory: "teacher/expressions", bundle: bundle)
    }
}

/// Friendly cartoon virtual English teacher ("Miss Sprout" / 向日葵小芽老师)
/// preferring bundled sunny-garden artwork with smooth expression sync and
/// vector fallback, paired with a real-time Viseme Mouth Magnifier.
public struct VirtualTeacherView: View {
    public let activeViseme: VisemeID
    public let mood: TeacherMood
    public let isSpeaking: Bool
    public let showMouthMagnifier: Bool
    public let isSlowMotionDemo: Bool
    public let visemeSpec: PhonemeVisemeSpec?

    @State private var isBlinking = false
    @State private var swayToggle = false

    public init(
        activeViseme: VisemeID,
        mood: TeacherMood,
        isSpeaking: Bool,
        showMouthMagnifier: Bool,
        isSlowMotionDemo: Bool,
        visemeSpec: PhonemeVisemeSpec?
    ) {
        self.activeViseme = activeViseme
        self.mood = mood
        self.isSpeaking = isSpeaking
        self.showMouthMagnifier = showMouthMagnifier
        self.isSlowMotionDemo = isSlowMotionDemo
        self.visemeSpec = visemeSpec
    }

    public var body: some View {
        VStack(spacing: 16) {
            ZStack(alignment: .bottomTrailing) {
                avatarFace
                    .frame(width: 240, height: 240)

                if showMouthMagnifier {
                    MouthArticulationView(
                        viseme: activeViseme,
                        isSlowMotionDemo: isSlowMotionDemo,
                        spec: visemeSpec
                    )
                    .frame(width: 156, height: 156)
                    .offset(x: 24, y: 18)
                    .transition(.scale.combined(with: .opacity))
                }
            }
            .padding(.bottom, showMouthMagnifier ? 18 : 0)

            moodBadge
        }
        .onAppear {
            withAnimation(.easeInOut(duration: 2.8).repeatForever(autoreverses: true)) {
                swayToggle = true
            }
        }
        .task(id: resolvedTeacherArtwork == nil) {
            // Only drive 3.2s blink @State toggles when rendering the vector fallback avatar;
            // bundled PNG sprites do not consume `isBlinking`, avoiding redundant @MainActor body invalidations.
            guard resolvedTeacherArtwork == nil else {
                isBlinking = false
                return
            }
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(3.2))
                if Task.isCancelled { break }
                withAnimation(.easeInOut(duration: 0.12)) {
                    isBlinking = true
                }
                try? await Task.sleep(for: .milliseconds(150))
                if Task.isCancelled { break }
                withAnimation(.easeInOut(duration: 0.12)) {
                    isBlinking = false
                }
            }
        }
    }

    private var resolvedTeacherArtwork: Image? {
        SproutBundleArtwork.teacherImage(
            mood: mood,
            activeViseme: activeViseme,
            isSpeaking: isSpeaking,
            isSlowMotionDemo: isSlowMotionDemo
        )
    }

    @ViewBuilder
    private var avatarFace: some View {
        if let artwork = resolvedTeacherArtwork {
            ZStack {
                RoundedRectangle(cornerRadius: 30, style: .continuous)
                    .fill(
                        RadialGradient(
                            colors: [
                                Color.white,
                                Color(red: 0.95, green: 0.98, blue: 0.90),
                                Color(red: 0.89, green: 0.96, blue: 0.78),
                            ],
                            center: .center,
                            startRadius: 12,
                            endRadius: 150
                        )
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: 30, style: .continuous)
                            .stroke(Color(red: 0.21, green: 0.14, blue: 0.06), lineWidth: 4)
                    )
                    .shadow(color: .black.opacity(0.10), radius: 12, y: 6)

                artwork
                    .resizable()
                    .scaledToFit()
                    .padding(10)
                    .rotationEffect(.degrees(swayToggle ? 1.8 : -1.8), anchor: .bottom)
                    .offset(y: mood == .celebrating ? -5 : (swayToggle ? -2 : 1))
                    .scaleEffect(isSpeaking ? 1.03 : 1.0)
                    .animation(.easeInOut(duration: 0.24), value: mood)
                    .animation(.easeInOut(duration: 0.24), value: activeViseme)
            }
        } else {
            vectorFallbackFace
        }
    }

    private var vectorFallbackFace: some View {
        ZStack {
            // Soft sunny halo
            Circle()
                .fill(
                    LinearGradient(
                        colors: [Color(red: 1.0, green: 0.95, blue: 0.78), Color(red: 0.85, green: 0.97, blue: 0.90)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                )
                .shadow(color: .black.opacity(0.08), radius: 14, y: 6)

            // Sprout leaf hair ornament
            HStack(spacing: -6) {
                Ellipse()
                    .fill(Color(red: 0.34, green: 0.76, blue: 0.45))
                    .frame(width: 34, height: 20)
                    .rotationEffect(.degrees(-28))
                Ellipse()
                    .fill(Color(red: 0.45, green: 0.84, blue: 0.50))
                    .frame(width: 34, height: 20)
                    .rotationEffect(.degrees(28))
            }
            .offset(y: -108)

            // Warm hair back
            Circle()
                .fill(Color(red: 0.36, green: 0.24, blue: 0.18))
                .frame(width: 196, height: 196)
                .offset(y: -4)

            // Face circle
            Circle()
                .fill(Color(red: 1.0, green: 0.89, blue: 0.78))
                .frame(width: 168, height: 168)
                .offset(y: 6)

            // Bangs
            Capsule()
                .fill(Color(red: 0.36, green: 0.24, blue: 0.18))
                .frame(width: 148, height: 42)
                .offset(y: -66)

            // Eyes
            HStack(spacing: 48) {
                eyeView
                eyeView
            }
            .offset(y: -14)

            // Rosy cheeks
            HStack(spacing: 88) {
                Circle()
                    .fill(Color.pink.opacity(0.28))
                    .frame(width: 24, height: 16)
                Circle()
                    .fill(Color.pink.opacity(0.28))
                    .frame(width: 24, height: 16)
            }
            .offset(y: 12)

            // Embedded live mouth
            MouthShapeCanvas(
                viseme: activeViseme,
                articulationProgress: isSpeaking || isSlowMotionDemo ? 1.0 : 0.82
            )
            .frame(width: 82, height: 54)
            .offset(y: 40)
        }
    }

    private var eyeView: some View {
        ZStack {
            if mood == .celebrating || mood == .encouraging {
                // Happy crescent eyes
                Circle()
                    .trim(from: 0.55, to: 0.95)
                    .stroke(Color(red: 0.20, green: 0.16, blue: 0.15), style: StrokeStyle(lineWidth: 5, lineCap: .round))
                    .frame(width: 24, height: 24)
            } else if isBlinking || mood == .resting {
                Capsule()
                    .fill(Color(red: 0.20, green: 0.16, blue: 0.15))
                    .frame(width: 22, height: 4)
            } else {
                Circle()
                    .fill(Color(red: 0.18, green: 0.15, blue: 0.14))
                    .frame(width: 20, height: 20)
                Circle()
                    .fill(Color.white)
                    .frame(width: 7, height: 7)
                    .offset(x: -4, y: -4)
            }
        }
    }

    private var moodBadge: some View {
        HStack(spacing: 8) {
            Text(moodEmoji)
                .font(.title3)
            Text(moodTitle)
                .font(.headline)
                .foregroundStyle(Color(red: 0.18, green: 0.28, blue: 0.24))
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(Color.white.opacity(0.92), in: Capsule())
        .shadow(color: .black.opacity(0.06), radius: 6, y: 3)
    }

    private var moodEmoji: String {
        switch mood {
        case .welcoming: return "🌱"
        case .demonstrating: return "🔍"
        case .listening: return "👂"
        case .encouraging: return "💛"
        case .celebrating: return "🎉"
        case .resting: return "👀"
        }
    }

    private var moodTitle: String {
        switch mood {
        case .welcoming: return "小芽老师准备好了！"
        case .demonstrating: return "看我的小嘴巴慢动作"
        case .listening: return "我正在认真听你说…"
        case .encouraging: return "太勇敢啦，再来一次！"
        case .celebrating: return "超级棒！集满小星星！"
        case .resting: return "休息一下小眼睛吧"
        }
    }
}

/// Dedicated "Mouth Magnifier" (口型放大镜) showing enlarged lips, teeth, and tongue placement
/// with optional continuous slow-motion demonstration animation.
public struct MouthArticulationView: View {
    public let viseme: VisemeID
    public let isSlowMotionDemo: Bool
    public let spec: PhonemeVisemeSpec?

    public init(viseme: VisemeID, isSlowMotionDemo: Bool, spec: PhonemeVisemeSpec? = nil) {
        self.viseme = viseme
        self.isSlowMotionDemo = isSlowMotionDemo
        self.spec = spec
    }

    public var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30.0, paused: !isSlowMotionDemo)) { timeline in
            let progress: Double = {
                guard isSlowMotionDemo else { return 1.0 }
                let phase = timeline.date.timeIntervalSinceReferenceDate * 1.4
                // Smooth 0.25 -> 1.0 oscillation so 6yo children see resting-to-target articulation
                return 0.25 + 0.75 * (0.5 - 0.5 * cos(phase))
            }()

            ZStack {
                Circle()
                    .fill(Color(red: 1.0, green: 0.96, blue: 0.92))
                    .overlay(
                        Circle()
                            .stroke(Color(red: 0.22, green: 0.67, blue: 0.58), lineWidth: 6)
                    )
                    .shadow(color: .black.opacity(0.14), radius: 10, y: 5)

                VStack(spacing: 4) {
                    Text(spec?.ipa ?? viseme.rawValue)
                        .font(.caption.bold())
                        .foregroundStyle(Color(red: 0.16, green: 0.45, blue: 0.40))
                        .padding(.top, 8)

                    MouthShapeCanvas(viseme: viseme, articulationProgress: progress)
                        .frame(width: 112, height: 76)

                    Text(isSlowMotionDemo ? "慢放示范" : "口型放大镜")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.secondary)
                        .padding(.bottom, 8)
                }
            }
        }
    }
}

/// Vector SwiftUI Canvas rendering distinct lip width, vertical opening, teeth visibility,
/// lip funnel/pucker, and tongue placement for each of the 10 core Visemes.
public struct MouthShapeCanvas: View {
    public let viseme: VisemeID
    public let articulationProgress: Double

    public init(viseme: VisemeID, articulationProgress: Double = 1.0) {
        self.viseme = viseme
        self.articulationProgress = min(max(articulationProgress, 0.0), 1.0)
    }

    public var body: some View {
        Canvas { context, size in
            let p = articulationProgress
            let cx = size.width / 2
            let cy = size.height / 2
            let profile = geometryProfile(for: viseme, progress: p)

            let mouthW = size.width * profile.widthFactor
            let mouthH = size.height * profile.heightFactor
            let outerRect = CGRect(
                x: cx - mouthW / 2,
                y: cy - mouthH / 2,
                width: mouthW,
                height: mouthH
            )

            // 1. Dark mouth interior cavity
            if profile.heightFactor > 0.08 {
                let cavityPath = Path(roundedRect: outerRect, cornerRadius: profile.cornerRatio * min(mouthW, mouthH))
                context.fill(cavityPath, with: .color(Color(red: 0.42, green: 0.10, blue: 0.15)))

                // 2. Upper teeth
                if profile.showUpperTeeth {
                    let teethHeight = max(6, mouthH * 0.28)
                    let teethRect = CGRect(
                        x: outerRect.minX + mouthW * 0.14,
                        y: outerRect.minY + 1,
                        width: mouthW * 0.72,
                        height: teethHeight
                    )
                    let teethPath = Path(roundedRect: teethRect, cornerRadius: 4)
                    context.fill(teethPath, with: .color(.white))
                }

                // 3. Lower teeth (visible on smile / teeth-close sounds)
                if profile.showLowerTeeth {
                    let teethHeight = max(5, mouthH * 0.24)
                    let teethRect = CGRect(
                        x: outerRect.minX + mouthW * 0.16,
                        y: outerRect.maxY - teethHeight - 1,
                        width: mouthW * 0.68,
                        height: teethHeight
                    )
                    let teethPath = Path(roundedRect: teethRect, cornerRadius: 4)
                    context.fill(teethPath, with: .color(.white))
                }

                // 4. Tongue placement (critical for /θ/, /r/, /l/, /æ/)
                drawTongue(in: &context, outerRect: outerRect, profile: profile, progress: p)
            }

            // 5. Lips outline / closed-lip press / lower-lip tuck
            let lipColor = Color(red: 0.90, green: 0.36, blue: 0.42)
            if viseme == .mBPClosed && p > 0.55 {
                var closedLine = Path()
                closedLine.move(to: CGPoint(x: cx - mouthW * 0.48, y: cy))
                closedLine.addQuadCurve(
                    to: CGPoint(x: cx + mouthW * 0.48, y: cy),
                    control: CGPoint(x: cx, y: cy + 5)
                )
                context.stroke(closedLine, with: .color(lipColor), style: StrokeStyle(lineWidth: 8, lineCap: .round))
            } else {
                let lipPath = Path(roundedRect: outerRect, cornerRadius: profile.cornerRatio * min(mouthW, mouthH))
                context.stroke(lipPath, with: .color(lipColor), style: StrokeStyle(lineWidth: profile.lipThickness, lineCap: .round))
            }

            // 6. Special overlay: upper bunny teeth gently resting over lower lip for /f/ /v/
            if viseme == .fVBite && p > 0.3 {
                let teethRect = CGRect(
                    x: cx - mouthW * 0.26,
                    y: cy - 4,
                    width: mouthW * 0.52,
                    height: 11 * p
                )
                let bunnyTeeth = Path(roundedRect: teethRect, cornerRadius: 3)
                context.fill(bunnyTeeth, with: .color(.white))
                context.stroke(bunnyTeeth, with: .color(Color.gray.opacity(0.35)), lineWidth: 1)
            }
        }
    }

    private func drawTongue(
        in context: inout GraphicsContext,
        outerRect: CGRect,
        profile: MouthGeometryProfile,
        progress: Double
    ) {
        let tongueColor = Color(red: 0.97, green: 0.52, blue: 0.58)
        let cx = outerRect.midX

        switch profile.tongueStyle {
        case .betweenTeeth:
            // Protruding friendly pink tongue tip for /θ/
            let w = outerRect.width * 0.52
            let h = max(10, outerRect.height * 0.52 * progress)
            let rect = CGRect(x: cx - w / 2, y: outerRect.midY - h * 0.25, width: w, height: h)
            let path = Path(roundedRect: rect, cornerRadius: h / 2)
            context.fill(path, with: .color(tongueColor))
            context.stroke(path, with: .color(Color(red: 0.80, green: 0.30, blue: 0.38)), lineWidth: 1.5)

        case .curledBack:
            // Curled slide shape for /r/
            var path = Path()
            path.move(to: CGPoint(x: cx - outerRect.width * 0.25, y: outerRect.maxY - 4))
            path.addQuadCurve(
                to: CGPoint(x: cx + outerRect.width * 0.25, y: outerRect.maxY - 4),
                control: CGPoint(x: cx, y: outerRect.midY - outerRect.height * 0.25 * progress)
            )
            path.closeSubpath()
            context.fill(path, with: .color(tongueColor))

        case .tipUpBehindTeeth:
            // Rocket tongue tip touching upper alveolar ridge for /l/
            let w = outerRect.width * 0.36
            let h = outerRect.height * 0.55 * progress
            let rect = CGRect(x: cx - w / 2, y: outerRect.minY + 6, width: w, height: h)
            let path = Path(ellipseIn: rect)
            context.fill(path, with: .color(tongueColor))

        case .flatLow:
            let w = outerRect.width * 0.60
            let h = outerRect.height * 0.30
            let rect = CGRect(x: cx - w / 2, y: outerRect.maxY - h - 2, width: w, height: h)
            context.fill(Path(ellipseIn: rect), with: .color(tongueColor))

        case .hidden:
            break
        }
    }

    private enum TongueStyle {
        case hidden
        case flatLow
        case betweenTeeth
        case curledBack
        case tipUpBehindTeeth
    }

    private struct MouthGeometryProfile {
        let widthFactor: Double
        let heightFactor: Double
        let cornerRatio: Double
        let lipThickness: Double
        let showUpperTeeth: Bool
        let showLowerTeeth: Bool
        let tongueStyle: TongueStyle
    }

    private func geometryProfile(for viseme: VisemeID, progress p: Double) -> MouthGeometryProfile {
        func lerp(_ a: Double, _ b: Double) -> Double { a + (b - a) * p }

        switch viseme {
        case .thTongue:
            return MouthGeometryProfile(
                widthFactor: lerp(0.56, 0.64),
                heightFactor: lerp(0.20, 0.36),
                cornerRatio: 0.45,
                lipThickness: 5.5,
                showUpperTeeth: true,
                showLowerTeeth: false,
                tongueStyle: .betweenTeeth
            )
        case .fVBite:
            return MouthGeometryProfile(
                widthFactor: lerp(0.58, 0.68),
                heightFactor: lerp(0.18, 0.24),
                cornerRatio: 0.45,
                lipThickness: 6.0,
                showUpperTeeth: true,
                showLowerTeeth: false,
                tongueStyle: .hidden
            )
        case .aeBigOpen:
            return MouthGeometryProfile(
                widthFactor: lerp(0.56, 0.72),
                heightFactor: lerp(0.22, 0.76),
                cornerRatio: 0.42,
                lipThickness: 6.0,
                showUpperTeeth: true,
                showLowerTeeth: true,
                tongueStyle: .flatLow
            )
        case .eeWideSmile:
            return MouthGeometryProfile(
                widthFactor: lerp(0.58, 0.86),
                heightFactor: lerp(0.20, 0.28),
                cornerRatio: 0.48,
                lipThickness: 5.5,
                showUpperTeeth: true,
                showLowerTeeth: true,
                tongueStyle: .hidden
            )
        case .ooRoundLips:
            return MouthGeometryProfile(
                widthFactor: lerp(0.52, 0.34),
                heightFactor: lerp(0.24, 0.46),
                cornerRatio: 0.50,
                lipThickness: 7.5,
                showUpperTeeth: false,
                showLowerTeeth: false,
                tongueStyle: .hidden
            )
        case .rCurl:
            return MouthGeometryProfile(
                widthFactor: lerp(0.52, 0.44),
                heightFactor: lerp(0.22, 0.44),
                cornerRatio: 0.48,
                lipThickness: 7.0,
                showUpperTeeth: false,
                showLowerTeeth: false,
                tongueStyle: .curledBack
            )
        case .lTipUp:
            return MouthGeometryProfile(
                widthFactor: lerp(0.56, 0.64),
                heightFactor: lerp(0.22, 0.48),
                cornerRatio: 0.45,
                lipThickness: 5.5,
                showUpperTeeth: true,
                showLowerTeeth: false,
                tongueStyle: .tipUpBehindTeeth
            )
        case .sZTeeth:
            return MouthGeometryProfile(
                widthFactor: lerp(0.56, 0.74),
                heightFactor: lerp(0.18, 0.22),
                cornerRatio: 0.46,
                lipThickness: 5.5,
                showUpperTeeth: true,
                showLowerTeeth: true,
                tongueStyle: .hidden
            )
        case .mBPClosed:
            return MouthGeometryProfile(
                widthFactor: lerp(0.56, 0.64),
                heightFactor: lerp(0.18, 0.06),
                cornerRatio: 0.50,
                lipThickness: 7.0,
                showUpperTeeth: false,
                showLowerTeeth: false,
                tongueStyle: .hidden
            )
        case .shChFunnel:
            return MouthGeometryProfile(
                widthFactor: lerp(0.54, 0.46),
                heightFactor: lerp(0.22, 0.42),
                cornerRatio: 0.48,
                lipThickness: 7.5,
                showUpperTeeth: true,
                showLowerTeeth: false,
                tongueStyle: .hidden
            )
        }
    }
}
