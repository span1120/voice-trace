import SwiftUI
import AppKit

@main
struct VoiceTraceApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var appDelegate

    var body: some Scene {
        Settings {
            EmptyView()
        }
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let state = AppState()
    private var mainWindow: NSWindow?
    private var statusItem: NSStatusItem?
    private var floatController: FloatPanelController?
    private var pendingFloat: (port: Int, edition: String, version: String)?
    private var didSetup = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        setupStatusItem()
        state.onRequestShowMainWindow = { [weak self] in
            self?.showMainWindow()
        }
        state.onOpenFloat = { [weak self] port, edition in
            self?.openFloat(port: port, edition: edition, version: nil)
        }
        state.onBackendReady = { [weak self] in
            guard let self, let pending = self.pendingFloat else { return }
            self.pendingFloat = nil
            self.openFloat(port: pending.port, edition: pending.edition, version: pending.version)
        }
        showMainWindow()
        state.start()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showMainWindow()
        return true
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        for url in urls { handleVoiceTraceURL(url) }
    }

    func applicationWillTerminate(_ notification: Notification) {
        state.shutdown()
    }

    // MARK: - Main window
    private func makeMainWindow() -> NSWindow {
        let rootView = RootView().environmentObject(state)
        let hosting = NSHostingView(rootView: rootView)
        let w = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1240, height: 840),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        w.title = VTConfig.appName
        w.minSize = NSSize(width: 1000, height: 700)
        w.contentView = hosting
        w.delegate = self
        w.isReleasedWhenClosed = false
        w.setFrameAutosaveName("VoiceTraceMainWindow")
        if !w.setFrameUsingName("VoiceTraceMainWindow") {
            w.center()
        }
        return w
    }

    func showMainWindow() {
        if mainWindow == nil {
            mainWindow = makeMainWindow()
        }
        NSApp.setActivationPolicy(.regular)
        mainWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func hideMainWindowToMenuBar() {
        mainWindow?.orderOut(nil)
        NSApp.setActivationPolicy(.accessory)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        hideMainWindowToMenuBar()
        return false
    }

    // MARK: - Menu bar
    private func setupStatusItem() {
        guard !didSetup else { return }
        didSetup = true
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.button?.image = NSImage(systemSymbolName: "waveform", accessibilityDescription: VTConfig.appName)
        item.button?.image?.isTemplate = true
        item.button?.toolTip = VTConfig.appName
        item.button?.target = self
        item.button?.action = #selector(statusItemClicked(_:))
        item.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        statusItem = item
    }

    @objc private func statusItemClicked(_ sender: Any?) {
        if let event = NSApp.currentEvent, event.type == .rightMouseUp {
            showStatusMenu()
        } else {
            toggleMainWindow()
        }
    }

    private func toggleMainWindow() {
        if let w = mainWindow, w.isVisible {
            hideMainWindowToMenuBar()
        } else {
            showMainWindow()
        }
    }

    private func showStatusMenu() {
        guard let statusItem else { return }
        let menu = NSMenu()
        menu.autoenablesItems = false

        let showItem = NSMenuItem(title: "显示主窗口", action: #selector(menuShowMainWindow), keyEquivalent: "")
        showItem.target = self
        menu.addItem(showItem)

        let floatItem = NSMenuItem(title: "悬浮码表", action: #selector(menuOpenFloat), keyEquivalent: "")
        floatItem.target = self
        floatItem.isEnabled = (state.phase == .ready)
        menu.addItem(floatItem)

        menu.addItem(.separator())

        let header = NSMenuItem(title: "检测版本", action: nil, keyEquivalent: "")
        header.isEnabled = false
        menu.addItem(header)

        for e in Edition.allCases {
            let title: String
            if state.installedEditions.contains(e) {
                title = "切换为\(e.title)"
            } else {
                title = "安装\(e.title)…"
            }
            let item = NSMenuItem(title: title, action: #selector(menuSwitchEdition(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = e.rawValue
            item.state = (state.edition == e && state.phase == .ready) ? .on : .off
            item.isEnabled = (state.phase != .installing)
            menu.addItem(item)
        }

        menu.addItem(.separator())

        let dataItem = NSMenuItem(title: "打开数据目录", action: #selector(menuOpenDataDir), keyEquivalent: "")
        dataItem.target = self
        menu.addItem(dataItem)

        if !state.backendStatus.isEmpty {
            let status = NSMenuItem(title: state.backendStatus, action: nil, keyEquivalent: "")
            status.isEnabled = false
            menu.addItem(status)
        }

        menu.addItem(.separator())

        let quitItem = NSMenuItem(title: "退出\(VTConfig.appName)", action: #selector(menuQuit), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem.menu = menu
        statusItem.button?.performClick(nil)
        statusItem.menu = nil
    }

    @objc private func menuShowMainWindow() {
        showMainWindow()
    }

    @objc private func menuOpenFloat() {
        openFloat(port: state.edition.port, edition: state.edition.rawValue, version: VTConfig.bundledVersion)
    }

    @objc private func menuSwitchEdition(_ sender: NSMenuItem) {
        guard let raw = sender.representedObject as? String, let e = Edition(rawValue: raw) else { return }
        state.switchEdition(e)
    }

    @objc private func menuOpenDataDir() {
        state.openDataDirectory()
    }

    @objc private func menuQuit() {
        state.shutdown()
        NSApp.terminate(nil)
    }

    // MARK: - Floating gauge
    private func openFloat(port: Int, edition: String, version: String?) {
        let ver = version ?? VTConfig.bundledVersion
        let controller = floatController ?? FloatPanelController()
        floatController = controller
        controller.show(port: port, edition: edition, version: ver)
    }

    private func handleVoiceTraceURL(_ url: URL) {
        guard url.scheme?.lowercased() == "voicetrace" else { return }
        let host = (url.host ?? "").lowercased()
        if host == "float" {
            let comps = URLComponents(url: url, resolvingAgainstBaseURL: false)
            let items = comps?.queryItems ?? []
            let port = Int(items.first(where: { $0.name == "port" })?.value ?? "") ?? state.edition.port
            let edition = items.first(where: { $0.name == "edition" })?.value ?? state.edition.rawValue
            let version = items.first(where: { $0.name == "version" })?.value ?? VTConfig.bundledVersion
            if state.phase == .ready {
                openFloat(port: port, edition: edition, version: version)
            } else {
                pendingFloat = (port, edition, version)
                showMainWindow()
            }
        } else if host == "show" {
            showMainWindow()
        }
    }
}

struct RootView: View {
    @EnvironmentObject var state: AppState

    var body: some View {
        ZStack {
            Color(red: 0.03, green: 0.05, blue: 0.08)
                .ignoresSafeArea()
            if state.phase == .ready, let url = state.webURL {
                WebView(url: url)
                    .id("\(state.edition.rawValue)-\(state.pageReloadToken)")
                    .ignoresSafeArea()
            } else {
                OnboardingView()
            }
        }
        .frame(minWidth: 1000, minHeight: 700)
        .preferredColorScheme(.dark)
    }
}
