// Capture probe for macOS (meeting-recording spike, master plan phase 1, week 1).
//
// Records N seconds of SYSTEM AUDIO (everything the Mac plays: Zoom, Teams, Meet, a browser)
// with ScreenCaptureKit, and the MICROPHONE with AVAudioEngine, into two files in the current
// folder: system-audio.caf and microphone.caf. No bot, no meeting-app integration.
//
//   swift capture_macos.swift 20
//
// Needs macOS 13+ and the Xcode command line tools (xcode-select --install).
// The first run asks for Screen Recording (System Settings > Privacy & Security > Screen &
// System Audio Recording) and Microphone permission for Terminal. Grant both, quit Terminal,
// reopen it and run again. During the run, play a video or join a test call and speak.
//
// Status: written on Linux, NOT yet compiled. Report any compile error back verbatim.

import AVFoundation
import CoreMedia
import Foundation
import ScreenCaptureKit

let seconds = Double(CommandLine.arguments.dropFirst().first ?? "20") ?? 20
let outDir = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)

final class AudioWriter: NSObject, SCStreamOutput {
    let url: URL
    var file: AVAudioFile?
    var frames: AVAudioFramePosition = 0
    var sampleRate: Double = 0

    init(url: URL) { self.url = url }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sb.isValid,
              var asbd = sb.formatDescription?.audioStreamBasicDescription,
              let format = AVAudioFormat(streamDescription: &asbd) else { return }
        do {
            if file == nil {
                file = try AVAudioFile(forWriting: url, settings: format.settings,
                                       commonFormat: format.commonFormat, interleaved: format.isInterleaved)
                sampleRate = format.sampleRate
            }
            try sb.withAudioBufferList { abl, _ in
                guard let pcm = AVAudioPCMBuffer(pcmFormat: format, bufferListNoCopy: abl.unsafePointer) else { return }
                try file?.write(from: pcm)
                frames += AVAudioFramePosition(pcm.frameLength)
            }
        } catch {
            fputs("system audio write error: \(error)\n", stderr)
        }
    }
}

func run() async throws {
    let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
    guard let display = content.displays.first else {
        throw NSError(domain: "probe", code: 1, userInfo: [NSLocalizedDescriptionKey: "no display found"])
    }
    let filter = SCContentFilter(display: display, excludingWindows: [])
    let config = SCStreamConfiguration()
    config.capturesAudio = true
    config.excludesCurrentProcessAudio = true
    config.sampleRate = 48_000
    config.channelCount = 2
    config.width = 2   // we only want audio; keep the unused video stream tiny
    config.height = 2
    config.minimumFrameInterval = CMTime(value: 1, timescale: 1)

    let system = AudioWriter(url: outDir.appendingPathComponent("system-audio.caf"))
    let stream = SCStream(filter: filter, configuration: config, delegate: nil)
    try stream.addStreamOutput(system, type: .audio, sampleHandlerQueue: DispatchQueue(label: "system-audio"))

    let engine = AVAudioEngine()
    let input = engine.inputNode
    let micFormat = input.outputFormat(forBus: 0)
    let micFile = try AVAudioFile(forWriting: outDir.appendingPathComponent("microphone.caf"), settings: micFormat.settings)
    var micFrames: AVAudioFramePosition = 0
    input.installTap(onBus: 0, bufferSize: 4096, format: micFormat) { buffer, _ in
        do {
            try micFile.write(from: buffer)
            micFrames += AVAudioFramePosition(buffer.frameLength)
        } catch {
            fputs("microphone write error: \(error)\n", stderr)
        }
    }

    try engine.start()
    try await stream.startCapture()
    print("Recording \(Int(seconds)) s of system audio and microphone. Play something and speak...")
    try await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
    try await stream.stopCapture()
    input.removeTap(onBus: 0)
    engine.stop()

    let sysSeconds = system.sampleRate > 0 ? Double(system.frames) / system.sampleRate : 0
    let micSeconds = micFormat.sampleRate > 0 ? Double(micFrames) / micFormat.sampleRate : 0
    print(String(format: "system-audio.caf: %.1f s at %.0f Hz", sysSeconds, system.sampleRate))
    print(String(format: "microphone.caf:   %.1f s at %.0f Hz", micSeconds, micFormat.sampleRate))
    print("PASS if both are close to \(Int(seconds)) s and both play back with sound (open them in QuickTime).")
}

Task {
    do {
        try await run()
        exit(0)
    } catch {
        fputs("error: \(error)\n", stderr)
        fputs("If this is a permission error: grant Screen Recording and Microphone to Terminal, restart Terminal, run again.\n", stderr)
        exit(1)
    }
}
RunLoop.main.run()
