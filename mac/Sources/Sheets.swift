// The two sheets: pairing (QR code + 6-digit code) and checks (doctor output).
import AppKit
import CoreImage

func qrImage(_ text: String, size: CGFloat) -> NSImage? {
    guard let filter = CIFilter(name: "CIQRCodeGenerator") else { return nil }
    filter.setValue(Data(text.utf8), forKey: "inputMessage")
    filter.setValue("M", forKey: "inputCorrectionLevel")
    guard let raw = filter.outputImage else { return nil }
    let scale = max(1, (size * 2 / raw.extent.width).rounded(.down))  // whole pixels: sharp edges
    let ci = raw.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
    let rep = NSCIImageRep(ciImage: ci)
    let img = NSImage(size: NSSize(width: size, height: size))
    img.addRepresentation(rep)
    return img
}

func label(_ s: String, size: CGFloat = 13, weight: NSFont.Weight = .regular, color: NSColor = .labelColor) -> NSTextField {
    let l = NSTextField(labelWithString: s)
    l.font = .systemFont(ofSize: size, weight: weight)
    l.textColor = color
    return l
}

func wrapping(_ s: String, width: CGFloat, color: NSColor = .secondaryLabelColor) -> NSTextField {
    let l = NSTextField(wrappingLabelWithString: s)
    l.textColor = color
    l.preferredMaxLayoutWidth = width
    l.widthAnchor.constraint(equalToConstant: width).isActive = true
    return l
}

func vstack(_ views: [NSView], spacing: CGFloat = 10, insets: CGFloat = 20) -> NSStackView {
    let s = NSStackView(views: views)
    s.orientation = .vertical
    s.alignment = .centerX
    s.spacing = spacing
    s.edgeInsets = NSEdgeInsets(top: insets, left: insets, bottom: insets, right: insets)
    s.translatesAutoresizingMaskIntoConstraints = false
    return s
}

func sheetWindow(_ content: NSView, width: CGFloat, height: CGFloat) -> NSWindow {
    let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: height),
                     styleMask: [.titled], backing: .buffered, defer: false)
    w.isReleasedWhenClosed = false
    let root = NSView()
    root.addSubview(content)
    NSLayoutConstraint.activate([
        content.topAnchor.constraint(equalTo: root.topAnchor),
        content.bottomAnchor.constraint(equalTo: root.bottomAnchor),
        content.leadingAnchor.constraint(equalTo: root.leadingAnchor),
        content.trailingAnchor.constraint(equalTo: root.trailingAnchor),
    ])
    w.contentView = root
    return w
}

final class PairSheet: NSObject {
    let window: NSWindow
    let baseline: Int
    private let countdown = label("", color: .secondaryLabelColor)
    private let headline = label("Pair a phone", size: 17, weight: .semibold)
    private var timer: Timer?
    private let expires: Date
    var onClose: (() -> Void)?

    init(_ info: PairInfo, baseline: Int) {
        self.baseline = baseline
        self.expires = Date().addingTimeInterval(TimeInterval(info.expires_in))
        let spaced = info.code.count == 6
            ? "\(info.code.prefix(3)) \(info.code.suffix(3))" : info.code
        let code = label(spaced, size: 40, weight: .bold)
        code.font = .monospacedDigitSystemFont(ofSize: 40, weight: .bold)
        code.isSelectable = true
        var views: [NSView] = [headline]
        let reachable = info.address.hasPrefix("https://")
        if reachable, let img = qrImage(info.url, size: 240) {
            let iv = NSImageView(image: img)
            iv.imageScaling = .scaleProportionallyUpOrDown
            iv.widthAnchor.constraint(equalToConstant: 240).isActive = true
            iv.heightAnchor.constraint(equalToConstant: 240).isActive = true
            views.append(iv)
            views.append(wrapping("Scan the QR code with the phone camera, or type the code in Drop on the phone.", width: 300))
        } else {
            views.append(wrapping("Tailscale is not connected on this Mac, so the QR code would not work. "
                                  + "Type this code in Drop on the phone.", width: 300))
        }
        views.append(code)
        views.append(countdown)
        let done = NSButton(title: "Done", target: nil, action: nil)
        done.keyEquivalent = "\r"
        views.append(done)
        window = sheetWindow(vstack(views, spacing: 12), width: 360, height: reachable ? 520 : 300)
        super.init()
        done.target = self
        done.action = #selector(close)
        tick()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.tick() }
    }

    private func tick() {
        let left = Int(expires.timeIntervalSinceNow)
        if left <= 0 {
            countdown.stringValue = "This code has expired. Close and pair again for a new one."
            timer?.invalidate()
        } else {
            countdown.stringValue = String(format: "Valid for %d:%02d · works once", left / 60, left % 60)
        }
    }

    func paired() {
        timer?.invalidate()
        headline.stringValue = "✓ Phone paired"
        headline.textColor = .systemGreen
        countdown.stringValue = "You can share files to Drop now."
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { [weak self] in self?.close() }
    }

    @objc func close() {
        timer?.invalidate()
        if let parent = window.sheetParent { parent.endSheet(window) }
        onClose?()
    }
}

final class TextSheet: NSObject {
    let window: NSWindow
    private let text = NSTextView()
    private let title: NSTextField

    init(title: String) {
        self.title = label(title, size: 15, weight: .semibold)
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.borderType = .bezelBorder
        scroll.translatesAutoresizingMaskIntoConstraints = false
        text.isEditable = false
        text.font = .monospacedSystemFont(ofSize: 12, weight: .regular)
        text.textContainerInset = NSSize(width: 8, height: 8)
        text.autoresizingMask = [.width]
        text.isVerticallyResizable = true
        scroll.documentView = text
        scroll.widthAnchor.constraint(equalToConstant: 620).isActive = true
        scroll.heightAnchor.constraint(equalToConstant: 380).isActive = true
        let close = NSButton(title: "Close", target: nil, action: nil)
        close.keyEquivalent = "\r"
        window = sheetWindow(vstack([self.title, scroll, close]), width: 660, height: 480)
        super.init()
        close.target = self
        close.action = #selector(dismiss)
    }

    func set(_ s: String) { text.string = s }

    @objc func dismiss() {
        if let parent = window.sheetParent { parent.endSheet(window) }
    }
}
