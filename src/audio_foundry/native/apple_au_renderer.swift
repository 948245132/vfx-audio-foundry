// Offline macOS Apple AudioUnit renderer used by audio_foundry.engines.render_au.
// Input session.json describes full-length stereo 48 kHz float tracks with 150 ms
// pre-roll for latency compensation. Outputs a float .caf premaster so the same
// true-peak limiting and loudness metering pass runs on both DSP and AU paths.
import AVFoundation
import AudioToolbox
import Foundation

struct Track: Decodable {
    let file: String
    let cents: Float
}

struct Cue: Decodable {
    let name: String
    let frames: Int
    let hp, warmth, shelf, wet: Float
    let tracks: [Track]
}

let format = AVAudioFormat(standardFormatWithSampleRate: 48000, channels: 2)!
let block: AVAudioFrameCount = 1024

// AVFAudio raises an uncatchable Objective-C exception if registration is
// unavailable. Exit distinctly (69) so a bad edit or Swift error cannot be masked.
func checkComponents() {
    let components: [(OSType, OSType)] = [
        (kAudioUnitType_Effect, kAudioUnitSubType_NBandEQ),
        (kAudioUnitType_Effect, kAudioUnitSubType_Reverb2),
        (kAudioUnitType_FormatConverter, kAudioUnitSubType_NewTimePitch),
        (kAudioUnitType_Mixer, kAudioUnitSubType_MultiChannelMixer)
    ]
    for (kind, sub) in components {
        var desc = AudioComponentDescription(componentType: kind, componentSubType: sub,
            componentManufacturer: kAudioUnitManufacturer_Apple, componentFlags: 0,
            componentFlagsMask: 0)
        if AudioComponentFindNext(nil, &desc) == nil {
            fputs("Apple AU unavailable: \(String(sub, radix: 16))\n", stderr)
            exit(69)
        }
    }
}

func render(_ cue: Cue, in dir: URL) throws {
    let engine = AVAudioEngine()
    let sum = AVAudioMixerNode()
    let eq = AVAudioUnitEQ(numberOfBands: 3)
    let room = AVAudioUnitReverb()
    engine.attach(sum)
    engine.attach(eq)
    engine.attach(room)
    func band(_ index: Int, _ kind: AVAudioUnitEQFilterType, _ hz: Float, _ gain: Float) {
        let b = eq.bands[index]
        b.filterType = kind
        b.frequency = hz
        b.gain = gain
        if kind == .parametric { b.bandwidth = 1.6 }
        b.bypass = false
    }
    band(0, .highPass, cue.hp, 0)
    band(1, .parametric, 520, cue.warmth)
    band(2, .highShelf, 6400, cue.shelf)
    room.loadFactoryPreset(cue.wet > 7 ? .mediumRoom : .smallRoom)
    room.wetDryMix = cue.wet
    func connect(_ from: AVAudioNode, _ to: AVAudioNode, bus: AVAudioNodeBus = 0) throws {
        if #available(macOS 27, *) {
            try engine.connectNode(from, to: to, fromBus: 0, toBus: bus, format: format)
        } else {
            engine.connect(from, to: to, fromBus: 0, toBus: bus, format: format)
        }
    }
    try connect(sum, eq)
    try connect(eq, room)
    try connect(room, engine.mainMixerNode)

    var voices: [(AVAudioPlayerNode, AVAudioFile, AVAudioUnitTimePitch?)] = []
    for track in cue.tracks {
        let file = try AVAudioFile(forReading: dir.appendingPathComponent(track.file))
        guard file.processingFormat == format && file.length == cue.frames else {
            throw CocoaError(.fileReadCorruptFile)
        }
        let player = AVAudioPlayerNode()
        engine.attach(player)
        var pitch: AVAudioUnitTimePitch?
        // Keep the dry attack off the phase vocoder. Only colour voices shift.
        if track.cents != 0 {
            let unit = AVAudioUnitTimePitch()
            engine.attach(unit)
            unit.pitch = track.cents
            unit.rate = 1
            unit.overlap = 8
            try connect(player, unit)
            pitch = unit
        }
        let source: AVAudioNode = pitch.map { $0 as AVAudioNode } ?? player
        try connect(source, sum, bus: sum.nextAvailableInputBus)
        voices.append((player, file, pitch))
    }

    try engine.enableManualRenderingMode(.offline, format: format, maximumFrameCount: block)
    engine.prepare()
    try engine.start()
    defer { engine.stop() }
    for (player, file, pitch) in voices {
        // All tracks carry 150 ms of leading silence for latency compensation.
        let skip = AVAudioFramePosition(((pitch?.latency ?? 0) * 48000).rounded())
        guard skip <= 7200 else { throw CocoaError(.fileReadUnknown) }
        player.scheduleSegment(file, startingFrame: skip,
            frameCount: AVAudioFrameCount(file.length - skip), at: nil)
        player.play()
    }
    var settings = format.settings
    settings[AVLinearPCMIsNonInterleaved] = false
    let out = try AVAudioFile(forWriting: dir.appendingPathComponent(cue.name + ".caf"),
                              settings: settings)
    let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: block)!
    var written = 0
    var retries = 0
    while written < cue.frames {
        let count = min(block, AVAudioFrameCount(cue.frames - written))
        switch try engine.renderOffline(count, to: buffer) {
        case .success:
            guard buffer.frameLength == count else { throw CocoaError(.fileWriteUnknown) }
            try out.write(from: buffer)
            written += Int(count)
            retries = 0
        case .cannotDoInCurrentContext where retries < 16:
            retries += 1
        default:
            throw CocoaError(.fileWriteUnknown)
        }
    }
    print("AVAudioEngine offline", cue.name, written, "frames")
}

guard CommandLine.arguments.count == 2 else {
    fputs("usage: swift apple_au_renderer.swift <session directory>\n", stderr)
    exit(64)
}
let dir = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
checkComponents()
let data = try Data(contentsOf: dir.appendingPathComponent("session.json"))
for cue in try JSONDecoder().decode([Cue].self, from: data) {
    try render(cue, in: dir)
}
