import Foundation
import AppKit
import Combine

@MainActor
final class AppState: ObservableObject {
    enum Phase: Equatable {
        case deciding
        case onboarding
        case installing
        case starting
        case ready
        case failed
    }

    @Published var phase: Phase = .deciding
    @Published var edition: Edition = .lite
    @Published var installingEdition: Edition = .lite
    @Published var installLog: String = ""
    @Published var failureMessage: String = ""
    @Published var backendStatus: String = ""
    @Published var installedEditions: Set<Edition> = []
    @Published var pageReloadToken: Int = 0
    @Published var canRetryStart: Bool = false

    var onRequestShowMainWindow: (() -> Void)?
    var onOpenFloat: ((Int, String) -> Void)?
    var onBackendReady: (() -> Void)?

    private let backend = BackendManager()
    private var installProcess: Process?
    private var installPipe: Pipe?
    private var installEdition: Edition = .lite
    private let defaultsKey = "vt.selectedEdition"

    init() {
        refreshInstalled()
        backend.onStatus = { [weak self] text in
            DispatchQueue.main.async { self?.backendStatus = text }
        }
        backend.onReady = { [weak self] in
            DispatchQueue.main.async { self?.handleBackendReady() }
        }
        backend.onFailure = { [weak self] msg in
            DispatchQueue.main.async { self?.handleBackendFailure(msg) }
        }
    }

    var webURL: URL? {
        guard phase == .ready else { return nil }
        return URL(string: "http://127.0.0.1:\(edition.port)/")
    }

    var currentRoot: URL {
        VTConfig.appRoot(edition)
    }

    func refreshInstalled() {
        var set = Set<Edition>()
        for e in Edition.allCases {
            if VTConfig.isInstalled(e) { set.insert(e) }
        }
        installedEditions = set
    }

    func start() {
        refreshInstalled()
        let saved = UserDefaults.standard.string(forKey: defaultsKey).flatMap { Edition(rawValue: $0) }
        if let saved, installedEditions.contains(saved) {
            activateEdition(saved)
        } else if let first = Edition.allCases.first(where: { installedEditions.contains($0) }) {
            activateEdition(first)
        } else {
            phase = .onboarding
        }
    }

    func activateEdition(_ e: Edition) {
        backend.stop()
        edition = e
        UserDefaults.standard.set(e.rawValue, forKey: defaultsKey)
        refreshInstalled()
        guard installedEditions.contains(e) else {
            phase = .onboarding
            return
        }
        applyBundleSourceIfNewer(e)
        canRetryStart = false
        phase = .starting
        backendStatus = "正在启动\(e.title)检测引擎…"
        backend.start(edition: e, root: VTConfig.appRoot(e))
    }

    func switchEdition(_ e: Edition) {
        guard phase != .installing else { return }
        if e == edition, phase == .ready { return }
        activateEdition(e)
        onRequestShowMainWindow?()
    }

    func retryStart() {
        if VTConfig.isInstalled(edition) {
            activateEdition(edition)
        } else {
            phase = .onboarding
        }
    }

    func returnToOnboarding() {
        backend.stop()
        refreshInstalled()
        phase = .onboarding
        failureMessage = ""
    }

    func openFloat() {
        if phase == .ready {
            onOpenFloat?(edition.port, edition.rawValue)
        } else {
            onRequestShowMainWindow?()
        }
    }

    func openDataDirectory() {
        let root = phase == .installing ? VTConfig.appRoot(installingEdition) : VTConfig.appRoot(edition)
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        NSWorkspace.shared.open(root)
    }

    func shutdown() {
        if let p = installProcess, p.isRunning { p.terminate() }
        installProcess = nil
        backend.stop()
    }

    // MARK: - Install / bootstrap

    func beginInstall(_ e: Edition) {
        refreshInstalled()
        if installedEditions.contains(e) {
            activateEdition(e)
            return
        }
        guard phase != .installing else { return }
        installingEdition = e
        installEdition = e
        installLog = ""
        failureMessage = ""
        phase = .installing
        startInstallProcess(for: e)
    }

    func cancelInstall() {
        if let p = installProcess, p.isRunning {
            p.terminate()
        }
        installProcess = nil
        installPipe?.fileHandleForReading.readabilityHandler = nil
        installPipe = nil
        refreshInstalled()
        phase = .onboarding
        failureMessage = "已取消安装"
    }

    private func appendInstallLog(_ text: String) {
        installLog += text
        if installLog.count > 120_000 {
            installLog = String(installLog.suffix(100_000))
        }
    }

    private func failInstall(_ message: String) {
        failureMessage = message
        canRetryStart = false
        appendInstallLog("\n[错误] \(message)\n")
        phase = .failed
    }

    private func startInstallProcess(for e: Edition) {
        let fm = FileManager.default
        guard let res = VTConfig.resourcesDir else {
            failInstall("未找到内置安装资源目录")
            return
        }
        let srcTar = res.appendingPathComponent("backend-src.tar.gz")
        let runtimeTar = res.appendingPathComponent("python-runtime.tar.gz")
        guard fm.fileExists(atPath: srcTar.path) else {
            failInstall("当前应用包缺少 backend-src.tar.gz，请使用发布页的 macOS DMG 或设置 VOICETRACE_RESOURCES_DIR")
            return
        }
        guard fm.fileExists(atPath: runtimeTar.path) else {
            failInstall("当前应用包缺少 python-runtime.tar.gz，请使用发布页的 macOS DMG")
            return
        }
        let root = VTConfig.appRoot(e)
        do {
            try fm.createDirectory(at: root, withIntermediateDirectories: true)
            try fm.createDirectory(at: root.appendingPathComponent("runtime", isDirectory: true), withIntermediateDirectories: true)
            try fm.createDirectory(at: root.appendingPathComponent("data", isDirectory: true), withIntermediateDirectories: true)
        } catch {
            failInstall("无法创建应用数据目录：\(error.localizedDescription)")
            return
        }

        appendInstallLog("[VoiceTrace] 准备安装 \(e.title) 到 \(root.path)\n")
        let runtimePython = root.appendingPathComponent("runtime/python/bin/python3")
        if !fm.isExecutableFile(atPath: runtimePython.path) {
            appendInstallLog("[VoiceTrace] 解压内置 Python 3.12 运行时…\n")
            if !runTar(["-xzf", runtimeTar.path, "-C", root.appendingPathComponent("runtime").path]) {
                failInstall("解压 Python 运行时失败")
                return
            }
        }
        if !fm.isExecutableFile(atPath: runtimePython.path) {
            failInstall("内置 Python 运行时结构异常：未找到 runtime/python/bin/python3")
            return
        }
        appendInstallLog("[VoiceTrace] 解压检测引擎源码…\n")
        if !runTar(["-xzf", srcTar.path, "-C", root.path]) {
            failInstall("解压程序源码失败")
            return
        }
        let bootstrap = root.appendingPathComponent("scripts/mac_bootstrap.py")
        guard fm.fileExists(atPath: bootstrap.path) else {
            failInstall("安装包缺少 scripts/mac_bootstrap.py")
            return
        }

        let proc = Process()
        proc.executableURL = runtimePython
        proc.arguments = [
            "-u", bootstrap.path,
            "--profile", e.rawValue,
            "--app-root", root.path,
            "--runtime-root", root.appendingPathComponent("runtime").path
        ]
        proc.currentDirectoryURL = root
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin:" + root.appendingPathComponent("runtime/python/bin").path
        env.removeValue(forKey: "PYTHONHOME")
        proc.environment = env

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        proc.standardInput = FileHandle.nullDevice
        installPipe = pipe
        installProcess = proc
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            let text = String(data: data, encoding: .utf8) ?? String(decoding: data, as: UTF8.self)
            DispatchQueue.main.async {
                self?.appendInstallLog(text)
            }
        }
        proc.terminationHandler = { [weak self] p in
            DispatchQueue.main.async {
                guard let self else { return }
                self.installPipe?.fileHandleForReading.readabilityHandler = nil
                self.installPipe = nil
                if self.installProcess === p { self.installProcess = nil }
                if p.terminationStatus == 0, VTConfig.isInstalled(e) {
                    self.installLog += "\n[VoiceTrace] 安装完成，正在启动…\n"
                    self.activateEdition(e)
                } else if self.phase == .installing, self.installingEdition == e {
                    self.failInstall("安装失败（退出码 \(p.terminationStatus)）。已下载内容会保留，可重试继续安装。")
                }
            }
        }
        do {
            try proc.run()
        } catch {
            failInstall("无法启动安装进程：\(error.localizedDescription)")
        }
    }

    @discardableResult
    private func runTar(_ args: [String]) -> Bool {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/tar")
        p.arguments = args
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        do {
            try p.run()
            p.waitUntilExit()
            return p.terminationStatus == 0
        } catch {
            appendInstallLog("[错误] tar 执行失败：\(error.localizedDescription)\n")
            return false
        }
    }

    private func applyBundleSourceIfNewer(_ e: Edition) {
        guard let res = VTConfig.resourcesDir else { return }
        let srcTar = res.appendingPathComponent("backend-src.tar.gz")
        guard FileManager.default.fileExists(atPath: srcTar.path) else { return }
        let root = VTConfig.appRoot(e)
        let installed = (try? String(contentsOf: root.appendingPathComponent("VERSION"), encoding: .utf8))?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? "0.0.0"
        let bundled = VTConfig.bundledVersion
        if VTConfig.versionGreater(bundled, installed) {
            _ = runTar(["-xzf", srcTar.path, "-C", root.path])
        }
    }

    private func handleBackendReady() {
        canRetryStart = false
        phase = .ready
        pageReloadToken += 1
        backendStatus = "检测引擎已就绪"
        onBackendReady?()
    }

    private func handleBackendFailure(_ message: String) {
        failureMessage = message
        canRetryStart = true
        phase = .failed
    }
}
