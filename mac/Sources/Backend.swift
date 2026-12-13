// Talks to the Drop server through the Python CLI inside this app (`status --json`, `pair --json`, `config`,
// `unpair`, `doctor`, `setup`, `uninstall`) and launchctl. The app holds no logic of its own about
// transfers, so it can never disagree with the server. The same Python runs the server (decision D-029).
import Foundation

enum Paths {
    static let home = NSHomeDirectory()
    static let dataDir = home + "/Library/Application Support/Drop"
    /// This app's own Python (Contents/Resources/runtime), which also runs the server.
    static let python = (Bundle.main.resourcePath ?? "") + "/runtime/python/bin/python3"
    static let oldRuntime = dataDir + "/app/"  // where Drop 1.0-1.1 kept its server copy
    static let label = "com.drop.server"
    static let plist = home + "/Library/LaunchAgents/\(label).plist"
    static let domain = "gui/\(getuid())"
    static let service = "gui/\(getuid())/\(label)"

    /// The Python the login agent runs (nil: Drop is not set up to start at login).
    static func agentPython() -> String? {
        guard let data = FileManager.default.contents(atPath: plist),
              let p = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              let args = p["ProgramArguments"] as? [String] else { return nil }
        return args.first
    }

    static func resolved(_ path: String) -> String { URL(fileURLWithPath: path).resolvingSymlinksInPath().path }

    static var setup: SetupState {
        guard let py = agentPython() else { return .notSetUp }
        if resolved(py) == resolved(python) { return .ok }
        if !FileManager.default.isExecutableFile(atPath: py) { return .gone(py) }
        if py.hasPrefix(oldRuntime) { return .oldVersion }
        return .otherCopy(appPath(py))
    }

    /// A Drop.app opened from Downloads or a disk image runs from a temporary place (App Translocation):
    /// a login agent pointing there would break. Set Up only from an Applications folder.
    static var inApplications: Bool {
        let p = Bundle.main.bundlePath
        return !p.contains("/AppTranslocation/")
            && (p.hasPrefix("/Applications/") || p.hasPrefix(home + "/Applications/"))
    }

    static func appPath(_ python: String) -> String {
        var url = URL(fileURLWithPath: python)
        while url.path != "/" {
            if url.pathExtension == "app" { return url.path }
            url.deleteLastPathComponent()
        }
        return python
    }
}

enum SetupState: Equatable {
    case ok
    case notSetUp            // first run on this Mac
    case oldVersion          // the login agent runs the server copy that Drop 1.0-1.1 installed
    case gone(String)        // it runs a copy that no longer exists (an app that was moved or deleted)
    case otherCopy(String)   // it runs another Drop.app that still exists
}

struct RunResult {
    let status: Int32
    let out: String
    let err: String
    var ok: Bool { status == 0 }
    var message: String {
        let e = err.trimmingCharacters(in: .whitespacesAndNewlines)
        return e.isEmpty ? out.trimmingCharacters(in: .whitespacesAndNewlines) : e
    }
}

enum Runner {
    /// The same environment the login agent gives the server: a sane PATH plus any DROP_* settings
    /// recorded in its plist, so the CLI reads exactly the configuration the server runs with.
    static func environment() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin:\(Paths.home)/.local/bin"
        if let data = FileManager.default.contents(atPath: Paths.plist),
           let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
           let vars = plist["EnvironmentVariables"] as? [String: String] {
            for (k, v) in vars where k.hasPrefix("DROP_") { env[k] = v }
        }
        return env
    }

    /// Runs a command and waits, at most `timeout` seconds: a child that hangs (e.g. a stat on a dead network
    /// drive) must not freeze the window's refresh forever.
    static func runSync(_ exe: String, _ args: [String], timeout: TimeInterval = 60) -> RunResult {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: exe)
        p.arguments = args
        p.environment = environment()
        if FileManager.default.fileExists(atPath: Paths.dataDir) {
            p.currentDirectoryURL = URL(fileURLWithPath: Paths.dataDir)
        }
        let out = Pipe(), err = Pipe()
        p.standardOutput = out
        p.standardError = err
        p.standardInput = FileHandle.nullDevice
        do { try p.run() } catch { return RunResult(status: -1, out: "", err: error.localizedDescription) }
        var timedOut = false
        let watchdog = DispatchWorkItem { if p.isRunning { timedOut = true; p.terminate() } }
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + timeout, execute: watchdog)
        defer { watchdog.cancel() }
        // Read both pipes at once so a full stderr can never block the child.
        var errData = Data()
        let group = DispatchGroup()
        group.enter()
        DispatchQueue.global(qos: .userInitiated).async {
            errData = err.fileHandleForReading.readDataToEndOfFile()
            group.leave()
        }
        let outData = out.fileHandleForReading.readDataToEndOfFile()
        group.wait()
        p.waitUntilExit()
        if timedOut {
            return RunResult(status: -2, out: "", err: "Drop did not answer within \(Int(timeout)) seconds.")
        }
        return RunResult(status: p.terminationStatus,
                         out: String(decoding: outData, as: UTF8.self),
                         err: String(decoding: errData, as: UTF8.self))
    }

    static func run(_ exe: String, _ args: [String], done: @escaping (RunResult) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let r = runSync(exe, args)
            DispatchQueue.main.async { done(r) }
        }
    }

    /// `python -I -m drop_server ...` (-I: ignore the current folder and Python environment variables).
    /// -B: never write bytecode inside the app (compiled at build time; writing would break its signature).
    static func dropArgs(_ args: [String]) -> [String] { ["-I", "-B", "-m", "drop_server"] + args }

    static func drop(_ args: [String], done: @escaping (RunResult) -> Void) {
        run(Paths.python, dropArgs(args), done: done)
    }

    static func dropSync(_ args: [String]) -> RunResult {
        // Set up waits for launchd and Tailscale; everything else answers in seconds.
        runSync(Paths.python, dropArgs(args), timeout: args.first == "setup" ? 150 : 60)
    }

    static func launchctl(_ args: [String]) -> RunResult { runSync("/bin/launchctl", args) }

    /// GET /api/v1/health on loopback (no token needed). Blocking; call off the main thread.
    static func healthy(port: Int) -> Bool {
        guard let url = URL(string: "http://127.0.0.1:\(port)/api/v1/health") else { return false }
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 2)
        req.httpMethod = "GET"
        let sem = DispatchSemaphore(value: 0)
        var ok = false
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            ok = (resp as? HTTPURLResponse)?.statusCode == 200
            sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + 3)
        return ok
    }
}

// MARK: - Server control (launchd)

enum ServerControl {
    static func isLoaded() -> Bool { Runner.launchctl(["print", Paths.service]).ok }

    static func start() -> RunResult {
        let r = Runner.launchctl(["bootstrap", Paths.domain, Paths.plist])
        if r.ok { return r }
        return Runner.launchctl(["kickstart", "-k", Paths.service])  // already loaded: (re)start it
    }

    static func stop() -> RunResult {
        let r = Runner.launchctl(["bootout", Paths.service])
        // bootout returns before the process has exited; wait so the next status is accurate.
        for _ in 0..<50 {
            if !isLoaded() { break }
            Thread.sleep(forTimeInterval: 0.2)
        }
        return r
    }

    /// The server's process id according to launchd (nil when it is not running).
    static func pid() -> Int? {
        let out = Runner.launchctl(["print", Paths.service]).out
        for line in out.split(separator: "\n") {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("pid = "), let n = Int(t.dropFirst(6)) { return n }
        }
        return nil
    }

    /// Restart and wait until a *new* server process answers. `kickstart -k` returns before the old process
    /// has exited, so a health check alone could be answered by the old one. nil on success, else a reason.
    static func restartAndWait(port: Int, timeout: TimeInterval = 20) -> String? {
        let old = pid()
        let r = isLoaded() ? Runner.launchctl(["kickstart", "-k", Paths.service]) : start()
        let end = Date().addingTimeInterval(timeout)
        while Date() < end {
            if let now = pid(), now != old, Runner.healthy(port: port) {
                // Still the same process a moment later: not crash-looping on the new setting.
                Thread.sleep(forTimeInterval: 1.0)
                if pid() == now, Runner.healthy(port: port) { return nil }
            }
            Thread.sleep(forTimeInterval: 0.3)
        }
        return r.ok ? "Drop did not come back after the restart." : "Drop did not restart: \(r.message)"
    }

    static func waitHealthy(port: Int, _ want: Bool, timeout: TimeInterval = 15) -> Bool {
        let end = Date().addingTimeInterval(timeout)
        while Date() < end {
            if Runner.healthy(port: port) == want { return true }
            Thread.sleep(forTimeInterval: 0.3)
        }
        return false
    }
}

// MARK: - JSON from `drop_server status --json` (snake_case names on purpose: they match the CLI)

struct SetupResult: Decodable {
    let ok: Bool
    let error: String?
    let serve: String?
    let url: String?
}

struct StatusInfo: Decodable {
    let port: Int
    let running: Bool
    let version: String?
    let uptime: Double?
    let error: String?
    let counts: [String: Int]
    let recent: [Transfer]
    let paired_devices: Int
    let destination: Destination
    let config: Settings
    let data_dir: String
    let log_dir: String
    let phone_url: String?
    let key_warning: String?  // a Tailscale key expires within 30 days (or has expired)
    let published: Bool?      // with --url: Drop is published in the tailnet (nil: Tailscale not available)
    let active: Int?          // transfers with progress in the last 2 minutes

    /// Transfers moving right now (an abandoned upload stays "uploading" for days and doesn't count).
    var moving: Int { active ?? ((counts["uploading"] ?? 0) + (counts["verifying"] ?? 0)) }
}

struct Transfer: Decodable {
    let name: String
    let state: String
    let size: Int64
    let final_path: String?
    let reason: String?
    let held: Int?
    let updated_at: Double
}

struct Destination: Decodable {
    let available: Bool
    let free_bytes: Int64
}

struct Settings: Decodable {
    let dest_root: String
    let fallback_root: String
    let day_folders: Bool
    let missing_drive: String
}

struct PairInfo: Decodable {
    let code: String
    let url: String
    let address: String
    let expires_in: Int
}

struct CommandResult: Decodable {
    let ok: Bool
    let error: String?
}
