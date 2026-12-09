// MeetingTranscriber: menu bar app that records meetings (system audio + microphone)
// and hands each finished recording to process_meeting.py for transcription and git push.
//
// A meeting is detected when another app holds the microphone open.
// System audio is captured with a Core Audio process tap (macOS 14.4+), the microphone
// with a plain HAL IOProc. Both are written as 16 kHz mono WAV, aligned to one clock.

import AppKit
import AVFoundation
import AudioToolbox
import CoreAudio
import EventKit

// MARK: - Paths, log, config

let home = FileManager.default.homeDirectoryForCurrentUser
let supportDir = home.appendingPathComponent("Library/Application Support/MeetingTranscriber")
let recordingsDir = supportDir.appendingPathComponent("recordings")
let configURL = supportDir.appendingPathComponent("config.json")
let logURL = supportDir.appendingPathComponent("app.log")
let startNote = Notification.Name("local.meeting-transcriber.start")
let stopNote = Notification.Name("local.meeting-transcriber.stop")
let dumpNote = Notification.Name("local.meeting-transcriber.dump-ui")
let pauseNote = Notification.Name("local.meeting-transcriber.pause")
let resumeNote = Notification.Name("local.meeting-transcriber.resume")
let liveURL = supportDir.appendingPathComponent("live.json")  // what the recorder is doing now, for the dashboard

let logQueue = DispatchQueue(label: "log")
func log(_ message: String) {
    let stamp = ISO8601DateFormatter.string(
        from: Date(), timeZone: .current, formatOptions: [.withFullDate, .withFullTime])
    let line = "\(stamp) \(message)\n"
    logQueue.async {
        guard let data = line.data(using: .utf8) else { return }
        if let handle = try? FileHandle(forWritingTo: logURL) {
            handle.seekToEndOfFile()
            handle.write(data)
            try? handle.close()
        } else {
            try? data.write(to: logURL)
        }
    }
}

struct Config {
    var repoDir = home.appendingPathComponent("code/meeting-transcriber").path  // the code; install.sh writes the real place
    var transcriptsDir = home.appendingPathComponent("Documents/MeetingTranscripts").path
    var autoDetect = true
    var askFirst = true         // show "Record this meeting?" before recording
    var countdown = 30.0        // seconds the prompt waits for an answer; 0 waits forever. With no answer the
                                // consent prompt skips the meeting, the plain prompt records
    var consentPrompt = true    // the prompt asks for everyone's OK and offers Copy notice; false = the plain prompt
    var consentNotice = "Heads-up: I'm recording this meeting to make a private transcript and notes for myself. Let me know if you'd rather I didn't."
    var startDelay = 1.0        // seconds the mic must be in use before a meeting is noticed
    var stopGrace = 45.0        // seconds the mic must be free before recording stops
    var minMeeting = 60.0       // shorter auto-detected recordings are thrown away
    var maxMeeting = 8 * 3600.0
    var ignoreBundleIDs: [String] = []
    var showBar = true          // the recording bar at the top of the screen

    static func load() -> Config {
        var config = Config()
        guard let data = try? Data(contentsOf: configURL),
            let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return config }
        if let v = json["repoDir"] as? String { config.repoDir = (v as NSString).expandingTildeInPath }
        if let v = json["transcriptsDir"] as? String { config.transcriptsDir = (v as NSString).expandingTildeInPath }
        if let v = json["autoDetect"] as? Bool { config.autoDetect = v }
        if let v = json["askBeforeRecording"] as? Bool { config.askFirst = v }
        if let v = json["promptCountdownSeconds"] as? Double { config.countdown = v }
        if let v = json["startDelaySeconds"] as? Double { config.startDelay = v }
        if let v = json["stopGraceSeconds"] as? Double { config.stopGrace = v }
        if let v = json["minMeetingSeconds"] as? Double { config.minMeeting = v }
        if let v = json["maxMeetingSeconds"] as? Double { config.maxMeeting = v }
        if let v = json["ignoreBundleIDs"] as? [String] { config.ignoreBundleIDs = v }
        if let v = json["consentNotice"] as? String, !v.isEmpty { config.consentNotice = v }
        if let v = json["consentPrompt"] as? Bool { config.consentPrompt = v }
        if let v = json["showRecordingBar"] as? Bool { config.showBar = v }
        return config
    }
}

// MARK: - Core Audio helpers

func address(
    _ selector: AudioObjectPropertySelector,
    _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(
        mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

func getValue<T>(
    _ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ initial: T,
    scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
) -> T? {
    var addr = address(selector, scope)
    var size = UInt32(MemoryLayout<T>.size)
    var value = initial
    let status = withUnsafeMutablePointer(to: &value) {
        AudioObjectGetPropertyData(object, &addr, 0, nil, &size, $0)
    }
    return status == noErr ? value : nil
}

func getString(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String? {
    var addr = address(selector)
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    var value: Unmanaged<CFString>?
    let status = withUnsafeMutablePointer(to: &value) {
        AudioObjectGetPropertyData(object, &addr, 0, nil, &size, $0)
    }
    guard status == noErr, let value else { return nil }
    return value.takeRetainedValue() as String
}

func getIDs(
    _ object: AudioObjectID, _ selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal
) -> [AudioObjectID] {
    var addr = address(selector, scope)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(object, &addr, 0, nil, &size) == noErr, size > 0 else {
        return []
    }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

let systemObject = AudioObjectID(kAudioObjectSystemObject)

func defaultDevice(_ selector: AudioObjectPropertySelector) -> AudioObjectID? {
    guard let id = getValue(systemObject, selector, AudioObjectID(0)), id != 0 else { return nil }
    return id
}

/// A real microphone: has input streams and is not an aggregate (other recorders read
/// system audio through private aggregate devices, which is not a meeting).
func isMicrophone(_ device: AudioObjectID) -> Bool {
    let transport = getValue(device, kAudioDevicePropertyTransportType, UInt32(0)) ?? 0
    return transport != kAudioDeviceTransportTypeAggregate
        && !getIDs(device, kAudioDevicePropertyStreams, scope: kAudioObjectPropertyScopeInput).isEmpty
}

// MARK: - Meeting detection

struct MicUser {
    let bundleID: String
    let device: AudioObjectID?
    let input: Bool   // false: a meeting app that only plays audio (you are muted)
}

/// Bundle id prefixes that hold the microphone without it being a meeting.
let builtinIgnored = [
    "com.apple.corespeech", "com.apple.assistant", "com.apple.siri", "com.apple.Siri",
    "com.apple.SpeechRecognitionCore", "com.apple.speech", "com.apple.accessibility",
    "com.apple.VoiceOver", "com.apple.controlcenter", "com.apple.audio",
]

/// Other processes in a call: anything running audio input, plus meeting apps that are
/// only playing audio, because Zoom closes the microphone while you are muted.
/// Processes with the microphone open come first.
func micUsers(ignoring ignored: [String]) -> [MicUser] {
    let me = getpid()
    var users: [MicUser] = []
    for process in getIDs(systemObject, kAudioHardwarePropertyProcessObjectList) {
        let input = (getValue(process, kAudioProcessPropertyIsRunningInput, UInt32(0)) ?? 0) != 0
        let output = (getValue(process, kAudioProcessPropertyIsRunningOutput, UInt32(0)) ?? 0) != 0
        guard input || output else { continue }
        let pid = getValue(process, kAudioProcessPropertyPID, pid_t(0)) ?? 0
        if pid == me { continue }
        let bundleID = getString(process, kAudioProcessPropertyBundleID) ?? ""
        let name = bundleID.isEmpty ? "pid-\(pid)" : bundleID
        if (builtinIgnored + ignored).contains(where: { name.hasPrefix($0) }) { continue }
        if !input {
            if meetingApps.contains(where: { name.hasPrefix($0) }) {
                users.append(MicUser(bundleID: name, device: nil, input: false))
            }
            continue
        }
        let devices = getIDs(
            process, kAudioProcessPropertyDevices, scope: kAudioObjectPropertyScopeInput)
        let device = devices.first(where: isMicrophone)
        if device == nil && !devices.isEmpty { continue }
        users.insert(MicUser(bundleID: name, device: device, input: true), at: 0)
    }
    return users
}

let appNames: [(prefix: String, name: String)] = [
    ("us.zoom", "Zoom"), ("com.microsoft.teams", "Teams"), ("com.google.Chrome", "Chrome"),
    ("com.apple.Safari", "Safari"), ("com.apple.WebKit", "Safari"),
    ("org.mozilla.firefox", "Firefox"), ("company.thebrowser", "Arc"),
    ("com.microsoft.edgemac", "Edge"), ("com.brave.Browser", "Brave"),
    ("com.tinyspeck.slackmacgap", "Slack"), ("com.hnc.Discord", "Discord"),
    ("com.apple.FaceTime", "FaceTime"), ("com.apple.avconferenced", "FaceTime"),
    ("com.tencent.xinWeChat", "WeChat"), ("com.tencent.meeting", "TencentMeeting"),
    ("com.electron.lark", "Lark"), ("com.bytedance", "Lark"), ("com.cisco.webex", "Webex"),
    ("com.skype", "Skype"), ("net.whatsapp", "WhatsApp"), ("ru.keepcoder.Telegram", "Telegram"),
    ("notion.id", "Notion"),
]

func friendlyName(_ bundleID: String) -> String {
    if let match = appNames.first(where: { bundleID.hasPrefix($0.prefix) }) { return match.name }
    let parts = bundleID.split(separator: ".").map(String.init)
    let last = parts.last(where: { !["helper", "Helper", "app"].contains($0) }) ?? bundleID
    return last.prefix(1).uppercased() + last.dropFirst()
}

// MARK: - Meeting window text

/// Meeting apps whose window says who is talking. Their on-screen text is logged during a
/// recording so that process_meeting.py can put names on the other side's lines.
let meetingApps = [
    "us.zoom.xos", "com.microsoft.teams2", "com.microsoft.teams", "com.cisco.webexmeetingsapp",
    "com.tencent.meeting",
]

/// Browsers that host web meetings (Google Meet, Teams or Zoom on the web). Only their
/// windows whose title names a meeting service are read, so other pages stay private.
let browsers = [
    "com.google.Chrome", "com.apple.Safari", "company.thebrowser.Browser", "com.microsoft.edgemac",
    "com.brave.Browser", "org.mozilla.firefox",
]
let meetingTitles = ["meet", "teams", "zoom", "webex"]

func meetingApp(using bundleID: String?) -> NSRunningApplication? {
    let running = NSWorkspace.shared.runningApplications.filter {
        let id = $0.bundleIdentifier ?? ""
        return meetingApps.contains(id) || browsers.contains(id)
    }
    if let bundleID, let match = running.first(where: { bundleID.hasPrefix($0.bundleIdentifier!) }) {
        return match
    }
    return running.first(where: { meetingApps.contains($0.bundleIdentifier ?? "") })
}

// MARK: - Calendar

let calendarStore = EKEventStore()

/// The calendar event happening now (started up to 15 minutes ago or starting within 10),
/// with its attendees, so that a recording gets the event's title and the right spelling
/// of names. Nil without Calendar access or without a matching event.
func currentEvent() -> [String: Any]? {
    guard EKEventStore.authorizationStatus(for: .event) == .fullAccess else { return nil }
    let now = Date()
    let predicate = calendarStore.predicateForEvents(
        withStart: now.addingTimeInterval(-6 * 3600), end: now.addingTimeInterval(600), calendars: nil)
    let candidates = calendarStore.events(matching: predicate).filter {
        !$0.isAllDay && $0.endDate > now && $0.startDate < now.addingTimeInterval(600)
            && $0.status != .canceled
    }
    // Prefer events with other people in them, then the one whose start is closest to now.
    guard let event = candidates.min(by: { a, b in
        let people = (a.attendees?.count ?? 0 > 0, b.attendees?.count ?? 0 > 0)
        if people.0 != people.1 { return people.0 }
        return abs(a.startDate.timeIntervalSince(now)) < abs(b.startDate.timeIntervalSince(now))
    }) else { return nil }
    var attendees: [String] = []
    for person in event.attendees ?? [] where !person.isCurrentUser {
        let email = person.url.absoluteString.replacingOccurrences(of: "mailto:", with: "")
        let name = person.name?.contains("@") == false ? person.name! : ""
        if !name.isEmpty { attendees.append(name) } else if !email.isEmpty { attendees.append(email) }
    }
    return ["title": event.title ?? "", "attendees": attendees]
}

/// Every piece of text in an app's windows, read through the Accessibility API, plus the
/// participant tiles (tab groups such as "Name, Computer audio unmuted") with their size:
/// in speaker view and in the minimised window the large tile is the person talking.
func windowText(pid: pid_t, limit: Int = 4000, onlyMeetingWindows: Bool = false)
    -> (lines: [(depth: Int, text: String)], tiles: [String])
{
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 0.4)
    var lines: [(depth: Int, text: String)] = []
    var tiles: [String] = []
    var visited = 0
    func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
    }
    // An unresponsive app must not stall the recorder: give up on a walk after two seconds.
    let deadline = ProcessInfo.processInfo.systemUptime + 2
    func walk(_ element: AXUIElement, _ depth: Int) {
        guard visited < limit, depth < 30, ProcessInfo.processInfo.systemUptime < deadline else { return }
        visited += 1
        let role = attribute(element, kAXRoleAttribute) as? String ?? "?"
        for name in [kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute, kAXHelpAttribute] {
            if let text = attribute(element, name) as? String, !text.isEmpty {
                lines.append((depth, "\(role) \(name.dropFirst(2)): \(text.prefix(200))"))
            }
        }
        if role == "AXTabGroup", let name = attribute(element, kAXDescriptionAttribute) as? String,
            let value = attribute(element, kAXSizeAttribute), CFGetTypeID(value) == AXValueGetTypeID()
        {
            var size = CGSize.zero
            AXValueGetValue(value as! AXValue, .cgSize, &size)
            tiles.append("\(Int(size.width))x\(Int(size.height)) \(name)")
        }
        for child in attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? [] {
            walk(child, depth + 1)
        }
    }
    for window in attribute(app, kAXWindowsAttribute) as? [AXUIElement] ?? [] {
        if onlyMeetingWindows {
            let title = (attribute(window, kAXTitleAttribute) as? String ?? "").lowercased()
            guard meetingTitles.contains(where: { title.contains($0) }) else { continue }
        }
        walk(window, 0)
    }
    return (lines, tiles.sorted())
}

/// Logs what appears and disappears in a meeting app's windows, twice a second, to ui.jsonl.
final class UIWatcher {
    private let queue = DispatchQueue(label: "ui", qos: .utility)
    private let timer: DispatchSourceTimer
    private let handle: FileHandle
    private var last = Set<String>()
    private var lastTiles: [String]?

    init?(pid: pid_t, url: URL, clock: SessionClock, browser: Bool = false) {
        guard AXIsProcessTrusted() else {
            log("speaker names: Accessibility permission is missing")
            return nil
        }
        FileManager.default.createFile(atPath: url.path, contents: nil)
        guard let handle = try? FileHandle(forWritingTo: url) else { return nil }
        self.handle = handle
        timer = DispatchSource.makeTimerSource(queue: queue)
        if browser {
            // Chrome and Electron apps build their web page accessibility tree only on request.
            AXUIElementSetAttributeValue(AXUIElementCreateApplication(pid), "AXManualAccessibility" as CFString, kCFBooleanTrue)
        }
        timer.schedule(deadline: .now(), repeating: browser ? 1.0 : 0.5)
        timer.setEventHandler { [weak self] in
            guard let self, !clock.isPaused else { return }
            let window = windowText(pid: pid, onlyMeetingWindows: browser)
            let now = Set(window.lines.map(\.text))
            let added = now.subtracting(self.last), removed = self.last.subtracting(now)
            guard !added.isEmpty || !removed.isEmpty || window.tiles != self.lastTiles else { return }
            self.last = now
            self.lastTiles = window.tiles
            let seconds = (clock.now() * 100).rounded() / 100
            let entry: [String: Any] = [
                "t": seconds, "add": added.sorted(), "remove": removed.sorted(), "tiles": window.tiles,
            ]
            if let data = try? JSONSerialization.data(withJSONObject: entry) {
                self.handle.write(data)
                self.handle.write(Data([0x0A]))
            }
        }
        timer.resume()
    }

    func stop() {
        timer.cancel()
        queue.sync {}
        try? handle.close()
    }
}

// MARK: - Session clock

/// Seconds of recorded time since the session started. Stands still while the recording is
/// paused, so the paused stretch is cut out of the audio instead of becoming silence.
final class SessionClock {
    private let lock = NSLock()
    private let start = ProcessInfo.processInfo.systemUptime
    private var pausedTotal = 0.0
    private var pausedAt: TimeInterval?

    func now() -> TimeInterval {
        lock.lock(); defer { lock.unlock() }
        return (pausedAt ?? ProcessInfo.processInfo.systemUptime) - start - pausedTotal
    }
    var isPaused: Bool { lock.lock(); defer { lock.unlock() }; return pausedAt != nil }
    var pausedSeconds: TimeInterval {
        lock.lock(); defer { lock.unlock() }
        return pausedTotal + (pausedAt.map { ProcessInfo.processInfo.systemUptime - $0 } ?? 0)
    }
    func pause() { lock.lock(); if pausedAt == nil { pausedAt = ProcessInfo.processInfo.systemUptime }; lock.unlock() }
    func resume() {
        lock.lock()
        if let at = pausedAt { pausedTotal += ProcessInfo.processInfo.systemUptime - at; pausedAt = nil }
        lock.unlock()
    }
}

// MARK: - Track writer

/// Writes one 16 kHz mono WAV. Input may arrive at any rate and channel count; gaps are
/// filled with silence so that file time follows the shared session clock.
final class TrackWriter {
    static let rate = 16000.0
    private var file: FileHandle?
    private var lastSync = 0.0
    private let format = AVAudioFormat(
        commonFormat: .pcmFormatFloat32, sampleRate: TrackWriter.rate, channels: 1,
        interleaved: false)!
    private var converter: AVAudioConverter?
    private var sourceRate = 0.0
    private let clock: SessionClock
    private var written: Int64 = 0
    private var warnedFormat = false
    private(set) var peak: Float = 0

    init(url: URL, clock: SessionClock) throws {
        // A plain WAV written by hand and flushed to disk every few seconds, so that a crash
        // or power loss keeps everything recorded so far. The two length fields in the
        // header are filled in on close; process_meeting.py repairs them after a crash.
        var header = Data("RIFF".utf8)
        func append<T>(_ value: T) { withUnsafeBytes(of: value) { header.append(contentsOf: $0) } }
        append(UInt32(36).littleEndian)
        header.append(Data("WAVEfmt ".utf8))
        append(UInt32(16).littleEndian)
        append(UInt16(1).littleEndian)  // PCM
        append(UInt16(1).littleEndian)  // mono
        append(UInt32(TrackWriter.rate).littleEndian)
        append(UInt32(TrackWriter.rate * 2).littleEndian)
        append(UInt16(2).littleEndian)
        append(UInt16(16).littleEndian)
        header.append(Data("data".utf8))
        append(UInt32(0).littleEndian)
        try header.write(to: url)
        file = try FileHandle(forWritingTo: url)
        file?.seekToEndOfFile()
        self.clock = clock
    }

    func append(_ list: UnsafePointer<AudioBufferList>, _ asbd: AudioStreamBasicDescription) {
        let buffers = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: list))
        guard let first = buffers.first, let data = first.mData, asbd.mSampleRate > 0 else { return }
        guard asbd.mFormatFlags & kAudioFormatFlagIsFloat != 0, asbd.mBitsPerChannel == 32 else {
            if !warnedFormat {
                warnedFormat = true
                log("unsupported sample format, flags \(asbd.mFormatFlags) bits \(asbd.mBitsPerChannel)")
            }
            return
        }
        let channels = max(1, Int(first.mNumberChannels))
        let frames = Int(first.mDataByteSize) / (4 * channels)
        guard frames > 0,
            let sourceFormat = AVAudioFormat(
                commonFormat: .pcmFormatFloat32, sampleRate: asbd.mSampleRate, channels: 1,
                interleaved: false),
            let input = AVAudioPCMBuffer(
                pcmFormat: sourceFormat, frameCapacity: AVAudioFrameCount(frames)),
            let mono = input.floatChannelData?[0]
        else { return }

        let source = data.assumingMemoryBound(to: Float.self)
        for frame in 0..<frames {
            var sum: Float = 0
            for channel in 0..<channels { sum += source[frame * channels + channel] }
            let sample = sum / Float(channels)
            mono[frame] = sample
            peak = max(peak, abs(sample))
        }
        input.frameLength = AVAudioFrameCount(frames)

        var output = input
        if asbd.mSampleRate != TrackWriter.rate {
            if converter == nil || sourceRate != asbd.mSampleRate {
                converter = AVAudioConverter(from: sourceFormat, to: format)
                sourceRate = asbd.mSampleRate
            }
            let capacity = AVAudioFrameCount(Double(frames) * TrackWriter.rate / asbd.mSampleRate) + 64
            guard let converter, let converted = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity)
            else { return }
            var fed = false
            var error: NSError?
            converter.convert(to: converted, error: &error) { _, status in
                if fed {
                    status.pointee = .noDataNow
                    return nil
                }
                fed = true
                status.pointee = .haveData
                return input
            }
            if let error {
                log("convert error: \(error.localizedDescription)")
                return
            }
            output = converted
        }
        guard output.frameLength > 0 else { return }
        pad(until: clock.now(), incoming: Int64(output.frameLength))
        write(output)
    }

    /// Fill with silence up to `time` on the session clock (late starts, device switches, the tail).
    func pad(until time: TimeInterval, incoming: Int64 = 0) {
        let expected = Int64(time * TrackWriter.rate) - incoming
        var gap = expected - written
        if written > 0 && incoming > 0 && gap < 8000 { return }
        while gap > 0 {
            let chunk = AVAudioFrameCount(min(gap, 16000))
            guard let silence = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: chunk) else { return }
            silence.frameLength = chunk
            memset(silence.floatChannelData![0], 0, Int(chunk) * 4)
            write(silence)
            gap -= Int64(chunk)
        }
    }

    /// Finalises the WAV header.
    func close() {
        guard let file else { return }
        let bytes = UInt32(truncatingIfNeeded: written * 2)
        for (offset, value) in [(UInt64(4), bytes &+ 36), (UInt64(40), bytes)] {
            file.seek(toFileOffset: offset)
            withUnsafeBytes(of: value.littleEndian) { file.write(Data($0)) }
        }
        try? file.close()
        self.file = nil
    }

    private func write(_ buffer: AVAudioPCMBuffer) {
        guard let file, let samples = buffer.floatChannelData?[0] else { return }
        let count = Int(buffer.frameLength)
        var data = Data(count: count * 2)
        data.withUnsafeMutableBytes { raw in
            let out = raw.bindMemory(to: Int16.self)
            for index in 0..<count {
                out[index] = Int16(max(-1, min(1, samples[index])) * 32767).littleEndian
            }
        }
        file.write(data)
        written += Int64(count)
        let now = ProcessInfo.processInfo.systemUptime
        if now - lastSync > 5 {
            lastSync = now
            file.synchronizeFile()
        }
    }
}

// MARK: - Capture

/// An IOProc on one device, feeding a TrackWriter on a private queue.
final class DeviceCapture {
    private(set) var device: AudioObjectID = 0
    private var procID: AudioDeviceIOProcID?
    private var tapID: AudioObjectID = 0
    private var ownsDevice = false
    private(set) var outputDevice: AudioObjectID = 0
    let queue: DispatchQueue
    let writer: TrackWriter

    init(writer: TrackWriter, label: String) {
        self.writer = writer
        queue = DispatchQueue(label: label)
    }

    /// Record a physical input device.
    func startMicrophone(_ input: AudioObjectID) -> Bool {
        guard
            let asbd = getValue(
                input, kAudioDevicePropertyStreamFormat, AudioStreamBasicDescription(),
                scope: kAudioObjectPropertyScopeInput)
        else {
            log("microphone: no input format on device \(input)")
            return false
        }
        return run(on: input, asbd: asbd)
    }

    /// Record everything the Mac plays, through a process tap on a private aggregate device.
    func startSystemAudio() -> Bool {
        guard let output = defaultDevice(kAudioHardwarePropertyDefaultOutputDevice),
            let outputUID = getString(output, kAudioDevicePropertyDeviceUID)
        else {
            log("system audio: no default output device")
            return false
        }
        let description = CATapDescription(monoGlobalTapButExcludeProcesses: [])
        description.uuid = UUID()
        description.name = "MeetingTranscriber"
        description.isPrivate = true
        description.muteBehavior = .unmuted
        var tap = AudioObjectID(0)
        var status = AudioHardwareCreateProcessTap(description, &tap)
        guard status == noErr else {
            log("system audio: tap creation failed (\(status))")
            return false
        }
        tapID = tap
        let aggregate: [String: Any] = [
            kAudioAggregateDeviceNameKey: "MeetingTranscriber",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceMainSubDeviceKey: outputUID,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID]],
            kAudioAggregateDeviceTapListKey: [
                [
                    kAudioSubTapDriftCompensationKey: true,
                    kAudioSubTapUIDKey: description.uuid.uuidString,
                ]
            ],
        ]
        var aggregateID = AudioObjectID(0)
        status = AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &aggregateID)
        guard status == noErr else {
            log("system audio: aggregate device failed (\(status))")
            stop()
            return false
        }
        ownsDevice = true
        device = aggregateID
        outputDevice = output
        guard let asbd = getValue(tap, kAudioTapPropertyFormat, AudioStreamBasicDescription()) else {
            log("system audio: no tap format")
            stop()
            return false
        }
        return run(on: aggregateID, asbd: asbd)
    }

    private func run(on target: AudioObjectID, asbd: AudioStreamBasicDescription) -> Bool {
        device = target
        let writer = self.writer
        var newProc: AudioDeviceIOProcID?
        var status = AudioDeviceCreateIOProcIDWithBlock(&newProc, target, queue) {
            _, input, _, _, _ in
            writer.append(input, asbd)
        }
        guard status == noErr, let newProc else {
            log("capture: IOProc failed (\(status)) on device \(target)")
            stop()
            return false
        }
        procID = newProc
        status = AudioDeviceStart(target, newProc)
        guard status == noErr else {
            log("capture: start failed (\(status)) on device \(target)")
            stop()
            return false
        }
        return true
    }

    func stop() {
        if let procID {
            AudioDeviceStop(device, procID)
            AudioDeviceDestroyIOProcID(device, procID)
        }
        procID = nil
        if ownsDevice { AudioHardwareDestroyAggregateDevice(device) }
        ownsDevice = false
        if tapID != 0 { AudioHardwareDestroyProcessTap(tapID) }
        tapID = 0
        device = 0
        outputDevice = 0
        queue.sync {}  // let queued buffers finish
    }
}

// MARK: - Recording session

final class Session {
    let directory: URL
    let startDate = Date()
    let clock = SessionClock()
    let app: String
    let manual: Bool
    let event = currentEvent()
    private var system: DeviceCapture?
    private var microphone: DeviceCapture?
    private var ui: UIWatcher?

    let consent: String

    init(app: String, manual: Bool, consent: String) throws {
        self.app = app
        self.manual = manual
        self.consent = consent
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd_HHmmss"
        directory = recordingsDir.appendingPathComponent(formatter.string(from: startDate))
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        // Lets process_meeting.py finish this recording if the app never gets to finish().
        let iso = ISO8601DateFormatter()
        iso.timeZone = .current
        var begun: [String: Any] = [
            "start": iso.string(from: startDate), "app": app, "trigger": manual ? "manual" : "auto",
            "consent": consent,
        ]
        if let event {
            begun["calendar"] = event
            log("calendar: \(event["title"] as? String ?? "")")
        }
        try JSONSerialization.data(withJSONObject: begun).write(to: directory.appendingPathComponent("start.json"))
        system = DeviceCapture(
            writer: try TrackWriter(
                url: directory.appendingPathComponent("system.wav"), clock: clock),
            label: "system")
        microphone = DeviceCapture(
            writer: try TrackWriter(
                url: directory.appendingPathComponent("mic.wav"), clock: clock),
            label: "mic")
        if system?.startSystemAudio() != true { log("system audio is not being recorded") }
    }

    /// Recorded time; the clock stands still while paused.
    var duration: TimeInterval { clock.now() }
    var paused: Bool { clock.isPaused }

    /// Stops both captures and the clock; nothing is recorded until resume().
    func pause() {
        guard !paused else { return }
        clock.pause()
        system?.stop()
        microphone?.stop()
        log("recording paused")
    }

    /// The captures restart on the next follow(), which the app calls every second.
    func resume() {
        guard paused else { return }
        clock.resume()
        log("recording resumed")
    }

    /// Start logging the meeting app's window text, if the app is one that shows speakers.
    func watchUI(bundleID: String?) {
        guard ui == nil, let app = meetingApp(using: bundleID) else { return }
        ui = UIWatcher(
            pid: app.processIdentifier, url: directory.appendingPathComponent("ui.jsonl"),
            clock: clock, browser: browsers.contains(app.bundleIdentifier ?? ""))
        if ui != nil { log("speaker names: watching \(app.bundleIdentifier ?? "?")") }
    }

    /// Follow the input device the meeting app uses and the current output device.
    /// `capture` is false while you are muted in the meeting app: the microphone track then
    /// gets silence, so nothing you say while muted reaches the transcript.
    func follow(input wanted: AudioObjectID?, capture: Bool = true) {
        if paused { return }
        if let microphone, !capture {
            if microphone.device != 0 {
                microphone.stop()
                log("microphone: paused while muted")
            }
        } else if let microphone {
            let target = wanted ?? defaultDevice(kAudioHardwarePropertyDefaultInputDevice)
            if let target, target != microphone.device {
                microphone.stop()
                if microphone.startMicrophone(target) {
                    let name = getString(target, kAudioObjectPropertyName) ?? "?"
                    log("microphone: recording \(name)")
                }
            }
        }
        if let system, let output = defaultDevice(kAudioHardwarePropertyDefaultOutputDevice),
            output != system.outputDevice
        {
            system.stop()
            if system.startSystemAudio() { log("system audio: tap running") }
        }
    }

    /// Stops both captures, closes the files and writes meta.json.
    func finish() {
        let end = clock.now()
        let pausedSeconds = clock.pausedSeconds
        ui?.stop()
        ui = nil
        var peaks: [String: Float] = [:]
        for (name, capture) in [("system", system), ("mic", microphone)] {
            guard let capture else { continue }
            capture.stop()
            capture.queue.sync {
                capture.writer.pad(until: end)
                capture.writer.close()
            }
            peaks[name] = capture.writer.peak
        }
        system = nil
        microphone = nil
        let iso = ISO8601DateFormatter()
        iso.timeZone = .current
        var meta: [String: Any] = [
            "start": iso.string(from: startDate),
            "end": iso.string(from: Date()),
            "duration_seconds": Int(end),
            "paused_seconds": Int(pausedSeconds),
            "app": app,
            "trigger": manual ? "manual" : "auto",
            "consent": consent,
            "peak_system": peaks["system"] ?? 0,
            "peak_mic": peaks["mic"] ?? 0,
        ]
        if let event { meta["calendar"] = event }
        if let data = try? JSONSerialization.data(withJSONObject: meta, options: [.prettyPrinted]) {
            try? data.write(to: directory.appendingPathComponent("meta.json"))
        }
    }
}

// MARK: - Recording bar

/// A small floating bar at the top of the screen. While recording it shows a pulsing red dot,
/// the time recorded, Pause/Resume and Stop; afterwards it says the notes are being written
/// and then offers to open them. Hidden from screen sharing, like the prompt.
final class RecordingBar {
    var onPause: () -> Void = {}
    var onStop: () -> Void = {}
    var onOpen: (String) -> Void = { _ in }
    var onHide: () -> Void = {}
    private var panel: NSPanel?
    private let dot = NSView()
    private let label = NSTextField(labelWithString: "")
    private let first = NSButton(title: "", target: nil, action: nil)
    private let second = NSButton(title: "", target: nil, action: nil)
    private let close = NSButton(title: "", target: nil, action: nil)
    private var mode = ""
    private var readyID = ""
    private var blink = false
    private let size = NSSize(width: 462, height: 46)

    private func build() -> NSPanel {
        if let panel { return panel }
        let panel = NSPanel(
            contentRect: NSRect(origin: .zero, size: size),
            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.level = .statusBar
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.sharingType = .none
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        let card = NSVisualEffectView(frame: NSRect(origin: .zero, size: size))
        card.material = .hudWindow
        card.state = .active
        card.blendingMode = .behindWindow
        card.wantsLayer = true
        card.layer?.cornerRadius = size.height / 2
        card.layer?.masksToBounds = true
        card.layer?.borderWidth = 1.5
        panel.contentView = card
        dot.frame = NSRect(x: 18, y: 16, width: 14, height: 14)
        dot.wantsLayer = true
        dot.layer?.cornerRadius = 7
        label.frame = NSRect(x: 42, y: 13, width: 196, height: 20)
        label.font = .monospacedDigitSystemFont(ofSize: 14, weight: .semibold)
        label.lineBreakMode = .byTruncatingTail
        first.frame = NSRect(x: 242, y: 8, width: 92, height: 30)
        second.frame = NSRect(x: 334, y: 8, width: 84, height: 30)
        for button in [first, second] {
            button.bezelStyle = .rounded
            button.controlSize = .large
            button.target = self
        }
        first.action = #selector(firstClicked)
        second.action = #selector(secondClicked)
        close.frame = NSRect(x: 424, y: 11, width: 26, height: 24)
        close.bezelStyle = .circular
        close.image = NSImage(systemSymbolName: "xmark", accessibilityDescription: "Hide the bar")
        close.toolTip = "Hide this bar for this meeting (Pause and Stop stay in the menu bar icon)"
        close.target = self
        close.action = #selector(closeClicked)
        for view in [dot, label, first, second, close] { card.addSubview(view) }
        if let screen = NSScreen.main?.visibleFrame {
            panel.setFrameTopLeftPoint(NSPoint(x: screen.midX - size.width / 2, y: screen.maxY - 8))
        }
        self.panel = panel
        return panel
    }

    private func show(_ color: NSColor) {
        let panel = build()
        dot.layer?.backgroundColor = color.cgColor
        (panel.contentView as? NSVisualEffectView)?.layer?.borderColor = color.withAlphaComponent(0.8).cgColor
        if !panel.isVisible { panel.orderFrontRegardless() }
    }

    func showRecording(app: String, seconds: Int, paused: Bool) {
        let time = String(format: "%d:%02d:%02d", seconds / 3600, seconds / 60 % 60, seconds % 60)
        if paused {
            show(.systemOrange)
            dot.alphaValue = 1
            label.stringValue = "Paused · \(time)"
        } else {
            show(.systemRed)
            blink.toggle()
            dot.alphaValue = blink ? 1 : 0.35
            label.stringValue = "REC \(app) · \(time)"
        }
        label.textColor = paused ? .systemOrange : .labelColor
        first.title = paused ? "Resume" : "Pause"
        first.bezelColor = paused ? .systemRed : nil
        second.title = "Stop"
        first.isHidden = false
        second.isHidden = false
        close.isHidden = false
        mode = "recording"
    }

    func showWriting() {
        show(.systemBlue)
        dot.alphaValue = 1
        label.textColor = .labelColor
        label.stringValue = "Writing up the notes…"
        first.isHidden = true
        second.title = "Hide"
        second.isHidden = false
        close.isHidden = true
        mode = "writing"
    }

    func showReady(title: String, id: String) {
        show(.systemGreen)
        dot.alphaValue = 1
        label.textColor = .labelColor
        label.stringValue = "Notes ready: \(title)"
        label.toolTip = title
        first.title = "Open notes"
        first.bezelColor = .systemGreen
        first.isHidden = false
        second.title = "Close"
        second.isHidden = false
        close.isHidden = true
        readyID = id
        mode = "ready"
    }

    func showFailed(_ message: String) {
        show(.systemOrange)
        dot.alphaValue = 1
        label.stringValue = message
        first.title = "Details"
        first.bezelColor = nil
        first.isHidden = false
        second.title = "Close"
        second.isHidden = false
        close.isHidden = true
        readyID = ""
        mode = "ready"
    }

    func hide() {
        panel?.orderOut(nil)
        mode = ""
    }

    @objc private func firstClicked() {
        if mode == "recording" { onPause() } else if mode == "ready" { onOpen(readyID); hide() }
    }

    @objc private func closeClicked() { hide(); onHide() }

    @objc private func secondClicked() {
        if mode == "recording" { onStop() } else { hide() }
    }
}

// MARK: - App

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private var config = Config.load()
    private var configStamp: Date?
    private let statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let statusLine = NSMenuItem(title: "Idle", action: nil, keyEquivalent: "")
    private let toggleItem = NSMenuItem(title: "Start Recording", action: #selector(toggleRecording), keyEquivalent: "r")
    private let pauseItem = NSMenuItem(title: "Pause Recording", action: #selector(togglePause), keyEquivalent: "p")
    private let autoItem = NSMenuItem(title: "Auto-detect Meetings", action: #selector(toggleAuto), keyEquivalent: "")
    private let bar = RecordingBar()
    private let barItem = NSMenuItem(title: "Show Recording Bar", action: #selector(toggleBar), keyEquivalent: "")
    private let notesItem = NSMenuItem(title: "Open Latest Notes", action: #selector(openLatestNotes), keyEquivalent: "")
    private var barHiddenThisMeeting = false
    private var latestNotes: String?
    private var liveWritten = ""
    private var session: Session?
    private var micBusySince: TimeInterval?
    private var micFreeSince: TimeInterval?
    private var pending = 0
    private var prompt: NSPanel?
    private var promptApp = ""
    private var promptTimer: Timer?
    private var declined = false   // "Not this one" was clicked for the meeting in progress
    private var lastResult = ""
    private let processing = DispatchQueue(label: "processing")

    func applicationDidFinishLaunching(_ notification: Notification) {
        try? FileManager.default.createDirectory(at: recordingsDir, withIntermediateDirectories: true)
        log("launched, repo \(config.repoDir), auto-detect \(config.autoDetect)")

        let menu = NSMenu()
        menu.delegate = self
        statusLine.isEnabled = false
        menu.addItem(statusLine)
        menu.addItem(.separator())
        for item in [toggleItem, pauseItem, autoItem, barItem, notesItem] {
            item.target = self
            menu.addItem(item)
        }
        menu.addItem(.separator())
        menu.addItem(item("Open Dashboard", #selector(openDashboard)))
        menu.addItem(item("Open Transcripts Folder", #selector(openTranscripts)))
        menu.addItem(item("Open Settings File", #selector(openConfig)))
        menu.addItem(item("Open Log", #selector(openLog)))
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "Quit", action: #selector(quit), keyEquivalent: "q"))
        statusItem.menu = menu
        refresh()

        let center = DistributedNotificationCenter.default()
        center.addObserver(self, selector: #selector(remoteStart), name: startNote, object: nil)
        center.addObserver(self, selector: #selector(remoteStop), name: stopNote, object: nil)
        center.addObserver(self, selector: #selector(dumpUI), name: dumpNote, object: nil)
        center.addObserver(self, selector: #selector(remotePause), name: pauseNote, object: nil)
        center.addObserver(self, selector: #selector(remoteResume), name: resumeNote, object: nil)
        bar.onPause = { [weak self] in self?.togglePause() }
        bar.onStop = { [weak self] in self?.stopRecording(reason: "stopped from the recording bar") }
        bar.onOpen = { [weak self] id in self?.openNotes(id) }
        bar.onHide = { [weak self] in
            self?.barHiddenThisMeeting = true
            log("recording bar hidden for this meeting")
        }

        // Needed to read who is talking from the meeting app's window.
        let prompt = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
        log("accessibility permission: \(AXIsProcessTrustedWithOptions(prompt) ? "granted" : "MISSING")")

        // Ask for both permissions up front, not in the middle of the first meeting.
        AVCaptureDevice.requestAccess(for: .audio) { granted in
            log("microphone permission: \(granted ? "granted" : "DENIED")")
        }
        // Calendar: names each recording after the event happening at the time.
        calendarStore.requestFullAccessToEvents { granted, _ in
            log("calendar permission: \(granted ? "granted" : "not granted (recordings keep the app name)")")
            if granted {
                let sources = Set(calendarStore.calendars(for: .event).map { $0.source.title })
                log("calendar: reading \(calendarStore.calendars(for: .event).count) calendars from \(sources.sorted().joined(separator: ", "))")
            }
        }
        let marker = supportDir.appendingPathComponent(".asked-system-audio")
        if !FileManager.default.fileExists(atPath: marker.path) {
            let probe = DeviceCapture(
                writer: try! TrackWriter(
                    url: FileManager.default.temporaryDirectory.appendingPathComponent("mt-probe.wav"),
                    clock: SessionClock()),
                label: "probe")
            if probe.startSystemAudio() {
                DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                    probe.stop()
                    probe.writer.close()
                    FileManager.default.createFile(atPath: marker.path, contents: nil)
                }
            }
        }

        Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.tick() }
        enqueue(nil)  // finish anything left over from a crash or reboot
    }

    private func item(_ title: String, _ action: Selector) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
        item.target = self
        return item
    }

    func menuWillOpen(_ menu: NSMenu) { refresh() }

    // MARK: State machine

    private func tick() {
        // Pick up settings changed in the dashboard or the settings file without a restart.
        let stamp = (try? FileManager.default.attributesOfItem(atPath: configURL.path))?[.modificationDate] as? Date
        if stamp != configStamp {
            if configStamp != nil { log("settings reloaded") }
            configStamp = stamp
            config = Config.load()
        }
        let now = ProcessInfo.processInfo.systemUptime
        let users = micUsers(ignoring: config.ignoreBundleIDs)
        if users.isEmpty {
            micBusySince = nil
            declined = false
            closePrompt()
            if micFreeSince == nil { micFreeSince = now }
        } else {
            micFreeSince = nil
            if micBusySince == nil {
                micBusySince = now
                log("call audio in use by \(users.map(\.bundleID).joined(separator: ", "))")
            }
        }

        if let session {
            let speaking = users.first(where: \.input)
            session.follow(input: speaking?.device, capture: session.manual || speaking != nil)
            let quiet = micFreeSince.map { now - $0 } ?? 0
            if !session.manual && quiet >= config.stopGrace {
                stopRecording(reason: "call ended")
            } else if session.duration >= config.maxMeeting {
                stopRecording(reason: "maximum length reached")
            }
        } else if config.autoDetect, let since = micBusySince, let user = users.first,
            now - since >= (user.input ? config.startDelay : max(config.startDelay, 4))
        {
            if !config.askFirst {
                startDetected(user, consent: config.consentPrompt ? "not asked (askBeforeRecording is off)" : "")
            } else if prompt == nil && !declined {
                showPrompt(app: friendlyName(user.bundleID))
            }
        }
        refresh()
    }

    private func startDetected(_ user: MicUser, consent: String) {
        startRecording(app: friendlyName(user.bundleID), manual: false, consent: consent)
        session?.follow(input: user.device, capture: user.input)
        session?.watchUI(bundleID: user.bundleID)
    }

    // MARK: Approval prompt

    /// A floating card in the top right corner. It records when Record now is clicked or the
    /// countdown runs out; Don't record leaves this meeting alone.
    private func showPrompt(app: String) {
        let ask = config.consentPrompt
        let size = ask ? NSSize(width: 380, height: 150) : NSSize(width: 360, height: 128)
        let top: CGFloat = ask ? 22 : 0
        let panel = NSPanel(
            contentRect: NSRect(origin: .zero, size: size),
            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.level = .statusBar
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.sharingType = .none  // not visible to others when the screen is shared
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]

        let card = NSVisualEffectView(frame: NSRect(origin: .zero, size: size))
        card.material = .popover
        card.state = .active
        card.blendingMode = .behindWindow
        card.wantsLayer = true
        card.layer?.cornerRadius = 18
        card.layer?.masksToBounds = true
        card.layer?.borderWidth = 0.5
        card.layer?.borderColor = NSColor.separatorColor.cgColor
        panel.contentView = card

        let icon = NSImageView(frame: NSRect(x: 18, y: 70 + top, width: 40, height: 40))
        icon.image = NSImage(systemSymbolName: "waveform.circle.fill", accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 34, weight: .regular))
        icon.contentTintColor = .systemRed

        let event = (currentEvent()?["title"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        let title = NSTextField(labelWithString: event.map { "\($0) · \(app)" } ?? "\(app) meeting detected")
        title.font = .systemFont(ofSize: 15, weight: .semibold)
        title.frame = NSRect(x: 68, y: 90 + top, width: size.width - 84, height: 20)
        title.lineBreakMode = .byTruncatingTail

        let waits = config.countdown > 0
        let detail = NSTextField(labelWithString: waits ? "" : "Record this meeting?")
        detail.font = .systemFont(ofSize: 12.5)
        detail.textColor = .secondaryLabelColor
        detail.frame = NSRect(x: 68, y: 70 + top, width: size.width - 84, height: 18)

        // Nobody else can tell this app is recording, so the prompt asks for their consent first.
        let consent = NSTextField(wrappingLabelWithString: "Tell everyone and get their OK first. Recording without consent is illegal in many places.")
        consent.font = .systemFont(ofSize: 11.5, weight: .medium)
        consent.textColor = .systemOrange
        consent.frame = NSRect(x: 18, y: 58, width: 344, height: 30)

        let bar = NSProgressIndicator(frame: NSRect(x: 18, y: ask ? 50 : 54, width: size.width - 36, height: 6))
        bar.style = .bar
        bar.controlSize = .small
        bar.isIndeterminate = false
        bar.minValue = 0
        bar.maxValue = max(config.countdown, 1)
        bar.isHidden = !waits

        let skip = NSButton(title: "Don't record", target: self, action: #selector(declineRecording))
        skip.frame = ask ? NSRect(x: 12, y: 10, width: 104, height: 32) : NSRect(x: 14, y: 12, width: 162, height: 32)
        let copy = NSButton(title: "Copy notice", target: self, action: #selector(copyConsentNotice))
        copy.frame = NSRect(x: 118, y: 10, width: 104, height: 32)
        copy.toolTip = "Copies a short message to paste into the meeting chat"
        let record = NSButton(title: ask ? "All agreed: record" : "Record now", target: self, action: #selector(approveRecording))
        record.frame = ask ? NSRect(x: 224, y: 10, width: 144, height: 32) : NSRect(x: 184, y: 12, width: 162, height: 32)
        record.bezelColor = .systemRed
        for button in [skip, copy, record] {
            button.bezelStyle = .rounded
            button.controlSize = .large
        }
        for view in ask ? [icon, title, detail, consent, bar, skip, copy, record] : [icon, title, detail, bar, skip, record] {
            card.addSubview(view)
        }

        if let screen = NSScreen.main?.visibleFrame {
            panel.setFrameTopLeftPoint(NSPoint(x: screen.maxX - size.width - 16, y: screen.maxY - 12))
        }
        panel.alphaValue = 0
        panel.orderFrontRegardless()
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.25
            panel.animator().alphaValue = 1
        }
        prompt = panel
        promptApp = app
        log("asked whether to record (\(app))")

        guard waits else { return }
        let deadline = ProcessInfo.processInfo.systemUptime + config.countdown
        let update = { [weak self] in
            let left = deadline - ProcessInfo.processInfo.systemUptime
            let secs = max(0, Int(left.rounded(.up)))
            detail.stringValue = ask ? "Not recording unless you answer · \(secs) s" : "Recording starts in \(secs) s"
            bar.doubleValue = bar.maxValue - max(0, left)
            if left <= 0 {
                if ask {   // nobody confirmed consent: leave this meeting alone
                    log("no answer, not recording")
                    self?.declineRecording()
                } else {
                    log("no answer, recording")
                    self?.startApproved(consent: "")
                }
            }
        }
        update()
        promptTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { _ in update() }
    }

    private func closePrompt() {
        promptTimer?.invalidate()
        promptTimer = nil
        prompt?.close()
        prompt = nil
    }

    @objc private func approveRecording() {
        log("recording approved")
        startApproved(consent: config.consentPrompt ? "confirmed: you clicked All agreed" : "")
    }

    private func startApproved(consent: String) {
        closePrompt()
        if let user = micUsers(ignoring: config.ignoreBundleIDs).first {
            startDetected(user, consent: consent)
        }
        refresh()
    }

    @objc private func copyConsentNotice() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(config.consentNotice, forType: .string)
        log("consent notice copied")
    }

    @objc private func declineRecording() {
        closePrompt()
        declined = true
        log("recording declined for this meeting")
        refresh()
    }

    private func startRecording(app: String, manual: Bool, consent: String = "started by hand from the menu") {
        guard session == nil else { return }
        closePrompt()
        do {
            session = try Session(app: app, manual: manual, consent: config.consentPrompt ? consent : "")
            barHiddenThisMeeting = false
            if manual {
                session?.follow(input: nil)
                session?.watchUI(bundleID: nil)
            }
            log("recording started (\(manual ? "manual" : "auto"), \(app))")
        } catch {
            log("could not start recording: \(error.localizedDescription)")
        }
        refresh()
    }

    private func stopRecording(reason: String) {
        guard let finished = session else { return }
        session = nil
        micFreeSince = nil
        finished.finish()
        log("recording stopped after \(Int(finished.duration)) s (\(reason))")
        if !finished.manual && !config.askFirst && finished.duration - config.stopGrace < config.minMeeting {
            log("discarded: shorter than \(Int(config.minMeeting)) s")
            bar.hide()
            try? FileManager.default.removeItem(at: finished.directory)
        } else {
            if config.showBar && !barHiddenThisMeeting { bar.showWriting() } else { bar.hide() }
            enqueue(finished.directory)
        }
        refresh()
    }

    /// After a write-up: a card that opens the new notes, or says what went wrong.
    private func showResult(_ directory: URL, display: Bool) {
        let done = directory.appendingPathComponent("done")
        guard let target = (try? String(contentsOf: done, encoding: .utf8))?
            .trimmingCharacters(in: .whitespacesAndNewlines), !target.isEmpty
        else {
            if display { bar.showFailed("Notes failed; audio kept") }
            return
        }
        guard target.hasSuffix(".md") else {   // "empty": no words were heard
            let kept = FileManager.default.fileExists(atPath: directory.appendingPathComponent("keep").path)
            if display { bar.showFailed(kept ? "No words heard; audio kept" : "Nothing was said; no notes") }
            return
        }
        let root = URL(fileURLWithPath: config.transcriptsDir).resolvingSymlinksInPath().path
        let full = URL(fileURLWithPath: target).resolvingSymlinksInPath().path
        let id = full.hasPrefix(root + "/") ? String(full.dropFirst(root.count + 1)) : ""
        var title = URL(fileURLWithPath: target).deletingPathExtension().lastPathComponent
        if let text = try? String(contentsOfFile: target, encoding: .utf8),
            let heading = text.split(separator: "\n").first(where: { $0.hasPrefix("# ") })
        {
            title = String(heading.dropFirst(2))
        }
        latestNotes = id   // the menu's Open Latest Notes, also when the bar is off
        if display { bar.showReady(title: title, id: id) }
        log("notes ready: \(title)")
    }

    private func openNotes(_ id: String) {
        var parts = URLComponents(string: "http://localhost:8377/")!
        if !id.isEmpty { parts.queryItems = [URLQueryItem(name: "open", value: id)] }
        NSWorkspace.shared.open(parts.url!)
    }

    @objc private func togglePause() {
        guard let session else { return }
        if session.paused { session.resume() } else { session.pause() }
        refresh()
    }

    @objc private func remotePause() { session?.pause(); refresh() }
    @objc private func remoteResume() { session?.resume(); refresh() }

    /// live.json tells the dashboard (and other local pages) what is happening, including a pause,
    /// which the audio files alone cannot show.
    private func writeLive() {
        var live: [String: Any] = ["recording": session != nil]
        if let session {
            live["paused"] = session.paused
            live["app"] = session.app
            live["seconds"] = Int(session.duration)
            live["at"] = Int(Date().timeIntervalSince1970)   // fresh every second, even while paused
        }
        guard let data = try? JSONSerialization.data(withJSONObject: live, options: [.sortedKeys]),
            let text = String(data: data, encoding: .utf8), text != liveWritten
        else { return }
        liveWritten = text
        try? data.write(to: liveURL, options: .atomic)
    }

    /// Runs process_meeting.py for one recording, or for everything unfinished when nil.
    private func enqueue(_ directory: URL?) {
        pending += 1
        refresh()
        let script = config.repoDir + "/process_meeting.py"
        processing.async {
            let task = Process()
            task.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            task.arguments = ["python3", script, directory?.path ?? "--recover"]
            var environment = ProcessInfo.processInfo.environment
            environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
            task.environment = environment
            let pipe = Pipe()
            task.standardOutput = pipe
            task.standardError = pipe
            var summary = "could not run \(script)"
            do {
                try task.run()
                let output = String(data: pipe.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
                task.waitUntilExit()
                let lines = output.split(separator: "\n").map(String.init)
                lines.forEach { log("process: \($0)") }
                summary = task.terminationStatus == 0 ? (lines.last ?? "") : "failed, see log"
            } catch {
                log("process: \(error.localizedDescription)")
            }
            DispatchQueue.main.async {
                self.pending -= 1
                if directory != nil || !summary.isEmpty { self.lastResult = summary }
                if let directory, self.session == nil {
                    self.showResult(directory, display: self.config.showBar && !self.barHiddenThisMeeting)
                }
                self.refresh()
            }
        }
    }

    // MARK: Menu

    private func refresh() {
        let symbol: String
        if let session {
            let minutes = Int(session.duration) / 60
            statusLine.title = session.paused ? "Paused \(session.app), \(minutes) min recorded" : "Recording \(session.app), \(minutes) min"
            symbol = session.paused ? "pause.circle.fill" : "record.circle.fill"
        } else if prompt != nil {
            statusLine.title = "\(promptApp) meeting detected, waiting for your answer"
            symbol = "questionmark.circle"
        } else if pending > 0 {
            statusLine.title = "Transcribing…"
            symbol = "ellipsis.circle"
        } else {
            statusLine.title = lastResult.isEmpty ? "Idle" : "Last: \(lastResult)"
            symbol = config.autoDetect ? "waveform.circle" : "waveform.slash"
        }
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: "Meeting Transcriber")
        image?.isTemplate = session == nil
        statusItem.button?.image = image
        statusItem.button?.contentTintColor = session == nil ? nil : (session!.paused ? .systemOrange : .systemRed)
        toggleItem.title = session == nil ? "Start Recording" : "Stop Recording"
        pauseItem.title = session?.paused == true ? "Resume Recording" : "Pause Recording"
        pauseItem.isHidden = session == nil
        if let session {
            if config.showBar && !barHiddenThisMeeting {
                bar.showRecording(app: session.app, seconds: Int(session.duration), paused: session.paused)
            } else {
                bar.hide()
            }
        }
        barItem.state = config.showBar && !(session != nil && barHiddenThisMeeting) ? .on : .off
        notesItem.isHidden = latestNotes == nil
        writeLive()
        autoItem.state = config.autoDetect ? .on : .off
    }

    @objc private func toggleRecording() {
        if session == nil {
            startRecording(app: "Recording", manual: true)
        } else {
            stopRecording(reason: "stopped from menu")
        }
    }

    @objc private func remoteStart() { startRecording(app: "Recording", manual: true) }
    @objc private func remoteStop() { stopRecording(reason: "stopped by command") }

    /// Writes the current window text of every running meeting app to ui-dump.txt.
    @objc private func dumpUI() {
        var out = "accessibility trusted: \(AXIsProcessTrusted())\n"
        for app in NSWorkspace.shared.runningApplications where meetingApps.contains(app.bundleIdentifier ?? "") {
            out += "=== \(app.bundleIdentifier!) pid \(app.processIdentifier)\n"
            for line in windowText(pid: app.processIdentifier).lines {
                out += String(repeating: "  ", count: line.depth) + line.text + "\n"
            }
        }
        try? out.write(to: supportDir.appendingPathComponent("ui-dump.txt"), atomically: true, encoding: .utf8)
        log("wrote ui-dump.txt")
    }

    /// Shows the bar again after × during a meeting; otherwise turns the bar on or off for good.
    @objc private func toggleBar() {
        if session != nil && barHiddenThisMeeting && config.showBar {
            barHiddenThisMeeting = false
        } else {
            config.showBar.toggle()
            saveSetting("showRecordingBar", config.showBar)
            if !config.showBar { bar.hide() }
        }
        refresh()
    }

    @objc private func openLatestNotes() { openNotes(latestNotes ?? "") }

    private func saveSetting(_ key: String, _ value: Any) {
        var json: [String: Any] = [:]
        if let data = try? Data(contentsOf: configURL),
            let existing = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        {
            json = existing
        }
        json[key] = value
        if let data = try? JSONSerialization.data(withJSONObject: json, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: configURL)
        }
    }

    @objc private func toggleAuto() {
        config.autoDetect.toggle()
        var json: [String: Any] = [:]
        if let data = try? Data(contentsOf: configURL),
            let existing = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        {
            json = existing
        }
        json["autoDetect"] = config.autoDetect
        if let data = try? JSONSerialization.data(withJSONObject: json, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: configURL)
        }
        log("auto-detect \(config.autoDetect)")
        refresh()
    }

    @objc private func openDashboard() {
        NSWorkspace.shared.open(URL(string: "http://localhost:8377")!)
    }

    @objc private func openTranscripts() {
        try? FileManager.default.createDirectory(atPath: config.transcriptsDir, withIntermediateDirectories: true)
        NSWorkspace.shared.open(URL(fileURLWithPath: config.transcriptsDir))
    }
    @objc private func openConfig() { NSWorkspace.shared.open(configURL) }
    @objc private func openLog() { NSWorkspace.shared.open(logURL) }

    @objc private func quit() {
        stopRecording(reason: "app quit")
        NSApp.terminate(nil)
    }
}

// `MeetingTranscriber --start` / `--stop` control the running app from a terminal.
let arguments = CommandLine.arguments.dropFirst()
let commands = [
    "--start": startNote, "--stop": stopNote, "--pause": pauseNote, "--resume": resumeNote, "--dump-ui": dumpNote,
]
if let command = arguments.first, let note = commands[command] {
    DistributedNotificationCenter.default().postNotificationName(
        note, object: nil, userInfo: nil,
        deliverImmediately: true)
    exit(0)
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
