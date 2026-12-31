import Foundation
import AppKit

final class BackendManager {
    private var process: Process?
    private var healthTimer: Timer?
    private var restartWorkItem: DispatchWorkItem?
    private var expectedStop = false
    private var ready = false
    private var currentEdition: Edition = .lite
    private var rootURL: URL?
    private var logHandle: FileHandle?
    private var consecutiveFailures = 0
    private var generation = 0
    private let logQueue = DispatchQueue(label: "com.voicetrace.backend.log")

    var onStatus: ((String) -> Void)?
    var onReady: (() -> Void)?
    var onFailure: ((String) -> Void)?

    func start(edition: Edition, root: URL) {
        stopInternal(clearCallbacks: false)
        expectedStop = false
        ready = false
        consecutiveFailures = 0
        currentEdition = edition
        rootURL = root
        generation += 1
        let myGeneration = generation
        launch(generation: myGeneration)
    }

    private func launch(generation g: Int) {
        guard g == generation else { return }
        let root = rootURL ?? VTConfig.appRoot(currentEdition)
        let python = root.appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            onFailure?("缺少 Python 运行环境，请先完成安装")
            return
        }
        let proc = Process()
        proc.executableURL = python
        proc.arguments = ["-u", "-m", "uvicorn", currentEdition.module, "--host", "127.0.0.1", "--port", String(currentEdition.port)]
        proc.currentDirectoryURL = root
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        env["HF_HUB_DISABLE_TELEMETRY"] = "1"
        env["HF_HOME"] = root.appendingPathComponent(".cache/hf").path
        env["TORCH_HOME"] = root.appendingPathComponent(".cache/torch").path
        env["MPLCONFIGDIR"] = root.appendingPathComponent("data/.mplconfig").path
        env["NUMBA_CACHE_DIR"] = root.appendingPathComponent("data/.numba_cache").path
        env["PYTHONPATH"] = root.path + ":" + root.appendingPathComponent("tools/mp_libs").path
        env["VOICETRACE_PORT"] = String(currentEdition.port)
        env["VOICETRACE_DEVICE"] = env["VOICETRACE_DEVICE"] ?? "auto"
        env["PYTORCH_ENABLE_MPS_FALLBACK"] = "1"
        env["VOICETRACE_MAC_SHELL"] = "1"
        env["VOICETRACE_MAC_APP"] = "1"
        env["VOICETRACE_FLOAT_EDITION"] = currentEdition.rawValue
        if let helper = VTConfig.audioHelperPath {
            env["VOICETRACE_AUDIO_HELPER"] = helper
        }
        let basePath = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
        env["PATH"] = basePath + ":" + root.appendingPathComponent("runtime/python/bin").path
        env.removeValue(forKey: "PYTHONHOME")
        proc.environment = env

        let dataDir = root.appendingPathComponent("data", isDirectory: true)
        try? FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true)
        let outURL = dataDir.appendingPathComponent("server.out.log")
        let errURL = dataDir.appendingPathComponent("server.err.log")
        FileManager.default.createFile(atPath: outURL.path, contents: nil)
        FileManager.default.createFile(atPath: errURL.path, contents: nil)
        let outHandle = try? FileHandle(forWritingTo: outURL)
        let errHandle = try? FileHandle(forWritingTo: errURL)
        proc.standardOutput = outHandle ?? FileHandle.nullDevice
        proc.standardError = errHandle ?? FileHandle.nullDevice
        proc.standardInput = FileHandle.nullDevice

        proc.terminationHandler = { [weak self] p in
            DispatchQueue.main.async {
                guard let self else { return }
                guard g == self.generation else { return }
                outHandle?.closeFile()
                errHandle?.closeFile()
                if self.process === p {
                    self.process = nil
                }
                if self.expectedStop || self.ready == false && self.consecutiveFailures > 20 {
                    return
                }
                self.ready = false
                self.healthTimer?.invalidate()
                self.healthTimer = nil
                if self.expectedStop { return }
                self.retryAfterExit(generation: g, reason: "检测引擎退出（退出码 \(p.terminationStatus)）")
            }
        }

        do {
            onStatus?("正在启动\(currentEdition.title)检测引擎…")
            self.process = proc
            try proc.run()
            self.ready = false
            self.startHealthPolling(generation: g)
        } catch {
            onFailure?("无法启动检测引擎：\(error.localizedDescription)")
        }
    }

    private func startHealthPolling(generation g: Int) {
        healthTimer?.invalidate()
        let deadline = Date().addingTimeInterval(180)
        let timer = Timer.scheduledTimer(withTimeInterval: 0.4, repeats: true) { [weak self] _ in
            guard let self, g == self.generation, self.process != nil else { return }
            if Date() > deadline {
                self.healthTimer?.invalidate()
                self.healthTimer = nil
                if let p = self.process, p.isRunning {
                    self.onStatus?("检测引擎仍在加载模型，请稍候…")
                }
                return
            }
            self.probeHealth(generation: g)
        }
        RunLoop.main.add(timer, forMode: .common)
        healthTimer = timer
        probeHealth(generation: g)
    }

    private func probeHealth(generation g: Int) {
        guard !ready, let url = URL(string: "http://127.0.0.1:\(currentEdition.port)/api/health") else { return }
        var request = URLRequest(url: url)
        request.timeoutInterval = 1.5
        request.cachePolicy = .reloadIgnoringLocalCacheData
        URLSession.shared.dataTask(with: request) { [weak self] data, response, _ in
            guard let http = response as? HTTPURLResponse, http.statusCode == 200 else { return }
            _ = data
            DispatchQueue.main.async {
                guard let self, g == self.generation, !self.ready, !self.expectedStop else { return }
                self.ready = true
                self.consecutiveFailures = 0
                self.healthTimer?.invalidate()
                self.healthTimer = nil
                self.onStatus?("检测引擎已就绪")
                self.onReady?()
            }
        }.resume()
    }

    private func retryAfterExit(generation g: Int, reason: String) {
        consecutiveFailures += 1
        if consecutiveFailures > 20 {
            onFailure?("\(reason)。已多次自动重启失败，请查看 data/server.err.log 或重新安装。")
            return
        }
        onStatus?("\(reason)，正在自动重启（第 \(consecutiveFailures) 次）…")
        restartWorkItem?.cancel()
        let item = DispatchWorkItem { [weak self] in
            guard let self, g == self.generation, !self.expectedStop else { return }
            self.launch(generation: g)
        }
        restartWorkItem = item
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.2, execute: item)
    }

    func stop() {
        expectedStop = true
        generation += 1
        stopInternal(clearCallbacks: false)
    }

    private func stopInternal(clearCallbacks: Bool) {
        expectedStop = true
        healthTimer?.invalidate()
        healthTimer = nil
        restartWorkItem?.cancel()
        restartWorkItem = nil
        if let p = process, p.isRunning {
            p.terminate()
            let deadline = Date().addingTimeInterval(2.0)
            while p.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if p.isRunning { p.terminate() }
        }
        process = nil
        ready = false
        if clearCallbacks {
            onStatus = nil
            onReady = nil
            onFailure = nil
        }
    }
}
