import AppKit
import Darwin
import Foundation

/// Runs the Python engine (`python -m app --app`) as a child process, restarts it if it dies, and follows it:
/// status and downloads by polling, what was said (and its translations) over /ws/operator.
/// The bundled engine lives in Contents/Resources/engine with its own Python in Contents/Resources/python.
/// For development, point the app at a checkout instead:
///   defaults write com.hearchurch.HearChurch EngineDir ~/dev/hear-church     (runs it with `uv run`)
@MainActor
final class Engine: ObservableObject {
    enum State: Equatable { case stopped, starting, running, failed(String) }

    @Published private(set) var state: State = .stopped
    @Published private(set) var status: EngineStatus?
    @Published private(set) var packages: [PackageStatus] = []
    @Published private(set) var settings: EngineSettings?
    @Published private(set) var chunks: [Chunk] = []          // newest first, the current (or last) meeting's only
    /// The meeting `chunks` belong to (the engine's id; nil for engines before V3.4, which don't send one).
    @Published private(set) var meetingID: String?
    /// That meeting's translation languages as the engine last reported them: the transcript's columns after it ends.
    @Published private(set) var meetingTargets: [String] = []
    @Published private(set) var log: [LogLine] = []           // newest first
    /// Which languages' downloads to follow (the operator's choice, also during setup).
    var packageLanguages: [String] = [] { didSet { if oldValue != packageLanguages { Task { await refreshPackages() } } } }
    var onRunning: (() -> Void)?
    private(set) var port = 0

    private var process: Process?
    private var wantRunning = false
    private var restarts = 0
    private var pollTask: Task<Void, Never>?
    private var feedTask: Task<Void, Never>?
    private var environment: [String: String] = [:]
    private var launchCount = 0
    private var launchedAt = Date()
    private static let startDeadline: TimeInterval = 90
    static var logURL: URL { AppPaths.logs.appendingPathComponent("engine-output.log") }
    private static var pidURL: URL { AppPaths.home.appendingPathComponent("engine.pid") }

    var baseURL: URL { URL(string: "http://127.0.0.1:\(port)")! }

    // MARK: lifecycle

    func start(environment env: [String: String]) {
        environment = env
        wantRunning = true
        restarts = 0
        launch()
    }

    /// New key or device token: the engine reads them at start, so start it again.
    func restart(environment env: [String: String]) {
        environment = env
        wantRunning = true
        if let p = process, p.isRunning {
            restarts = 0
            p.terminate()   // the termination handler launches it again
        } else {
            restarts = 0
            launch()
        }
    }

    /// Show engine-output.log in Finder.
    static func revealLog() {
        if FileManager.default.fileExists(atPath: logURL.path) {
            NSWorkspace.shared.activateFileViewerSelecting([logURL])
        } else {
            NSWorkspace.shared.open(AppPaths.logs)
        }
    }

    func stop() {
        wantRunning = false
        try? FileManager.default.removeItem(at: Engine.pidURL)
        pollTask?.cancel()
        feedTask?.cancel()
        guard let p = process, p.isRunning else { return }
        p.terminate()
        let pid = p.processIdentifier
        DispatchQueue.global().asyncAfter(deadline: .now() + 5) { if kill(pid, 0) == 0 { kill(pid, SIGKILL) } }
        p.waitUntilExit()
    }

    private func launch() {
        guard let (exe, args, cwd) = Engine.command() else {
            state = .failed("The translation engine is missing from this copy of the app. Download it again.")
            return
        }
        Engine.reapOrphan()   // an engine left behind by a crashed or force-quit app
        port = Engine.freePort()
        let p = Process()
        p.executableURL = exe
        p.arguments = args + ["-m", "app", "--app", "--no-browser", "--port", String(port)]
        p.currentDirectoryURL = cwd
        var env = ProcessInfo.processInfo.environment.filter { !$0.key.hasPrefix("HEARCHURCH_") && $0.key != "ANTHROPIC_API_KEY"
            && $0.key != "CLAUDE_CODE_OAUTH_TOKEN" }
        env["HEARCHURCH_HOME"] = AppPaths.home.path
        env["PYTHONUNBUFFERED"] = "1"
        env["PATH"] = (Bundle.main.resourceURL.map { $0.appendingPathComponent("bin").path + ":" } ?? "")
            + "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env.merge(environment) { _, new in new }
        p.environment = env
        try? FileManager.default.createDirectory(at: AppPaths.logs, withIntermediateDirectories: true)
        launchCount += 1
        let logURL = Engine.logURL
        Engine.trimLog(logURL)
        if !FileManager.default.fileExists(atPath: logURL.path) { FileManager.default.createFile(atPath: logURL.path, contents: nil) }
        if let log = try? FileHandle(forWritingTo: logURL) {
            _ = try? log.seekToEnd()
            let stamp = ISO8601DateFormatter().string(from: Date())
            try? log.write(contentsOf: Data("\n===== \(stamp) launch #\(launchCount) (attempt \(restarts + 1)) =====\n".utf8))
            p.standardOutput = log
            p.standardError = log
        }
        p.terminationHandler = { [weak self] proc in
            Task { @MainActor in self?.exited(proc) }
        }
        do {
            try p.run()
        } catch {
            state = .failed("Could not start the translation engine: \(error.localizedDescription)")
            return
        }
        process = p
        try? "\(p.processIdentifier)".write(to: Engine.pidURL, atomically: true, encoding: .utf8)
        launchedAt = Date()
        state = .starting
        poll()
    }

    private func exited(_ p: Process) {
        guard p === process else { return }
        process = nil
        status = nil
        feedTask?.cancel()
        try? FileManager.default.removeItem(at: Engine.pidURL)
        guard wantRunning else {
            if case .failed = state {} else { state = .stopped }   // keep the reason when it was stopped for failing
            return
        }
        restarts += 1
        if restarts > 5 {
            state = .failed("The translation engine keeps stopping. See logs in ~/Library/Application Support/Hear Church/logs.")
            return
        }
        state = .starting
        let delay = Double(min(30, 2 << restarts))
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(delay))
            if self.wantRunning && self.process == nil { self.launch() }
        }
    }

    // MARK: status, downloads, settings

    private func poll() {
        pollTask?.cancel()
        pollTask = Task { [weak self] in
            var tick = 0
            while !Task.isCancelled {
                guard let self else { return }
                if let s: EngineStatus = await self.get("api/status") {
                    if self.state != .running {
                        self.state = .running
                        self.restarts = 0
                        tick = 0
                        self.follow()
                        await self.loadSettings()
                        self.onRunning?()
                    }
                    if self.status != s {
                        self.status = s
                        self.followMeeting(s)
                    }
                    if tick % 10 == 0 || self.packages.contains(where: { $0.state == "downloading" }) {
                        await self.refreshPackages()
                    }
                    tick += 1
                } else if self.state == .running {
                    self.status = nil   // briefly unreachable
                } else if self.state == .starting, self.process != nil,
                          Date().timeIntervalSince(self.launchedAt) > Engine.startDeadline {
                    self.giveUpStarting()
                    return
                }
                // Once a second during a meeting; every 2 s while idle (nothing changes then); fast while starting.
                let wait: Double = self.state != .running ? 0.5 : (self.status?.pipeline.running == true ? 1 : 2)
                try? await Task.sleep(for: .seconds(wait))
            }
        }
    }

    /// The engine is running but never answered /api/status: stop it and say so.
    private func giveUpStarting() {
        wantRunning = false
        state = .failed("The translation engine did not start within \(Int(Engine.startDeadline)) seconds. Restart it, and if that does not help, show the log.")
        if let p = process, p.isRunning {
            p.terminate()
            let pid = p.processIdentifier
            DispatchQueue.global().asyncAfter(deadline: .now() + 3) { if kill(pid, 0) == 0 { kill(pid, SIGKILL) } }
        }
    }

    func refreshPackages() async {
        guard state == .running else { return }
        let q = packageLanguages.joined(separator: ",")
        if let p: PackageList = await get("api/packages?languages=\(q)"), p.packages != packages { packages = p.packages }
    }

    /// Start downloading whatever these languages still need (speech recognition included).
    func download(_ languages: [String]) async {
        // The reply covers only these languages, while `packages` lists them all: ask again for the whole list.
        let (_, ok) = await send("api/packages/download", ["languages": languages])
        if ok { await refreshPackages() }
    }

    func loadSettings() async {
        if let s: EngineSettings = await get("api/state"), s != settings { settings = s }
    }

    /// Change engine settings (POST /api/settings), e.g. ["audio": ["input_gain": 1.5]].
    @discardableResult
    func set(_ body: [String: Any]) async -> String? {
        let (data, ok) = await send("api/settings", body)
        await loadSettings()
        return ok ? nil : Engine.detail(data)
    }

    func get<T: Decodable>(_ path: String) async -> T? {
        guard port != 0, let url = URL(string: path, relativeTo: baseURL),
              let (data, resp) = try? await URLSession.shared.data(from: url),
              (resp as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return try? JSONDecoder().decode(T.self, from: data)
    }

    @discardableResult
    func post(_ path: String, _ body: [String: Any] = [:]) async -> (ok: Bool, message: String) {
        let (data, ok) = await send(path, body)
        return (ok, Engine.detail(data) ?? "")
    }

    private func send(_ path: String, _ body: Any) async -> (Data, Bool) {
        guard port != 0, let url = URL(string: path, relativeTo: baseURL) else { return (Data(), false) }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        guard let (data, resp) = try? await URLSession.shared.data(for: req) else {
            return (Data(#"{"detail": "The translation engine is not answering."}"#.utf8), false)
        }
        return (data, (resp as? HTTPURLResponse)?.statusCode == 200)
    }

    /// POST any JSON value (e.g. a glossary).
    func postJSON(_ path: String, _ body: Any) async -> (ok: Bool, message: String) {
        let (data, ok) = await send(path, body)
        return (ok, Engine.detail(data) ?? "")
    }

    func getJSON(_ path: String) async -> Any? {
        guard port != 0, let url = URL(string: path, relativeTo: baseURL),
              let (data, _) = try? await URLSession.shared.data(from: url) else { return nil }
        return try? JSONSerialization.jsonObject(with: data)
    }

    private static func detail(_ data: Data) -> String? {
        let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        return json?["detail"] as? String ?? json?["message"] as? String
    }

    // MARK: live feed (/ws/operator)

    private func follow() {
        feedTask?.cancel()
        let url = URL(string: "ws://127.0.0.1:\(port)/ws/operator")!
        feedTask = Task { [weak self] in
            while !Task.isCancelled {
                let ws = URLSession.shared.webSocketTask(with: url)
                ws.resume()
                while !Task.isCancelled {
                    guard let msg = try? await ws.receive() else { break }
                    if case .string(let text) = msg { self?.handle(Data(text.utf8)) }
                }
                ws.cancel(with: .goingAway, reason: nil)
                try? await Task.sleep(for: .seconds(1))
            }
        }
    }

    /// A new meeting: the transcript starts empty, with the new meeting's columns. Old meetings live on only in
    /// their reports.
    private func newMeeting(_ id: String, targets: [String]?) {
        if id != meetingID {
            meetingID = id
            chunks.removeAll()
        }
        if let targets { meetingTargets = targets }
    }

    /// The status names the current (or last) meeting: catches a start whose "meeting" message was missed (the
    /// feed reconnecting), and keeps the columns in step with languages switched on or off during it.
    private func followMeeting(_ s: EngineStatus) {
        guard let id = s.pipeline.meeting_id else { return }
        newMeeting(id, targets: s.pipeline.running ? s.meeting?.targets : nil)
    }

    private func handle(_ data: Data) {
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        switch json["type"] as? String {
        case "meeting":
            guard let id = json["meeting"] as? String else { return }
            newMeeting(id, targets: json["targets"] as? [String])
        case "chunk":
            guard let c = try? JSONDecoder().decode(Chunk.self, from: data) else { return }
            if let m = c.meeting, !m.isEmpty {
                // A line still finishing from an earlier meeting: not part of this transcript.
                if meetingID == nil { meetingID = m } else if m != meetingID { return }
            } else if let first = chunks.first, c.seq < first.seq {
                chunks.removeAll()   // engines before V3.4: numbering started over, so a new meeting started
            }
            if let i = chunks.firstIndex(where: { $0.seq == c.seq }) {
                chunks[i] = c
            } else {
                chunks.insert(c, at: 0)
                if chunks.count > 300 { chunks.removeLast(chunks.count - 300) }
            }
        case "log":
            log.insert(LogLine(level: json["level"] as? String ?? "info", text: json["text"] as? String ?? ""), at: 0)
            if log.count > 200 { log.removeLast() }
        default:
            break
        }
    }

    // MARK: helpers

    /// (executable, leading arguments, working directory)
    private static func command() -> (URL, [String], URL)? {
        if let dev = UserDefaults.standard.string(forKey: "EngineDir"), !dev.isEmpty {
            let dir = URL(fileURLWithPath: (dev as NSString).expandingTildeInPath)
            for uv in ["/opt/homebrew/bin/uv", "/usr/local/bin/uv", NSHomeDirectory() + "/.local/bin/uv"]
            where FileManager.default.isExecutableFile(atPath: uv) {
                return (URL(fileURLWithPath: uv), ["run", "--quiet", "--project", dir.path, "python"], dir)
            }
            return nil
        }
        guard let res = Bundle.main.resourceURL else { return nil }
        let python = res.appendingPathComponent("python/bin/python3")
        let code = res.appendingPathComponent("engine")
        guard FileManager.default.isExecutableFile(atPath: python.path) else { return nil }
        return (python, ["-s", "-B"], code)  // -s: no user site-packages, -B: no .pyc next to the signed code
    }

    /// Keep engine-output.log to about 2 MB (the end of it).
    private static func trimLog(_ url: URL) {
        let limit = 2_000_000
        guard let size = (try? FileManager.default.attributesOfItem(atPath: url.path))?[.size] as? Int, size > limit + 500_000,
              let h = try? FileHandle(forReadingFrom: url) else { return }
        defer { try? h.close() }
        try? h.seek(toOffset: UInt64(size - limit))
        guard let tail = try? h.readToEnd() else { return }
        try? tail.write(to: url, options: .atomic)
    }

    /// If the pid saved by the last launch is still alive and is our Python engine (`-m app`), stop it:
    /// SIGTERM, then SIGKILL after 3 s.
    private static func reapOrphan() {
        defer { try? FileManager.default.removeItem(at: pidURL) }
        guard let text = try? String(contentsOf: pidURL, encoding: .utf8), let pid = pid_t(text.trimmingCharacters(in: .whitespacesAndNewlines)),
              pid > 1, pid != getpid(), kill(pid, 0) == 0 else { return }
        let ps = Process()
        ps.executableURL = URL(fileURLWithPath: "/bin/ps")
        ps.arguments = ["-o", "command=", "-p", String(pid)]
        let out = Pipe()
        ps.standardOutput = out
        ps.standardError = FileHandle.nullDevice
        guard (try? ps.run()) != nil else { return }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        ps.waitUntilExit()
        let cmd = String(decoding: data, as: UTF8.self)
        guard cmd.lowercased().contains("python"), cmd.contains("-m app") else { return }
        kill(pid, SIGTERM)
        for _ in 0..<30 where kill(pid, 0) == 0 { usleep(100_000) }
        if kill(pid, 0) == 0 { kill(pid, SIGKILL); usleep(200_000) }
    }

    private static func freePort() -> Int {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        defer { close(fd) }
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        addr.sin_port = 0
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
        _ = withUnsafeMutablePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, len) }
        }
        _ = withUnsafeMutablePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { getsockname(fd, $0, &len) }
        }
        return Int(UInt16(bigEndian: addr.sin_port))
    }
}

// MARK: - what the engine sends (only the parts the app shows)

struct EngineStatus: Decodable, Equatable {
    struct Pipeline: Decodable, Equatable {
        let running: Bool
        let capturing: Bool?
        let source: String?
        let level_db: Double?
        let stt_ready: Bool?
        let started_at: Double?
        let backlog_s: Double?
        let behind_s: [String: Double]?   // per translation language: its last line's delay behind the speaker
        let last_error: String?
        // V3.4: the operator's live stats (what the old web operator page showed)
        let meeting_id: String?           // the current (or last) meeting; every chunk carries the one it was heard in
        let stt_engine: String?           // "mlx" (Apple Silicon) or "faster-whisper" (Intel)
        let stt_model: String?
        let stt_rtf: Double?              // seconds of work per second of speech (faster-whisper)
        let stt_skipped: Int?             // lines skipped because speech recognition fell behind
        let stt_stepped_down: String?     // why a smaller speech model is used, if it was stepped down
        let queues: [String: Int]?
        let channels: [String: Channel]?
        let meeting_stats: MeetingStats?
    }
    /// One translation language right now.
    struct Channel: Decodable, Equatable {
        struct Tts: Decodable, Equatable { let engine: String?; let voice: String?; let error: String? }
        let backlog_s: Double?            // seconds of voice waiting to be played
        let speed: Double?                // voice speed-up to catch up (1 = normal)
        let condense: Bool?               // translations shortened to catch up
        let queues: [String: Int]?        // lines waiting for translation / voice
        let tts: Tts?
        let listeners: Listeners?         // phones on this Mac (Wi-Fi sharing)
        let underruns: Int?
    }
    /// The meeting so far (app/metrics.py live_stats).
    struct MeetingStats: Decodable, Equatable {
        struct Lang: Decodable, Equatable {
            let lines: Int
            let captioned: Int
            let aired: Int
            let dropped: Int
            let skipped: Int
            let failed: Int
            let merged: Int?
            let sped_up: Int?
            let condensed: Int?
            let engines: [String: Int]?
            let caption_p50: Double?
            let caption_p95: Double?
            let audio_p50: Double?
            let audio_p95: Double?
        }
        let lines: Int
        let skipped: Int
        let failed: Int
        let speech_s: Double
        let stt_ms_p50: Double?
        let in_progress: Int?
        let usage: [String: Double]?
        let langs: [String: Lang]
    }
    struct Translate: Decodable, Equatable {
        struct Claude: Decodable, Equatable { let state: String; let model: String?; let busy_for: Double? }
        let claude: Claude
        let last_error: String?
        let counts: [String: Int]?
    }
    struct Link: Decodable, Equatable {
        let connected: Bool?
        let live: Bool?
        let error: String?
        let notice: String?
        let listeners: Listeners?
        let listeners_by_lang: [String: Listeners]?   // hubs since V3.4
    }
    struct EngineInfo: Decodable, Equatable { let client: Link? }
    struct Listeners: Decodable, Equatable { let stream: Int; let captions: Int }
    struct Switch: Decodable, Equatable { let code: String; let name: String; let on: Bool }
    /// docs/v3-languages.md: the languages spoken at the microphone and the translation languages (listen pills).
    struct Meeting: Decodable, Equatable { let speakers: [String]; let targets: [String] }

    let pipeline: Pipeline
    let translate: [String: Translate]
    let engine: EngineInfo
    let listeners: Listeners
    let listener_url: String?
    let language_switches: [Switch]?
    let sharing: String?
    let claude_access: String?   // "credits": the engine translates through hearchurch.com, no key on this Mac
    let speaker: String?
    let meeting: Meeting?      // engines before V3.1 don't send it
    let source: String?        // the language of the last recognised chunk
    let auto_speakers: [String]?   // speaker languages added in this meeting because they were heard
    let mic_warning: String?   // the engine's sentence when the microphone has gone quiet or away
    let mic_name: String?      // the input the meeting is using
    struct LiveEnglish: Decodable, Equatable { let on: Bool; let sending: Bool; let listeners: Int }
    let live_english: LiveEnglish?   // the room audio to phones on this Wi-Fi; engines before it don't send it
}

struct PackageStatus: Decodable, Equatable, Identifiable {
    let id: String
    let name: String
    let state: String
    let error: String
    let size_mb: Double
    let done_mb: Double
    let frees_mb: Double?   // what removing it would free now; nil when it isn't downloaded, and from an older engine
}

struct PackageList: Decodable, Equatable { let packages: [PackageStatus] }

/// GET /api/state: the settings the operator can change, and what there is to choose from.
struct EngineSettings: Decodable, Equatable {
    struct Settings: Decodable, Equatable {
        struct Audio: Decodable, Equatable {
            let input_device: String; let input_channel: Int; let input_gain: Double; let live_english: Bool?
        }
        struct Tts: Decodable, Equatable { let engine: String; let voice: String; let rate: Int; let volume: Double; let speed: Double? }
        struct Translate: Decodable, Equatable { let claude_model: String }
        struct Voice: Decodable, Equatable { let engine: String; let voice: String; let speed: Double? }
        struct Server: Decodable, Equatable { let sharing: String?; let room: String? }
        struct Stt: Decodable, Equatable { let language: String }
        let languages: [String]
        let audio: Audio
        let tts: Tts
        let translate: Translate
        let voices: [String: Voice]
        let server: Server
        let stt: Stt?
        let meeting: EngineStatus.Meeting?
    }
    struct Device: Decodable, Hashable { let name: String; let channels: Int; let `default`: Bool? }
    struct VoiceOption: Decodable, Hashable { let id: String; let engine: String; let voice: String; let label: String }
    struct Language: Decodable, Hashable { let code: String; let name: String }

    let settings: Settings
    let devices: [Device]
    let voices: [String: [VoiceOption]]         // downloaded, so they can be chosen
    let voice_catalog: [String: [VoiceOption]]  // every voice, downloaded or not, so they can be heard
    let all_languages: [Language]
}

/// One stretch of speech: what was heard and what each language made of it.
struct Chunk: Decodable, Equatable, Identifiable {
    struct Out: Decodable, Equatable {
        let text: String
        let status: String     // pending|captioned|aired|dropped|skipped|failed|merged
        let note: String?
        let caption_lag: Double?   // seconds from the end of the speech to this caption: how far behind it is
        let engine: String?    // "original": pass-through, the speaker spoke this language
        let air_lag: Double?   // … to its voice starting on the phones
        let mt_ms: Double?
        let tts_ms: Double?
        let speed: Double?
        let condensed: Bool?
        var original: Bool { engine == "original" }
    }
    let seq: Int
    let meeting: String?       // the meeting it was heard in (V3.4)
    let audio_dur_s: Double?
    let stt_ms: Double?
    let cut_reason: String?
    let en: String             // what was said, as recognised, in `src`
    let src: String?           // the chunk's language: one of the meeting's speaker languages
    let status: String
    let note: String?
    let wall_time: Double?
    let langs: [String: Out]
    var id: Int { seq }
}

struct LogLine: Identifiable {
    let id = UUID()
    let level: String
    let text: String
}

/// The scrubbed diagnostic log the engine writes for support (app/sharelog.py: logs/shared.log and up to three older
/// files beside it, one JSON object a line: t, lvl, src, msg). Technical only: nothing that was said is in it.
enum DiagnosticLog {
    static func lastDays(_ days: Double) -> [[String: Any]] {
        let since = Date().timeIntervalSince1970 - days * 86400
        let names = ["shared.log.3", "shared.log.2", "shared.log.1", "shared.log"]
        var out: [[String: Any]] = []
        for name in names {
            guard let text = try? String(contentsOf: AppPaths.logs.appendingPathComponent(name), encoding: .utf8) else { continue }
            for line in text.split(separator: "\n") {
                guard let obj = (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any],
                      let t = obj["t"] as? Double, t > since, obj["msg"] is String else { continue }
                out.append(obj)
            }
        }
        return out
    }
}
