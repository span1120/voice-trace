import Foundation
import AppKit
import SwiftUI
import WebKit

final class FloatPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

@MainActor
final class FloatPanelController: NSObject {
    private var panel: FloatPanel?
    private var hostView: NSHostingView<FloatContentView>?
    private var currentPort: Int = 0
    private var currentEdition: String = ""

    func show(port: Int, edition: String, version: String) {
        if let panel, currentPort == port, currentEdition == edition {
            panel.orderFrontRegardless()
            return
        }
        close()
        currentPort = port
        currentEdition = edition

        let view = FloatContentView(port: port, edition: edition, version: version) { [weak self] message in
            self?.handle(message)
        }
        let host = NSHostingView(rootView: view)
        host.frame = NSRect(x: 0, y: 0, width: 520, height: 720)
        hostView = host

        let p = FloatPanel(
            contentRect: NSRect(x: 0, y: 0, width: 520, height: 720),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        p.isFloatingPanel = true
        p.level = .floating
        p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        p.hidesOnDeactivate = false
        p.becomesKeyOnlyIfNeeded = false
        p.isMovableByWindowBackground = false
        p.isReleasedWhenClosed = false
        p.backgroundColor = NSColor(srgbRed: 4.0 / 255.0, green: 7.0 / 255.0, blue: 11.0 / 255.0, alpha: 1.0)
        p.isOpaque = true
        p.hasShadow = true
        p.titleVisibility = .hidden
        p.titlebarAppearsTransparent = true
        p.contentView = host
        panel = p
        positionInitial(p)
        p.orderFrontRegardless()
        NSApp.activate(ignoringOtherApps: true)
    }

    private func positionInitial(_ p: NSPanel) {
        guard let screen = NSScreen.main else { p.center(); return }
        let frame = screen.visibleFrame
        let size = p.frame.size
        let x = frame.maxX - size.width - 36
        let y = frame.maxY - size.height - 36
        p.setFrameOrigin(NSPoint(x: max(frame.minX + 12, x), y: max(frame.minY + 12, y)))
    }

    func close() {
        panel?.orderOut(nil)
        panel = nil
        hostView = nil
    }

    private func handle(_ message: [String: Any]) {
        guard let type = message["type"] as? String else { return }
        switch type {
        case "pin":
            let pinned = (message["pinned"] as? Bool) ?? true
            panel?.level = pinned ? .floating : .normal
            sendToPage(["type": "pinState", "pinned": pinned])
        case "resize":
            let w = (message["width"] as? Double) ?? (message["width"] as? NSNumber)?.doubleValue ?? 520
            let h = (message["height"] as? Double) ?? (message["height"] as? NSNumber)?.doubleValue ?? 720
            guard let p = panel, w > 200, h > 200, w < 2000, h < 2000 else { return }
            let old = p.frame
            let newSize = NSSize(width: w, height: h)
            let newOrigin = NSPoint(x: old.origin.x, y: old.maxY - newSize.height)
            p.setFrame(NSRect(origin: newOrigin, size: newSize), display: true)
        case "minimize":
            panel?.orderOut(nil)
        case "close":
            close()
        case "drag":
            if let p = panel, let event = NSApp.currentEvent {
                p.performDrag(with: event)
            }
        case "openBrowser":
            if let s = message["url"] as? String, let u = URL(string: s),
               let scheme = u.scheme?.lowercased(), scheme == "http" || scheme == "https" {
                NSWorkspace.shared.open(u)
            }
        default:
            break
        }
    }

    private func sendToPage(_ object: [String: Any]) {
        guard let webView = findWebView(in: hostView),
              let data = try? JSONSerialization.data(withJSONObject: object),
              let json = String(data: data, encoding: .utf8) else { return }
        webView.evaluateJavaScript("window.__vtHostReceive && window.__vtHostReceive(\(json))", completionHandler: nil)
    }

    private func findWebView(in view: NSView?) -> WKWebView? {
        guard let view else { return nil }
        if let wv = view as? WKWebView { return wv }
        for sub in view.subviews {
            if let found = findWebView(in: sub) { return found }
        }
        return nil
    }
}

struct FloatContentView: View {
    let port: Int
    let edition: String
    let version: String
    let onMessage: ([String: Any]) -> Void

    var body: some View {
        let encoded = version.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? version
        let url = URL(string: "http://127.0.0.1:\(port)/float?embed=1&form=case&v=\(encoded)")!
        WebView(url: url, transparent: false, onMessage: onMessage, onFinishLoad: nil)
            .frame(minWidth: 320, minHeight: 420)
            .background(Color(red: 4.0 / 255.0, green: 7.0 / 255.0, blue: 11.0 / 255.0))
    }
}
