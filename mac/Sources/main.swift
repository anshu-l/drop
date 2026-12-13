import AppKit

// `Drop --notify <title> <message>`: used by the server to post a notification as "Drop", then exit.
// No window, no Dock icon, gone in about a second.
let args = CommandLine.arguments
if let i = args.firstIndex(of: "--notify") {
    guard args.count >= i + 3 else { exit(64) }
    exit(Notify.post(title: args[i + 1], body: args[i + 2]))
}

// `Drop --describe`: build the window off screen with the real status and print what it shows (for tests).
if args.contains("--describe") {
    _ = NSApplication.shared
    print(AppDelegate().describe())
    exit(0)
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
