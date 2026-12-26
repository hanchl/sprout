import Foundation
#if canImport(ARKit)
import ARKit
#endif
#if canImport(AVFoundation)
import AVFoundation
#endif
#if canImport(Vision)
import Vision
#endif
#if canImport(ImageIO)
import ImageIO
#endif
#if canImport(UIKit)
import UIKit
#endif

// MARK: - Pure Swift Mouth Geometry Rule Engine (100% Unit-Testable)

/// Evaluates an anonymized `MouthBlendShapeSample` against a target `PhonemeVisemeSpec`.
/// Has zero UIKit/ARKit/AVFoundation dependencies so it can be tested anywhere.
public struct MouthRuleEvaluator: Sendable {
    public init() {}

    public func evaluate(
        sample: MouthBlendShapeSample,
        target spec: PhonemeVisemeSpec
    ) -> MouthCoachingFeedback {
        guard !spec.blendshapeTargets.isEmpty else {
            return MouthCoachingFeedback(
                visemeId: spec.visemeId,
                matchScore: 0.85,
                stars: 3,
                isTargetAchieved: true,
                cueZh: spec.kidCueZh,
                cueEn: spec.kidCueEn
            )
        }

        let is2DFallback = (sample.trackingMode == .vision2DFallback)
        var totalWeight = 0.0
        var weightedScore = 0.0
        var usedFallbackRelaxation = false

        for (featureKey, range) in spec.blendshapeTargets {
            guard let observed = sample.value(for: featureKey) else { continue }

            // 2D Vision landmarks cannot reliably measure deep tongue protrusion or lower-lip tuck.
            // Gently reduce weight for those features on non-TrueDepth iPads to avoid discouraging 6yo kids.
            let weakIn2D = (featureKey == "tongueOut" || featureKey == "mouthRollLower")
            let effectiveWeight: Double
            let featureScore: Double

            if is2DFallback && weakIn2D {
                effectiveWeight = range.weight * 0.25
                featureScore = max(0.72, rangeMatchScore(observed: observed, min: range.min, max: range.max))
                usedFallbackRelaxation = true
            } else {
                effectiveWeight = range.weight
                featureScore = rangeMatchScore(observed: observed, min: range.min, max: range.max)
            }

            weightedScore += featureScore * effectiveWeight
            totalWeight += effectiveWeight
        }

        let finalScore = totalWeight > 0 ? min(max(weightedScore / totalWeight, 0.0), 1.0) : 0.75
        let stars: Int
        let achieved: Bool
        let cueZh: String
        let cueEn: String

        if finalScore >= 0.82 {
            stars = 3
            achieved = true
            cueZh = "太标准啦！\(spec.displayNameZh)做得像小老师一样！"
            cueEn = "Awesome mouth shape! \(spec.displayNameEn) looks great!"
        } else if finalScore >= 0.58 {
            stars = 2
            achieved = false
            cueZh = "很接近啦！试试：\(spec.kidCueZh)"
            cueEn = "So close! Try this: \(spec.kidCueEn)"
        } else {
            stars = 1
            achieved = false
            cueZh = "勇敢试试看！看放大镜：\(spec.kidCueZh)"
            cueEn = "Great try! Look at the magnifier: \(spec.kidCueEn)"
        }

        let note = usedFallbackRelaxation
            ? "当前设备使用 2D 口型模式，已为你柔和放宽舌尖检测，跟着放大镜慢动作一起做吧！"
            : nil

        return MouthCoachingFeedback(
            visemeId: spec.visemeId,
            matchScore: finalScore,
            stars: stars,
            isTargetAchieved: achieved,
            cueZh: cueZh,
            cueEn: cueEn,
            confidenceNote: note
        )
    }

    /// Computes a smooth 0...1 similarity score for an observed value against `[min, max]`.
    public func rangeMatchScore(observed: Double, min lower: Double, max upper: Double) -> Double {
        if observed >= lower && observed <= upper {
            return 1.0
        }
        let distance = observed < lower ? (lower - observed) : (observed - upper)
        // A 0.5 deviation drops smoothly toward 0 while keeping small misses gentle.
        return max(0.0, 1.0 - (distance / 0.55))
    }
}

// MARK: - On-Device Mouth Shape Analyzer Protocol

@MainActor
public protocol MouthShapeAnalyzer: AnyObject {
    var trackingMode: MouthTrackingMode { get }
    var onSample: (@MainActor (MouthBlendShapeSample) -> Void)? { get set }
    func start() throws
    func stop()
}

public enum MouthAnalyzerError: Error, LocalizedError {
    case unsupportedHardware
    case cameraUnavailable

    public var errorDescription: String? {
        switch self {
        case .unsupportedHardware:
            return "当前设备不支持此人脸追踪模式。"
        case .cameraUnavailable:
            return "无法访问前置摄像头，请在家长设置中检查权限。"
        }
    }
}

// MARK: - ARKit TrueDepth Primary Analyzer (52 BlendShapes, Strictly On-Device)

#if canImport(ARKit)
@MainActor
public final class ARKitFaceMouthAnalyzer: NSObject, MouthShapeAnalyzer {
    public let trackingMode: MouthTrackingMode = .arkitTrueDepth
    public var onSample: (@MainActor (MouthBlendShapeSample) -> Void)?

    private let session = ARSession()

    public static var isSupported: Bool {
        ARFaceTrackingConfiguration.isSupported
    }

    public override init() {
        super.init()
        session.delegate = self
    }

    public func start() throws {
        guard Self.isSupported else {
            throw MouthAnalyzerError.unsupportedHardware
        }
        let configuration = ARFaceTrackingConfiguration()
        configuration.isLightEstimationEnabled = false
        configuration.maximumNumberOfTrackedFaces = 1
        session.run(configuration, options: [.resetTracking, .removeExistingAnchors])
    }

    public func stop() {
        session.pause()
    }
}

extension ARKitFaceMouthAnalyzer: ARSessionDelegate {
    nonisolated public func session(_ session: ARSession, didUpdate anchors: [ARAnchor]) {
        guard let faceAnchor = anchors.compactMap({ $0 as? ARFaceAnchor }).first else { return }
        let shapes = faceAnchor.blendShapes

        func val(_ key: ARFaceAnchor.BlendShapeLocation) -> Double {
            shapes[key]?.doubleValue ?? 0.0
        }

        let smileAverage = (val(.mouthSmileLeft) + val(.mouthSmileRight)) / 2.0
        let sample = MouthBlendShapeSample(
            jawOpen: val(.jawOpen),
            tongueOut: val(.tongueOut),
            mouthPucker: val(.mouthPucker),
            mouthFunnel: val(.mouthFunnel),
            mouthSmile: smileAverage,
            mouthClose: val(.mouthClose),
            mouthRollLower: val(.mouthRollLower),
            trackingMode: .arkitTrueDepth,
            timestamp: Date().timeIntervalSinceReferenceDate
        )

        Task { @MainActor [weak self] in
            self?.onSample?(sample)
        }
    }
}
#endif

// MARK: - Vision 2D Landmark Fallback Analyzer (Non-TrueDepth iPads, Strictly On-Device)

#if canImport(AVFoundation) && canImport(Vision)
@MainActor
public final class VisionMouthAnalyzer: NSObject, MouthShapeAnalyzer {
    public let trackingMode: MouthTrackingMode = .vision2DFallback
    public var onSample: (@MainActor (MouthBlendShapeSample) -> Void)?

    private final class OrientationStateBox: @unchecked Sendable {
        private let lock = NSLock()
        private var orientation: CGImagePropertyOrientation = .downMirrored

        func get() -> CGImagePropertyOrientation {
            lock.lock()
            defer { lock.unlock() }
            return orientation
        }

        func set(_ newValue: CGImagePropertyOrientation) {
            lock.lock()
            orientation = newValue
            lock.unlock()
        }
    }

    private let captureSession = AVCaptureSession()
    private let videoQueue = DispatchQueue(label: "com.sprout.english.vision.mouth", qos: .userInitiated)
    private let orientationBox = OrientationStateBox()
    private var rotationCoordinator: AVCaptureDevice.RotationCoordinator?
    private var rotationObservation: NSKeyValueObservation?
    private var isConfigured = false

    public func start() throws {
        if !isConfigured {
            try configureCaptureSession()
            isConfigured = true
        }
        if let coordinator = rotationCoordinator {
            updateVisionOrientation(forRotationAngle: coordinator.videoRotationAngleForHorizonLevelCapture)
        } else {
            setVisionOrientation(fallbackInterfaceVisionOrientation())
        }
        let session = captureSession
        videoQueue.async {
            if !session.isRunning {
                session.startRunning()
            }
        }
    }

    public func stop() {
        let session = captureSession
        videoQueue.async {
            if session.isRunning {
                session.stopRunning()
            }
        }
    }

    private func configureCaptureSession() throws {
        captureSession.beginConfiguration()
        defer { captureSession.commitConfiguration() }
        captureSession.sessionPreset = .medium

        guard let camera = AVCaptureDevice.default(.builtInWideAngleCamera, for: .video, position: .front),
              let input = try? AVCaptureDeviceInput(device: camera),
              captureSession.canAddInput(input) else {
            throw MouthAnalyzerError.cameraUnavailable
        }
        captureSession.addInput(input)

        let output = AVCaptureVideoDataOutput()
        output.alwaysDiscardsLateVideoFrames = true
        output.setSampleBufferDelegate(self, queue: videoQueue)
        guard captureSession.canAddOutput(output) else {
            throw MouthAnalyzerError.cameraUnavailable
        }
        captureSession.addOutput(output)

        setVisionOrientation(fallbackInterfaceVisionOrientation())
        let coordinator = AVCaptureDevice.RotationCoordinator(device: camera, previewLayer: nil)
        self.rotationCoordinator = coordinator
        updateVisionOrientation(forRotationAngle: coordinator.videoRotationAngleForHorizonLevelCapture)
        self.rotationObservation = coordinator.observe(
            \.videoRotationAngleForHorizonLevelCapture,
            options: [.initial, .new]
        ) { [weak self] coord, _ in
            self?.updateVisionOrientation(forRotationAngle: coord.videoRotationAngleForHorizonLevelCapture)
        }
    }

    /// Maps `AVCaptureDevice.RotationCoordinator.videoRotationAngleForHorizonLevelCapture`
    /// (clockwise degrees needed to level the raw sensor buffer) to Vision's `CGImagePropertyOrientation`.
    nonisolated internal static func visionOrientation(
        forRotationAngle angle: CGFloat,
        isFrontMirrored: Bool = true
    ) -> CGImagePropertyOrientation {
        let normalized = ((Int(angle.rounded()) % 360) + 360) % 360
        switch normalized {
        case 0:
            return isFrontMirrored ? .upMirrored : .up
        case 90:
            return isFrontMirrored ? .leftMirrored : .right
        case 180:
            return isFrontMirrored ? .downMirrored : .down
        case 270:
            return isFrontMirrored ? .rightMirrored : .left
        default:
            return isFrontMirrored ? .downMirrored : .up
        }
    }

    nonisolated private func updateVisionOrientation(forRotationAngle angle: CGFloat) {
        orientationBox.set(Self.visionOrientation(forRotationAngle: angle, isFrontMirrored: true))
    }

    nonisolated private func setVisionOrientation(_ orientation: CGImagePropertyOrientation) {
        orientationBox.set(orientation)
    }

    nonisolated private func currentOrientationSnapshot() -> CGImagePropertyOrientation {
        orientationBox.get()
    }

    private func fallbackInterfaceVisionOrientation() -> CGImagePropertyOrientation {
        #if canImport(UIKit)
        let activeOrientation = UIApplication.shared.connectedScenes
            .compactMap { $0 as? UIWindowScene }
            .first { $0.activationState == .foregroundActive }?
            .interfaceOrientation
            ?? UIApplication.shared.connectedScenes
                .compactMap { $0 as? UIWindowScene }
                .first?
                .interfaceOrientation

        switch activeOrientation {
        case .landscapeLeft:
            // UIInterfaceOrientation.landscapeLeft == UIDeviceOrientation.landscapeRight
            return .upMirrored
        case .landscapeRight:
            // UIInterfaceOrientation.landscapeRight == UIDeviceOrientation.landscapeLeft
            return .downMirrored
        case .portrait:
            return .leftMirrored
        case .portraitUpsideDown:
            return .rightMirrored
        default:
            return .downMirrored
        }
        #else
        return .upMirrored
        #endif
    }

    /// Converts 2D normalized lip contour points into approximate blendshape coefficients.
    nonisolated internal static func estimateSample(
        outerLipPoints: [CGPoint],
        innerLipPoints: [CGPoint]
    ) -> MouthBlendShapeSample {
        guard outerLipPoints.count >= 4 else {
            return MouthBlendShapeSample(trackingMode: .vision2DFallback)
        }

        let xs = outerLipPoints.map(\.x)
        let ys = outerLipPoints.map(\.y)
        let outerWidth = max((xs.max() ?? 0) - (xs.min() ?? 0), 0.001)
        let outerHeight = max((ys.max() ?? 0) - (ys.min() ?? 0), 0.0)

        let innerHeight: CGFloat
        if innerLipPoints.count >= 4 {
            let iys = innerLipPoints.map(\.y)
            innerHeight = max((iys.max() ?? 0) - (iys.min() ?? 0), 0.0)
        } else {
            innerHeight = outerHeight * 0.5
        }

        let mar = Double(innerHeight / outerWidth)
        let jawOpen = min(max((mar - 0.06) / 0.50, 0.0), 1.0)
        let mouthClose = min(max(1.0 - (mar / 0.14), 0.0), 1.0)
        let mouthSmile = min(max((Double(outerWidth) - 0.28) / 0.24, 0.0), 1.0)
        let mouthPucker = min(max((0.34 - Double(outerWidth)) / 0.18, 0.0), 1.0)
        let mouthFunnel = min(max(mouthPucker * 0.7 + jawOpen * 0.3, 0.0), 1.0)

        return MouthBlendShapeSample(
            jawOpen: jawOpen,
            tongueOut: 0.0,
            mouthPucker: mouthPucker,
            mouthFunnel: mouthFunnel,
            mouthSmile: mouthSmile,
            mouthClose: mouthClose,
            mouthRollLower: 0.0,
            trackingMode: .vision2DFallback,
            timestamp: Date().timeIntervalSinceReferenceDate
        )
    }
}

extension VisionMouthAnalyzer: AVCaptureVideoDataOutputSampleBufferDelegate {
    nonisolated public func captureOutput(
        _ output: AVCaptureOutput,
        didOutput sampleBuffer: CMSampleBuffer,
        from connection: AVCaptureConnection
    ) {
        // Strictly on-device processing: buffer is discarded immediately after landmark extraction.
        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let orientation = currentOrientationSnapshot()
        let request = VNDetectFaceLandmarksRequest()
        let handler = VNImageRequestHandler(cvPixelBuffer: pixelBuffer, orientation: orientation, options: [:])
        try? handler.perform([request])

        guard let face = request.results?.first,
              let outerLips = face.landmarks?.outerLips?.normalizedPoints else {
            return
        }
        let innerLips = face.landmarks?.innerLips?.normalizedPoints ?? []
        let sample = Self.estimateSample(outerLipPoints: outerLips, innerLipPoints: innerLips)

        Task { @MainActor [weak self] in
            self?.onSample?(sample)
        }
    }
}
#endif

// MARK: - Analyzer Factory

public enum MouthAnalyzerFactory {
    @MainActor
    public static func makeBestAvailableAnalyzer() -> (any MouthShapeAnalyzer)? {
        #if canImport(ARKit)
        if ARKitFaceMouthAnalyzer.isSupported {
            return ARKitFaceMouthAnalyzer()
        }
        #endif

        #if canImport(AVFoundation) && canImport(Vision)
        return VisionMouthAnalyzer()
        #else
        return nil
        #endif
    }
}
