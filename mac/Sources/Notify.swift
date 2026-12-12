// Notifications posted as "Drop" (instead of "Script Editor", which osascript uses).
import AppKit
import UserNotifications

enum Notify {
    /// Exit codes: 0 posted; 2 not decided yet; 4 off in System Settings; 3 timed out; 1 other error.
    /// The server falls back to osascript on anything but 0, so a notification is never lost (FR-15).
    static func post(title: String, body: String) -> Int32 {
        let center = UNUserNotificationCenter.current()
        let done = DispatchSemaphore(value: 0)
        var code: Int32 = 1
        center.getNotificationSettings { settings in
            // Never ask from the background: the permission prompt only appears when the app is opened.
            guard settings.authorizationStatus == .authorized || settings.authorizationStatus == .provisional else {
                code = settings.authorizationStatus == .denied ? 4 : 2
                done.signal()
                return
            }
            let content = UNMutableNotificationContent()
            content.title = title
            content.body = body
            let req = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
            center.add(req) { err in
                code = err == nil ? 0 : 1
                done.signal()
            }
        }
        return done.wait(timeout: .now() + 8) == .timedOut ? 3 : code
    }

    /// Whether notifications from Drop are allowed (for the hint in the window).
    static func allowed(_ done: @escaping (Bool) -> Void) {
        UNUserNotificationCenter.current().getNotificationSettings { s in
            let ok = s.authorizationStatus == .authorized || s.authorizationStatus == .provisional
            DispatchQueue.main.async { done(ok) }
        }
    }

    static func openSettings() {
        let id = Bundle.main.bundleIdentifier ?? ""
        let urls = ["x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=\(id)",
                    "x-apple.systempreferences:com.apple.preference.notifications"]
        for s in urls { if let u = URL(string: s), NSWorkspace.shared.open(u) { return } }
    }

    /// Called when the window opens: asks once; later calls return the saved answer without a prompt.
    static func requestPermission() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound]) { _, _ in }
    }
}
