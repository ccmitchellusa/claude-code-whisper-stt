// ll-stt-capture: microphone capture for hands-free listening, with macOS's
// built-in acoustic echo cancellation (the voice-processing I/O unit).
//
// Writes 16 kHz mono signed 16-bit little-endian PCM to stdout, continuously,
// until stdin closes or the process is signalled. Events go to stderr, one JSON
// object per line:
//   {"event":"ready","aec":true,"input_rate":48000,"input_channels":1}
//   {"event":"screen","locked":true}
//   {"event":"error","message":"..."}
//
// Commands on stdin, one per line:
//   play <path.wav>   play a file through this process's own output, which the
//                     echo canceller references (used for TTS played here, and
//                     by the AEC measurement)
//   stop              stop that playback
//
// Other modes:
//   ll-stt-capture --screen-locked   print "locked" or "unlocked" and exit
//   ll-stt-capture --version
//
// Build: swiftc -O -o ll-stt-capture ll-stt-capture.swift   (bin/ll-stt build-helper)
// Nothing here touches the network.

import AVFoundation
import CoreGraphics
import Foundation

let version = "0.1.0"
let stderr = FileHandle.standardError
let stdout = FileHandle.standardOutput

func event(_ obj: [String: Any]) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) {
        stderr.write(data)
        stderr.write("\n".data(using: .utf8)!)
    }
}

func screenLocked() -> Bool {
    guard let dict = CGSessionCopyCurrentDictionary() as? [String: Any] else { return false }
    return (dict["CGSSessionScreenIsLocked"] as? Bool) ?? ((dict["CGSSessionScreenIsLocked"] as? Int) == 1)
}

let args = CommandLine.arguments.dropFirst()
if args.contains("--version") { print(version); exit(0) }
if args.contains("--screen-locked") { print(screenLocked() ? "locked" : "unlocked"); exit(0) }

var aec = true
var channel = 0
var it = args.makeIterator()
while let a = it.next() {
    switch a {
    case "--aec": aec = (it.next() ?? "on") != "off"
    case "--no-aec": aec = false
    case "--channel": channel = Int(it.next() ?? "0") ?? 0
    default:
        event(["event": "error", "message": "unknown argument \(a)"])
        exit(2)
    }
}

signal(SIGPIPE, SIG_IGN)
let engine = AVAudioEngine()
let input = engine.inputNode
let player = AVAudioPlayerNode()
var aecActive = false

// The graph must exist (mixer and output) before voice processing is enabled, or
// the voice-processing output unit fails to initialize (-10875) at start().
engine.attach(player)
engine.connect(player, to: engine.mainMixerNode, format: nil)
_ = engine.outputNode

if aec {
    do {
        try input.setVoiceProcessingEnabled(true)
        aecActive = input.isVoiceProcessingEnabled
        if #available(macOS 14.0, *) {
            // Voice processing ducks every other app's audio hard by default; keep the TTS audible.
            input.voiceProcessingOtherAudioDuckingConfiguration =
                AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
        }
    } catch {
        event(["event": "warning", "message": "voice processing unavailable: \(error.localizedDescription)"])
        aecActive = false
    }
}

let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
let writeQueue = DispatchQueue(label: "ll-stt-capture.write")
var broken = false
var lastFrame = Date()
var restarts = 0
var inFormat = input.outputFormat(forBus: 0)

// (Re)build the tap for the input format as it is now and start the engine. A
// device or voice-processing reconfiguration stops the engine and can change the
// channel count, so this runs again on every configuration change.
func startCapture() -> Bool {
    input.removeTap(onBus: 0)
    inFormat = input.outputFormat(forBus: 0)
    guard inFormat.sampleRate > 0, inFormat.channelCount > 0 else {
        event(["event": "error", "message": "no input device (or microphone access denied)"])
        return false
    }
    // Mono first at the device rate, then the converter resamples and quantizes.
    let monoFormat = AVAudioFormat(standardFormatWithSampleRate: inFormat.sampleRate, channels: 1)!
    guard let converter = AVAudioConverter(from: monoFormat, to: outFormat) else {
        event(["event": "error", "message": "cannot convert \(inFormat) to 16 kHz mono"])
        return false
    }
    let rate = inFormat.sampleRate
    input.installTap(onBus: 0, bufferSize: 1600, format: inFormat) { buf, _ in
        // Channel 0 is the processed (echo-cancelled) signal when voice processing is on;
        // --channel picks another for diagnostics.
        let ch = min(channel, Int(buf.format.channelCount) - 1)
        guard let src = buf.floatChannelData, buf.frameLength > 0,
              let mono = AVAudioPCMBuffer(pcmFormat: monoFormat, frameCapacity: buf.frameLength) else { return }
        mono.frameLength = buf.frameLength
        memcpy(mono.floatChannelData![0], src[ch], Int(buf.frameLength) * MemoryLayout<Float>.size)
        let cap = AVAudioFrameCount(Double(buf.frameLength) * 16000.0 / rate) + 64
        guard let out = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: cap) else { return }
        var fed = false
        var err: NSError?
        converter.convert(to: out, error: &err) { _, status in
            if fed { status.pointee = .noDataNow; return nil }
            fed = true
            status.pointee = .haveData
            return mono
        }
        if out.frameLength == 0 { return }
        let data = Data(bytes: out.int16ChannelData![0], count: Int(out.frameLength) * 2)
        writeQueue.async {
            lastFrame = Date()
            if broken { return }
            do { try stdout.write(contentsOf: data) } catch { broken = true; exit(0) }
        }
    }
    do {
        engine.prepare()
        try engine.start()
    } catch {
        event(["event": "warning", "message": "audio engine failed to start: \(error.localizedDescription)"])
        return false
    }
    lastFrame = Date()
    return true
}

func restart(_ why: String) {
    restarts += 1
    if restarts > 20 {
        event(["event": "error", "message": "audio keeps failing (\(why)); giving up"])
        exit(1)
    }
    engine.stop()
    if !startCapture() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { restart("start failed") }
        return
    }
    event(["event": "restarted", "reason": why, "input_channels": Int(inFormat.channelCount)])
}

NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { _ in
    restart("configuration change")
}

if !startCapture() {
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { restart("start failed") }
}
// Watchdog: the engine can report started and still deliver nothing.
Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { _ in
    let silentFor = writeQueue.sync { Date().timeIntervalSince(lastFrame) }
    if silentFor > 1.5 { restart("no audio for \(Int(silentFor * 1000)) ms") }
}
event(["event": "ready", "aec": aecActive, "input_rate": inFormat.sampleRate,
       "input_channels": Int(inFormat.channelCount), "version": version])

// Screen lock and unlock, as the system announces them (no permission needed).
let dnc = DistributedNotificationCenter.default()
dnc.addObserver(forName: NSNotification.Name("com.apple.screenIsLocked"), object: nil, queue: .main) { _ in
    event(["event": "screen", "locked": true])
}
dnc.addObserver(forName: NSNotification.Name("com.apple.screenIsUnlocked"), object: nil, queue: .main) { _ in
    event(["event": "screen", "locked": false])
}
event(["event": "screen", "locked": screenLocked()])

// stdin: commands; EOF ends the process.
DispatchQueue.global().async {
    while let line = readLine() {
        let parts = line.split(separator: " ", maxSplits: 1).map(String.init)
        guard let cmd = parts.first else { continue }
        DispatchQueue.main.async {
            switch cmd {
            case "play":
                guard parts.count == 2, let file = try? AVAudioFile(forReading: URL(fileURLWithPath: parts[1])) else {
                    event(["event": "error", "message": "cannot play that file"])
                    return
                }
                engine.disconnectNodeOutput(player)
                engine.connect(player, to: engine.mainMixerNode, format: file.processingFormat)
                player.scheduleFile(file, at: nil) { DispatchQueue.main.async { event(["event": "played"]) } }
                player.play()
            case "stop":
                player.stop()
            default:
                event(["event": "error", "message": "unknown command"])
            }
        }
    }
    DispatchQueue.main.async { engine.stop(); exit(0) }
}

RunLoop.main.run()
