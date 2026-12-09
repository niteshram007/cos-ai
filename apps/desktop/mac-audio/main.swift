// cos-audio-mac: the macOS audio helper of the COS AI desktop app (bundled next to the
// runtime sidecar, started by apps/desktop/runtime/cos_runtime/macaudio.py).
//
//   cos-audio-mac record     stream audio to stdout until stdin closes
//   cos-audio-mac mic-users  print the apps using a microphone now, as JSON (macOS 14+)
//   cos-audio-mac check      print the permission state (for the runbook)
//
// record: interleaved signed 16-bit little-endian PCM, 16 kHz, 2 channels, written in 100 ms
// blocks: channel 0 = the microphone (AVAudioEngine), channel 1 = everything the Mac plays
// (ScreenCaptureKit, this process excluded). The same format as the Windows/Linux recorder, so
// the server needs nothing new. Status goes to stderr, one line each: "READY" once audio flows,
// or "ERROR <kind> <message>" (kind: microphone, screen-recording, system-audio, unsupported)
// before exiting non-zero.
//
// Build (macOS 13+, Xcode 15+ for the macOS 14 SDK):
//   swiftc -O -target arm64-apple-macos13.0 -o cos-audio-mac main.swift
// scripts/build_desktop.sh does this on a Mac.

import AVFoundation
import CoreAudio
import CoreGraphics
import CoreMedia
import Foundation
import ScreenCaptureKit

let sampleRate = 16_000.0
let targetFormat = AVAudioFormat(
    commonFormat: .pcmFormatFloat32, sampleRate: sampleRate, channels: 1, interleaved: false)!

func say(_ line: String) {
    FileHandle.standardError.write((line + "\n").data(using: .utf8)!)
}

func fail(_ kind: String, _ message: String) -> Never {
    say("ERROR \(kind) \(message)")
    exit(2)
}

// MARK: - buffering and resampling

/// Mono 16 kHz samples from one source. The output clock takes from it; if a source runs ahead
/// (clock drift), the oldest audio beyond half a second is dropped.
final class Ring {
    private var samples: [Float] = []
    private let lock = NSLock()

    func push(_ data: UnsafePointer<Float>, _ count: Int) {
        lock.lock()
        samples.append(contentsOf: UnsafeBufferPointer(start: data, count: count))
        if samples.count > Int(sampleRate * 2) {
            samples.removeFirst(samples.count - Int(sampleRate / 2))
        }
        lock.unlock()
    }

    func pop(_ count: Int) -> [Float] {
        lock.lock()
        defer { lock.unlock() }
        let taken = min(count, samples.count)
        var out = Array(samples[0..<taken])
        samples.removeFirst(taken)
        if taken < count {
            out.append(contentsOf: [Float](repeating: 0, count: count - taken))  // silence
        }
        return out
    }
}

final class Resampler {
    private var converter: AVAudioConverter?
    private var sourceFormat: AVAudioFormat?
    let ring: Ring

    init(ring: Ring) { self.ring = ring }

    func feed(_ buffer: AVAudioPCMBuffer) {
        if sourceFormat == nil || sourceFormat! != buffer.format {
            sourceFormat = buffer.format
            converter = AVAudioConverter(from: buffer.format, to: targetFormat)
            converter?.downmix = true
        }
        guard let converter = converter, buffer.frameLength > 0 else { return }
        let ratio = sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: capacity) else {
            return
        }
        var supplied = false
        var error: NSError?
        let status = converter.convert(to: out, error: &error) { _, inputStatus in
            if supplied {
                inputStatus.pointee = .noDataNow
                return nil
            }
            supplied = true
            inputStatus.pointee = .haveData
            return buffer
        }
        if status == .error { return }
        if let channels = out.floatChannelData, out.frameLength > 0 {
            ring.push(channels[0], Int(out.frameLength))
        }
    }
}

// MARK: - record

let micRing = Ring()
let systemRing = Ring()
let micResampler = Resampler(ring: micRing)
let systemResampler = Resampler(ring: systemRing)

final class SystemAudio: NSObject, SCStreamOutput, SCStreamDelegate {
    func stream(
        _ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer,
        of type: SCStreamOutputType
    ) {
        guard type == .audio, sampleBuffer.isValid,
            var description = sampleBuffer.formatDescription?.audioStreamBasicDescription,
            let format = AVAudioFormat(streamDescription: &description)
        else { return }
        try? sampleBuffer.withAudioBufferList { list, _ in
            guard
                let pcm = AVAudioPCMBuffer(
                    pcmFormat: format, bufferListNoCopy: list.unsafePointer)
            else { return }
            systemResampler.feed(pcm)
        }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        say("ERROR system-audio the system audio capture stopped: \(error.localizedDescription)")
        exit(3)
    }
}

func writeAll(_ bytes: UnsafeRawBufferPointer) {
    var offset = 0
    while offset < bytes.count {
        let n = write(STDOUT_FILENO, bytes.baseAddress! + offset, bytes.count - offset)
        if n <= 0 {
            if n < 0 && errno == EINTR { continue }
            exit(0)  // the runtime closed the pipe: it stopped the recording
        }
        offset += n
    }
}

func toInt16(_ x: Float) -> Int16 {
    Int16(max(-1, min(1, x)) * 32767)
}

// Kept alive for the whole run.
var stream: SCStream?
let systemAudio = SystemAudio()
let engine = AVAudioEngine()
var outputTimer: DispatchSourceTimer?

func microphoneAllowed() async -> Bool {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: return true
    case .notDetermined: return await AVCaptureDevice.requestAccess(for: .audio)
    default: return false
    }
}

func record() async {
    guard #available(macOS 13.0, *) else {
        fail("unsupported", "recording needs macOS 13 or newer")
    }
    if !(await microphoneAllowed()) {
        fail("microphone", "microphone access is off for Chief of Staff")
    }
    if !CGPreflightScreenCaptureAccess() {
        _ = CGRequestScreenCaptureAccess()  // shows the system prompt the first time
        fail("screen-recording", "screen and system audio recording is off for Chief of Staff")
    }

    let content: SCShareableContent
    do {
        content = try await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: true)
    } catch {
        fail("screen-recording", error.localizedDescription)
    }
    guard let display = content.displays.first else {
        fail("system-audio", "no display found")
    }
    let filter = SCContentFilter(display: display, excludingWindows: [])
    let config = SCStreamConfiguration()
    config.capturesAudio = true
    config.excludesCurrentProcessAudio = true
    config.sampleRate = 48_000
    config.channelCount = 2
    config.width = 2  // audio only: keep the unused video stream tiny
    config.height = 2
    config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
    let capture = SCStream(filter: filter, configuration: config, delegate: systemAudio)
    do {
        try capture.addStreamOutput(
            systemAudio, type: .audio, sampleHandlerQueue: DispatchQueue(label: "system-audio"))
    } catch {
        fail("system-audio", error.localizedDescription)
    }
    stream = capture

    let input = engine.inputNode
    let micFormat = input.outputFormat(forBus: 0)
    if micFormat.sampleRate <= 0 || micFormat.channelCount == 0 {
        fail("microphone", "no microphone found")
    }
    input.installTap(onBus: 0, bufferSize: 1600, format: micFormat) { buffer, _ in
        micResampler.feed(buffer)
    }
    do {
        try engine.start()
    } catch {
        fail("microphone", error.localizedDescription)
    }
    do {
        try await capture.startCapture()
    } catch {
        fail("system-audio", error.localizedDescription)
    }

    // One clock for both channels: every 100 ms, write the frames due since the start.
    let started = DispatchTime.now().uptimeNanoseconds
    var emitted = 0
    let timer = DispatchSource.makeTimerSource(queue: DispatchQueue(label: "pcm-out"))
    timer.schedule(deadline: .now() + .milliseconds(100), repeating: .milliseconds(100))
    timer.setEventHandler {
        let elapsed = Double(DispatchTime.now().uptimeNanoseconds - started) / 1e9
        let due = Int(elapsed * sampleRate) - emitted
        guard due > 0 else { return }
        let mic = micRing.pop(due)
        let system = systemRing.pop(due)
        var pcm = [Int16](repeating: 0, count: due * 2)
        for i in 0..<due {
            pcm[2 * i] = toInt16(mic[i]).littleEndian
            pcm[2 * i + 1] = toInt16(system[i]).littleEndian
        }
        pcm.withUnsafeBytes { writeAll($0) }
        emitted += due
    }
    timer.resume()
    outputTimer = timer
    say("READY")
}

/// The runtime stops a recording by closing our stdin.
func exitWhenStdinCloses() {
    Thread {
        var byte: UInt8 = 0
        while read(STDIN_FILENO, &byte, 1) > 0 {}
        outputTimer?.cancel()
        engine.stop()
        let done = DispatchSemaphore(value: 0)
        if let capture = stream {
            capture.stopCapture { _ in done.signal() }
            _ = done.wait(timeout: .now() + 2)
        }
        exit(0)
    }.start()
}

// MARK: - mic-users

func property<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ value: inout T)
    -> Bool
{
    var address = AudioObjectPropertyAddress(
        mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain)
    var size = UInt32(MemoryLayout<T>.size)
    return AudioObjectGetPropertyData(object, &address, 0, nil, &size, &value) == noErr
}

func micUsers() {
    guard #available(macOS 14.0, *) else {
        print(#"{"supported": false, "apps": []}"#)
        return
    }
    var address = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyProcessObjectList,
        mScope: kAudioObjectPropertyScopeGlobal, mElement: kAudioObjectPropertyElementMain)
    let system = AudioObjectID(kAudioObjectSystemObject)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(system, &address, 0, nil, &size) == noErr else {
        print(#"{"supported": false, "apps": []}"#)
        return
    }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(system, &address, 0, nil, &size, &ids) == noErr else {
        print(#"{"supported": false, "apps": []}"#)
        return
    }
    var apps: [[String: Any]] = []
    for id in ids {
        var running: UInt32 = 0
        guard property(id, kAudioProcessPropertyIsRunningInput, &running), running != 0 else {
            continue
        }
        var pid: pid_t = 0
        _ = property(id, kAudioProcessPropertyPID, &pid)
        var bundleRef: Unmanaged<CFString>?
        var bundle = ""
        if property(id, kAudioProcessPropertyBundleID, &bundleRef), let ref = bundleRef {
            bundle = ref.takeRetainedValue() as String
        }
        apps.append(["bundle": bundle, "pid": Int(pid)])
    }
    let body: [String: Any] = ["supported": true, "apps": apps]
    if let data = try? JSONSerialization.data(withJSONObject: body),
        let text = String(data: data, encoding: .utf8)
    {
        print(text)
    }
}

// MARK: - check

func check() {
    let version = ProcessInfo.processInfo.operatingSystemVersionString
    let mic: String
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized: mic = "allowed"
    case .notDetermined: mic = "not asked yet"
    default: mic = "off"
    }
    print("macOS: \(version)")
    print("microphone permission: \(mic)")
    print("screen and system audio recording: \(CGPreflightScreenCaptureAccess() ? "allowed" : "off")")
    micUsers()
}

// MARK: - main

signal(SIGPIPE, SIG_IGN)
switch CommandLine.arguments.dropFirst().first {
case "record":
    exitWhenStdinCloses()
    Task { await record() }
    dispatchMain()
case "mic-users":
    micUsers()
case "check":
    check()
default:
    say("usage: cos-audio-mac record | mic-users | check")
    exit(64)
}
