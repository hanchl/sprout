import Foundation
#if canImport(AVFoundation)
import AVFoundation
#endif

/// Captures microphone audio strictly while the child holds/taps the speak button,
/// converts audio to 16 kHz 16-bit mono PCM WAV in memory (never writes raw child audio to disk),
/// and exposes real-time normalized volume level + lightweight energy VAD.
@MainActor
public final class AudioRecorderService: ObservableObject {
    @Published public private(set) var isRecording: Bool = false
    @Published public private(set) var normalizedLevel: Double = 0.0
    @Published public private(set) var isSpeechDetected: Bool = false

    private let targetSampleRate: Double = 16_000
    private let vadEnergyThreshold: Float = 0.018

    #if canImport(AVFoundation)
    private let audioEngine = AVAudioEngine()
    private let bufferLock = NSLock()
    private var pcmChunks: [Data] = []
    #endif

    public init() {}

    public func startRecording() throws {
        guard !isRecording else { return }

        #if canImport(AVFoundation)
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .measurement, options: [.defaultToSpeaker, .allowBluetooth])
        try session.setActive(true)

        // Reset AVAudioEngine after switching AVAudioSession categories (e.g. .playback -> .playAndRecord
        // or Bluetooth HFP route changes) so the input node refreshes its hardware sample rate.
        audioEngine.stop()
        audioEngine.reset()

        bufferLock.lock()
        pcmChunks.removeAll(keepingCapacity: true)
        bufferLock.unlock()

        let inputNode = audioEngine.inputNode
        inputNode.removeTap(onBus: 0)

        let hwFormat = inputNode.inputFormat(forBus: 0)
        guard hwFormat.sampleRate > 0, hwFormat.channelCount > 0 else {
            throw AudioRecorderError.inputUnavailable
        }
        guard let outputFormat = AVAudioFormat(
            commonFormat: .pcmFormatInt16,
            sampleRate: targetSampleRate,
            channels: 1,
            interleaved: true
        ) else {
            throw AudioRecorderError.formatCreationFailed
        }

        let converterBox = TapConverterBox(outputFormat: outputFormat)

        // Pass `format: nil` so AVAudioEngine uses the live bus hardware format without throwing
        // NSInvalidArgumentException (`format.sampleRate == hwFormat.sampleRate`) on route changes.
        inputNode.installTap(onBus: 0, bufferSize: 1024, format: nil) { [weak self] buffer, _ in
            guard let self else { return }

            let rms = Self.computeRMS(buffer: buffer)
            let normalized = min(max(Double(rms * 8.0), 0.0), 1.0)
            let speechNow = rms >= self.vadEnergyThreshold

            if let converter = converterBox.converter(for: buffer.format),
               let converted = Self.convertBuffer(buffer, using: converter, targetFormat: outputFormat),
               let channelData = converted.int16ChannelData {
                let byteCount = Int(converted.frameLength) * MemoryLayout<Int16>.size
                let chunk = Data(bytes: channelData[0], count: byteCount)
                self.bufferLock.lock()
                self.pcmChunks.append(chunk)
                self.bufferLock.unlock()
            }

            Task { @MainActor [weak self] in
                guard let self, self.isRecording else { return }
                self.normalizedLevel = normalized
                self.isSpeechDetected = speechNow
            }
        }

        audioEngine.prepare()
        try audioEngine.start()
        isRecording = true
        #else
        isRecording = true
        #endif
    }

    /// Stops recording and returns an in-memory 16kHz Mono 16-bit WAV payload.
    public func stopRecording() -> Data {
        guard isRecording else { return Data() }
        isRecording = false
        normalizedLevel = 0.0
        isSpeechDetected = false

        #if canImport(AVFoundation)
        audioEngine.inputNode.removeTap(onBus: 0)
        audioEngine.stop()
        audioEngine.reset()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)

        bufferLock.lock()
        let rawPCM = pcmChunks.reduce(into: Data()) { $0.append($1) }
        pcmChunks.removeAll()
        bufferLock.unlock()

        return Self.wrapAsWav(pcmData: rawPCM, sampleRate: Int(targetSampleRate), channels: 1, bitsPerSample: 16)
        #else
        return Data()
        #endif
    }

    #if canImport(AVFoundation)
    private final class TapConverterBox: @unchecked Sendable {
        private let lock = NSLock()
        private let outputFormat: AVAudioFormat
        private var cachedInputFormat: AVAudioFormat?
        private var cachedConverter: AVAudioConverter?

        init(outputFormat: AVAudioFormat) {
            self.outputFormat = outputFormat
        }

        func converter(for inputFormat: AVAudioFormat) -> AVAudioConverter? {
            lock.lock()
            defer { lock.unlock() }
            if let existing = cachedConverter, cachedInputFormat == inputFormat {
                return existing
            }
            let created = AVAudioConverter(from: inputFormat, to: outputFormat)
            cachedInputFormat = inputFormat
            cachedConverter = created
            return created
        }
    }

    nonisolated internal static func computeRMS(buffer: AVAudioPCMBuffer) -> Float {
        let frameCount = Int(buffer.frameLength)
        guard frameCount > 0 else { return 0 }
        let step = max(1, buffer.stride)

        if let floatData = buffer.floatChannelData?[0] {
            var sumSquares: Float = 0
            for i in 0..<frameCount {
                let sample = floatData[i * step]
                sumSquares += sample * sample
            }
            return sqrt(sumSquares / Float(frameCount))
        }

        if let int16Data = buffer.int16ChannelData?[0] {
            var sumSquares: Float = 0
            let scale: Float = 1.0 / 32768.0
            for i in 0..<frameCount {
                let sample = Float(int16Data[i * step]) * scale
                sumSquares += sample * sample
            }
            return sqrt(sumSquares / Float(frameCount))
        }

        if let int32Data = buffer.int32ChannelData?[0] {
            var sumSquares: Float = 0
            let scale: Float = 1.0 / 2_147_483_648.0
            for i in 0..<frameCount {
                let sample = Float(int32Data[i * step]) * scale
                sumSquares += sample * sample
            }
            return sqrt(sumSquares / Float(frameCount))
        }

        return 0
    }

    nonisolated private static func convertBuffer(
        _ buffer: AVAudioPCMBuffer,
        using converter: AVAudioConverter,
        targetFormat: AVAudioFormat
    ) -> AVAudioPCMBuffer? {
        let ratio = targetFormat.sampleRate / max(buffer.format.sampleRate, 1)
        let outCapacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 64
        guard let outputBuffer = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: outCapacity) else {
            return nil
        }

        var error: NSError?
        var consumed = false
        converter.convert(to: outputBuffer, error: &error) { _, outStatus in
            if consumed {
                outStatus.pointee = .noDataNow
                return nil
            }
            consumed = true
            outStatus.pointee = .haveData
            return buffer
        }
        return error == nil ? outputBuffer : nil
    }
    #endif

    nonisolated internal static func wrapAsWav(
        pcmData: Data,
        sampleRate: Int,
        channels: Int,
        bitsPerSample: Int
    ) -> Data {
        var data = Data()
        let byteRate = sampleRate * channels * (bitsPerSample / 8)
        let blockAlign = channels * (bitsPerSample / 8)
        let chunkSize = 36 + pcmData.count

        data.append(contentsOf: "RIFF".utf8)
        data.append(littleEndian: UInt32(chunkSize))
        data.append(contentsOf: "WAVE".utf8)
        data.append(contentsOf: "fmt ".utf8)
        data.append(littleEndian: UInt32(16))
        data.append(littleEndian: UInt16(1))
        data.append(littleEndian: UInt16(channels))
        data.append(littleEndian: UInt32(sampleRate))
        data.append(littleEndian: UInt32(byteRate))
        data.append(littleEndian: UInt16(blockAlign))
        data.append(littleEndian: UInt16(bitsPerSample))
        data.append(contentsOf: "data".utf8)
        data.append(littleEndian: UInt32(pcmData.count))
        data.append(pcmData)
        return data
    }
}

public enum AudioRecorderError: Error, LocalizedError {
    case inputUnavailable
    case formatCreationFailed
    case converterCreationFailed

    public var errorDescription: String? {
        switch self {
        case .inputUnavailable: return "当前设备未检测到可用麦克风输入。"
        case .formatCreationFailed: return "无法初始化 16kHz 录音格式。"
        case .converterCreationFailed: return "无法初始化音频重采样器。"
        }
    }
}

private extension Data {
    mutating func append<T: FixedWidthInteger>(littleEndian value: T) {
        var le = value.littleEndian
        withUnsafeBytes(of: &le) { append(contentsOf: $0) }
    }
}
