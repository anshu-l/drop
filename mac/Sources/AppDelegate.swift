// The Drop window. Opened on demand: closing it quits the app (0 MB when not in use). The server keeps
// running under launchd either way; this app only shows its state and runs its commands.
import AppKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, NSTableViewDataSource, NSTableViewDelegate {
    private var window: NSWindow!
    private let width: CGFloat = 640

    // Status
    private let dot = label("●", size: 16, color: .tertiaryLabelColor)
    private let headline = label("Checking Drop…", size: 15, weight: .semibold)
    private let detail = label("", color: .secondaryLabelColor)
    private let spinner = NSProgressIndicator()
    private lazy var startStop = button("Stop", #selector(toggleServer))
    private lazy var restartButton = button("Restart", #selector(restartServer))
    // Phone
    private let address = label("")
    private let paired = label("", color: .secondaryLabelColor)
    private lazy var pairButton = button("Pair a Phone…", #selector(pairPhone))
    private lazy var unpairButton = button("Remove Phones…", #selector(unpairPhones))
    private let notifNote = label("Notifications come from \"Script Editor\": Drop is not allowed to notify yet.",
                                  color: .secondaryLabelColor)
    private lazy var notifButton = button("Allow…", #selector(openNotificationSettings))
    private lazy var notifRow = row([notifNote, notifButton])
    // Folder
    private let folder = label("")
    private let folderNote = label("", color: .secondaryLabelColor)
    private lazy var openFolderButton = button("Open", #selector(openFolder))
    private lazy var changeFolderButton = button("Change…", #selector(changeFolder))
    private lazy var dayFolders = NSButton(checkboxWithTitle: "A new folder for each day (YYYY-MM-DD)",
                                           target: self, action: #selector(toggleDayFolders))
    // Transfers
    private let summary = label("", color: .secondaryLabelColor)
    private let table = NSTableView()
    private let empty = label("Nothing received yet. On the phone: Share → Drop.", color: .secondaryLabelColor)

    private var status: StatusInfo?
    private var phoneURL: String?
    private var timer: Timer?
    private var refreshing = false
    private var refreshQueued: Bool? = nil  // a refresh asked for while one was running (value: withURL)
    private var generation = 0  // bumped by every action; older status results are ignored
    private var busy = false
    private var pairSheet: PairSheet?
    private var pairing = false
    private var statusProblem: String?
    private var textSheet: TextSheet?

    // MARK: - Life cycle

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        buildWindow()
        window.makeKeyAndOrderFront(nil)
        window.layoutIfNeeded()
        table.sizeToFit()  // fit the columns to the visible width
        NSApp.activate(ignoringOtherApps: true)
        Notify.requestPermission()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    // Refresh only while the app is in front: no work at all in the background.
    func applicationDidBecomeActive(_ note: Notification) {
        refresh(withURL: true)
        Notify.allowed { [weak self] ok in self?.notifRow.isHidden = ok }
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.refresh(withURL: false) }
    }

    func applicationDidResignActive(_ note: Notification) {
        timer?.invalidate()
        timer = nil
    }

    // MARK: - Building the UI

    private func button(_ title: String, _ action: Selector) -> NSButton {
        let b = NSButton(title: title, target: self, action: action)
        b.bezelStyle = .rounded
        return b
    }

    private func header(_ s: String) -> NSTextField { label(s, size: 13, weight: .semibold) }

    private func row(_ views: [NSView]) -> NSStackView {
        let s = NSStackView(views: views)
        s.orientation = .horizontal
        s.alignment = .centerY
        s.spacing = 8
        return s
    }

    private func flexible(_ l: NSTextField, truncate: NSLineBreakMode = .byTruncatingMiddle) -> NSTextField {
        l.lineBreakMode = truncate
        l.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        l.setContentHuggingPriority(.defaultLow, for: .horizontal)
        return l
    }

    private func separator() -> NSBox {
        let b = NSBox()
        b.boxType = .separator
        return b
    }

    private func buildWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: 660),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Drop"
        window.minSize = NSSize(width: 520, height: 520)
        window.delegate = self
        window.isReleasedWhenClosed = false

        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        address.isSelectable = true
        folder.isSelectable = true

        let statusText = NSStackView(views: [flexible(headline, truncate: .byTruncatingTail),
                                             flexible(detail, truncate: .byTruncatingTail)])
        statusText.orientation = .vertical
        statusText.alignment = .leading
        statusText.spacing = 2
        let statusRow = row([dot, statusText, spinner, startStop, restartButton])

        let phoneRow = row([pairButton, unpairButton])
        let folderRow = row([flexible(folder), openFolderButton, changeFolderButton])

        // Transfers table (cell-based: the lightest NSTableView).
        // Name takes whatever width is left; the other columns keep their size.
        let columns: [(String, String, CGFloat)] = [("name", "Name", 200), ("state", "State", 120),
                                                     ("size", "Size", 80), ("when", "When", 80)]
        for (id, title, w) in columns {
            let c = NSTableColumn(identifier: NSUserInterfaceItemIdentifier(id))
            c.title = title
            c.width = w
            c.minWidth = id == "name" ? 120 : w
            c.resizingMask = id == "name" ? [.autoresizingMask, .userResizingMask] : [.userResizingMask]
            (c.dataCell as? NSTextFieldCell)?.lineBreakMode = id == "name" ? .byTruncatingMiddle : .byTruncatingTail
            if id == "size" { (c.dataCell as? NSTextFieldCell)?.alignment = .right }
            table.addTableColumn(c)
        }
        table.columnAutoresizingStyle = .firstColumnOnlyAutoresizingStyle
        table.usesAlternatingRowBackgroundColors = true
        table.allowsMultipleSelection = false
        table.dataSource = self
        table.delegate = self
        table.target = self
        table.doubleAction = #selector(revealSelected)
        let scroll = NSScrollView()
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        scroll.hasHorizontalScroller = false
        scroll.borderType = .bezelBorder
        scroll.setContentHuggingPriority(.defaultLow, for: .vertical)
        scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 160).isActive = true

        let bottomRow = row([button("Run Checks…", #selector(runChecks)), button("Open Log", #selector(openLog))])
        let footer = label("Closing this window quits the app. Drop keeps receiving files in the background.",
                           size: 11, color: .tertiaryLabelColor)

        let stack = NSStackView(views: [
            statusRow, notifRow, separator(),
            header("Phone"), flexible(address), flexible(paired), phoneRow, separator(),
            header("Received files"), folderRow, flexible(folderNote, truncate: .byWordWrapping), dayFolders, separator(),
            row([header("Recent transfers"), flexible(summary, truncate: .byTruncatingTail)]), scroll, empty,
            bottomRow, flexible(footer, truncate: .byTruncatingTail),
        ])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 18, left: 20, bottom: 16, right: 20)
        stack.translatesAutoresizingMaskIntoConstraints = false
        stack.setCustomSpacing(14, after: statusRow)
        stack.setCustomSpacing(14, after: phoneRow)
        stack.setCustomSpacing(14, after: dayFolders)

        let content = NSView()
        content.addSubview(stack)
        var cons = [
            stack.topAnchor.constraint(equalTo: content.topAnchor),
            stack.bottomAnchor.constraint(equalTo: content.bottomAnchor),
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            stack.trailingAnchor.constraint(equalTo: content.trailingAnchor),
        ]
        // Full-width rows (minus the insets).
        for v in [statusRow, folderRow, scroll, folderNote, address, paired, bottomRow] as [NSView] {
            cons.append(v.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -40))
        }
        for v in stack.arrangedSubviews where v is NSBox {
            cons.append(v.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -40))
        }
        NSLayoutConstraint.activate(cons)
        window.contentView = content
        window.setFrameAutosaveName("DropMain")
        if !window.setFrameUsingName("DropMain") { window.center() }
        notifRow.isHidden = true
        render()
    }

    private func buildMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem()
        main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Drop", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Drop", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Drop", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let editItem = NSMenuItem()
        main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit

        let winItem = NSMenuItem()
        main.addItem(winItem)
        let win = NSMenu(title: "Window")
        win.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        win.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "Refresh", action: #selector(refreshNow), keyEquivalent: "r")
        winItem.submenu = win
        NSApp.mainMenu = main
    }

    // MARK: - Status

    @objc private func refreshNow() { refresh(withURL: true) }

    private func refresh(withURL: Bool) {
        guard !busy else { return }
        guard Paths.installed else { status = nil; render(); return }
        if refreshing {
            refreshQueued = (refreshQueued ?? false) || withURL
            return
        }
        refreshing = true
        let gen = generation
        Runner.drop(withURL ? ["status", "--json", "--url"] : ["status", "--json"]) { [weak self] r in
            guard let self else { return }
            self.refreshing = false
            defer {
                if let url = self.refreshQueued {
                    self.refreshQueued = nil
                    self.refresh(withURL: url)
                }
            }
            if gen != self.generation { return }  // started before an action finished: stale
            if r.ok, let st = try? JSONDecoder().decode(StatusInfo.self, from: Data(r.out.utf8)) {
                if withURL { self.phoneURL = st.phone_url }
                let before = self.status?.paired_devices
                self.status = st
                if let sheet = self.pairSheet, st.paired_devices > sheet.baseline, before != nil { sheet.paired() }
            } else {
                self.status = nil
                self.statusProblem = String(r.message.prefix(300))
            }
            if self.status != nil { self.statusProblem = nil }
            self.render()
        }
    }

    private func render() {
        let installed = Paths.installed
        let st = status
        let running = st?.running ?? false
        if !installed {
            dot.textColor = .systemOrange
            headline.stringValue = "Drop is not installed on this Mac"
            detail.stringValue = "In Terminal, in the drop folder, run: scripts/install"
        } else if st == nil {
            dot.textColor = .systemOrange
            headline.stringValue = statusProblem == nil ? "Checking Drop…" : "Drop's status is unknown"
            detail.stringValue = statusProblem.map { "Could not read it: \($0)" } ?? ""
        } else if let st {
            dot.textColor = running ? .systemGreen : .systemRed
            headline.stringValue = running ? "Drop is running" : "Drop is stopped"
            if running {
                var bits = ["version \(st.version ?? "?")"]
                if let up = st.uptime { bits.append("up \(duration(up))") }
                if st.active > 0 { bits.append("receiving \(st.active) file\(st.active == 1 ? "" : "s")") }
                detail.stringValue = bits.joined(separator: " · ")
            } else {
                detail.stringValue = "The phone can't send files until Drop is started."
            }
        }
        startStop.title = running ? "Stop" : "Start"
        let canAct = installed && st != nil && !busy
        startStop.isEnabled = canAct
        restartButton.isEnabled = canAct && running
        pairButton.isEnabled = canAct && running
        unpairButton.isEnabled = canAct && (st?.paired_devices ?? 0) > 0
        changeFolderButton.isEnabled = canAct
        dayFolders.isEnabled = canAct

        if let url = phoneURL {
            address.stringValue = "Address for the phone: \(url)"
        } else {
            address.stringValue = st == nil ? "" : "Tailscale is not connected on this Mac (open the Tailscale app)."
        }
        if let st {
            let n = st.paired_devices
            paired.stringValue = n == 0 ? "No phone is paired yet." : "\(n) phone\(n == 1 ? "" : "s") paired."
        } else {
            paired.stringValue = ""
        }

        if let st {
            folder.stringValue = st.config.dest_root
            var note = st.destination.available
                ? "\(bytes(st.destination.free_bytes)) free."
                : (st.config.missing_drive == "hold"
                    ? "The drive is not connected: files are kept safe on the Mac and move there when it returns."
                    : "The drive is not connected: files go to \(st.config.fallback_root) instead.")
            if st.destination.available, st.destination.free_bytes < 2 << 30 { note += " Running low: large files may be refused." }
            folderNote.stringValue = note
            dayFolders.state = st.config.day_folders ? .on : .off
            summary.stringValue = countsText(st.counts)
        } else {
            folder.stringValue = ""
            folderNote.stringValue = ""
            summary.stringValue = ""
        }
        openFolderButton.isEnabled = st != nil
        let rows = st?.recent.count ?? 0
        empty.isHidden = rows > 0 || st == nil
        table.reloadData()
    }

    private func countsText(_ c: [String: Int]) -> String {
        let parts: [(String, String)] = [("uploading", "receiving"), ("verifying", "checking"), ("done", "saved"),
                                          ("already_on_mac", "already on Mac"), ("failed", "failed"), ("expired", "expired")]
        return parts.compactMap { key, word in (c[key] ?? 0) > 0 ? "\(c[key]!) \(word)" : nil }.joined(separator: " · ")
    }

    // MARK: - Table

    func numberOfRows(in tableView: NSTableView) -> Int { status?.recent.count ?? 0 }

    func tableView(_ tableView: NSTableView, objectValueFor column: NSTableColumn?, row: Int) -> Any? {
        guard let t = status?.recent[safe: row], let id = column?.identifier.rawValue else { return nil }
        switch id {
        case "name": return t.name
        case "state": return stateText(t)
        case "size": return bytes(t.size)
        default: return ago(t.updated_at)
        }
    }

    func tableView(_ tableView: NSTableView, toolTipFor cell: NSCell, rect: NSRectPointer, tableColumn: NSTableColumn?,
                   row: Int, mouseLocation: NSPoint) -> String {
        guard let t = status?.recent[safe: row] else { return "" }
        return [t.name, t.final_path, t.reason].compactMap { $0 }.joined(separator: "\n")
    }

    private func stateText(_ t: Transfer) -> String {
        if (t.held ?? 0) != 0 { return "held (drive missing)" }
        switch t.state {
        case "uploading": return "receiving"
        case "verifying": return "checking"
        case "done": return "saved"
        case "already_on_mac": return "already on Mac"
        default: return t.state
        }
    }

    @objc private func revealSelected() {
        guard let t = status?.recent[safe: table.clickedRow], let p = t.final_path,
              FileManager.default.fileExists(atPath: p) else { NSSound.beep(); return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: p)])
    }

    // MARK: - Actions

    private func setBusy(_ on: Bool, _ message: String = "") {
        busy = on
        if on { spinner.startAnimation(nil); detail.stringValue = message } else { spinner.stopAnimation(nil) }
        render()
        if on { detail.stringValue = message }
    }

    /// Run blocking work off the main thread with the UI marked busy, then refresh.
    private func work(_ message: String, _ job: @escaping () -> String?) {
        generation += 1
        setBusy(true, message)
        DispatchQueue.global(qos: .userInitiated).async {
            let problem = job()
            DispatchQueue.main.async {
                self.generation += 1
                self.setBusy(false)
                if let problem { self.alert("Drop", problem) }
                self.refresh(withURL: true)
            }
        }
    }

    private var port: Int { status?.port ?? 8765 }

    @objc private func toggleServer() {
        guard let st = status else { return }
        if st.running {
            let warn = st.active > 0 ? "\n\nA transfer is in progress. It pauses and continues when Drop starts again." : ""
            guard confirm("Stop Drop?", "The phone can't send files until you start Drop again (it also starts "
                          + "when you log in).\(warn)", "Stop") else { return }
            let p = port
            work("Stopping…") {
                let r = ServerControl.stop()
                return ServerControl.waitHealthy(port: p, false, timeout: 10) ? nil : "Drop did not stop: \(r.message)"
            }
        } else {
            let p = port
            work("Starting…") {
                let r = ServerControl.start()
                return ServerControl.waitHealthy(port: p, true) ? nil
                    : "Drop did not start. \(r.message)\n\nSee the log (Open Log) or run the checks."
            }
        }
    }

    @objc private func restartServer() { restart("Restarting…") }

    private func restart(_ message: String) {
        let p = port
        work(message) {
            ServerControl.restartAndWait(port: p).map { "\($0)\n\nSee the log (Open Log) or run the checks." }
        }
    }

    @objc private func pairPhone() {
        guard let st = status, !pairing, pairSheet == nil else { return }
        pairing = true
        Runner.drop(["pair", "--json"]) { [weak self] r in
            guard let self else { return }
            self.pairing = false
            guard r.ok, let info = try? JSONDecoder().decode(PairInfo.self, from: Data(r.out.utf8)) else {
                self.alert("Could not create a pairing code", r.message)
                return
            }
            let sheet = PairSheet(info, baseline: st.paired_devices)
            sheet.onClose = { [weak self] in self?.pairSheet = nil }
            self.pairSheet = sheet
            self.window.beginSheet(sheet.window)
        }
    }

    @objc private func unpairPhones() {
        guard confirm("Remove all paired phones?", "Each phone has to pair again (Pair a Phone…) before it can send "
                      + "files. Drop restarts so the old pairing stops working at once.", "Remove") else { return }
        let p = port
        let running = status?.running ?? false
        work("Removing paired phones…") {
            let r = Runner.dropSync(["unpair"])
            guard r.ok else { return "Could not remove the phones: \(r.message)" }
            // Restart only a running Drop, so cached tokens stop working at once; a stopped one stays stopped.
            guard running else { return nil }
            return ServerControl.restartAndWait(port: p).map { "Phones removed, but: \($0) Click Start." }
        }
    }

    @objc private func openFolder() {
        guard let st = status else { return }
        let path = st.destination.available ? st.config.dest_root : st.config.fallback_root
        try? FileManager.default.createDirectory(atPath: path, withIntermediateDirectories: true)
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }

    @objc private func changeFolder() {
        guard let st = status else { return }
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.allowsMultipleSelection = false
        panel.prompt = "Use This Folder"
        panel.message = "Choose where files from your phone are saved. Desktop, Documents and Downloads can't be used."
        panel.directoryURL = URL(fileURLWithPath: st.config.dest_root).deletingLastPathComponent()
        panel.beginSheetModal(for: window) { [weak self] resp in
            guard resp == .OK, let url = panel.url, let self else { return }
            if url.path == st.config.dest_root { return }
            self.apply("dest_root", url.path, what: "Files from the phone now go to \(url.path).")
        }
    }

    @objc private func toggleDayFolders() {
        guard let st = status else { return }
        let on = dayFolders.state == .on
        if on == st.config.day_folders { return }
        apply("day_folders", on ? "true" : "false", what: nil) { [weak self] in
            self?.dayFolders.state = st.config.day_folders ? .on : .off  // undo the click if it failed
        }
    }

    /// Change one setting through the CLI, then restart Drop so it takes effect.
    private func apply(_ key: String, _ value: String, what: String?, onFail: (() -> Void)? = nil) {
        guard let st = status else { return }
        if st.active > 0, !confirm("Restart Drop now?", "The new setting needs a restart. The transfer in progress "
                                   + "pauses for a few seconds and then continues on its own.", "Restart") {
            onFail?()
            return
        }
        let p = port
        let running = st.running
        work("Saving…") {
            let r = Runner.dropSync(["config", "set", key, value])
            let res = try? JSONDecoder().decode(CommandResult.self, from: Data(r.out.utf8))
            guard r.ok, res?.ok == true else {
                DispatchQueue.main.async { onFail?() }
                return res?.error ?? "Could not save the setting: \(r.message)"
            }
            guard running else { return nil }  // a stopped server reads it when it starts
            return ServerControl.restartAndWait(port: p).map {
                "The setting was saved, but: \($0) Open the log or run the checks; the folder may not be usable."
            }
        }
        _ = what
    }

    @objc private func runChecks() {
        let sheet = TextSheet(title: "Drop checks")
        sheet.set("Running checks… (a few seconds)")
        textSheet = sheet
        window.beginSheet(sheet.window)
        Runner.drop(["doctor"]) { r in
            // doctor exits 1 when it finds a problem; its report is the useful part either way.
            sheet.set(r.out.isEmpty ? r.message : r.out + (r.err.isEmpty ? "" : "\n" + r.err))
        }
    }

    @objc private func openNotificationSettings() {
        Notify.requestPermission()  // shows macOS's prompt if it was never answered
        Notify.openSettings()
    }

    @objc private func openLog() {
        let path = (status?.log_dir ?? Paths.home + "/Library/Logs/Drop") + "/drop.log"
        if FileManager.default.fileExists(atPath: path) {
            NSWorkspace.shared.open(URL(fileURLWithPath: path))
        } else {
            alert("No log yet", "\(path) does not exist yet. It appears once Drop has run.")
        }
    }

    // MARK: - Helpers

    private func alert(_ title: String, _ text: String) {
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        a.beginSheetModal(for: window)
    }

    private func confirm(_ title: String, _ text: String, _ ok: String) -> Bool {
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        a.addButton(withTitle: ok)
        a.addButton(withTitle: "Cancel")
        return a.runModal() == .alertFirstButtonReturn
    }
}

private let byteFormatter: ByteCountFormatter = {
    let f = ByteCountFormatter()
    f.countStyle = .file
    return f
}()

func bytes(_ n: Int64) -> String { byteFormatter.string(fromByteCount: n) }

func duration(_ s: Double) -> String {
    let m = Int(s) / 60
    if m < 1 { return "less than a minute" }
    if m < 60 { return "\(m) min" }
    let h = m / 60
    if h < 48 { return "\(h) h" }
    return "\(h / 24) days"
}

func ago(_ ts: Double) -> String {
    let s = Date().timeIntervalSince1970 - ts
    if s < 60 { return "just now" }
    if s < 3600 { return "\(Int(s / 60)) min ago" }
    if s < 86400 { return "\(Int(s / 3600)) h ago" }
    let f = DateFormatter()
    f.dateStyle = .short
    f.timeStyle = .none
    return f.string(from: Date(timeIntervalSince1970: ts))
}

extension Array {
    subscript(safe i: Int) -> Element? { indices.contains(i) ? self[i] : nil }
}
