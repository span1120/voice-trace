import Foundation

enum Edition: String, CaseIterable, Identifiable {
    case lite
    case full

    var id: String { rawValue }

    var title: String {
        switch self {
        case .lite: return "极速轻量版"
        case .full: return "完整版"
        }
    }

    var shortTitle: String {
        switch self {
        case .lite: return "极速版"
        case .full: return "完整版"
        }
    }

    var subtitle: String {
        switch self {
        case .lite: return "实时可疑度码表 + 上传音视频鉴定（视频仅检测声音）"
        case .full: return "音视频全链路鉴定：声画、口型、修音、同曲对照与互动辨假"
        }
    }

    var features: [String] {
        switch self {
        case .lite:
            return [
                "0.5 秒起实时码表，双旗舰模型后台复核",
                "上传音频 / 视频文件（视频只分析声音）",
                "麦克风 / 本机应用声音两种输入",
                "内置原生置顶悬浮码表与在线更新",
                "模型约 3.8 GB，安装更快、占用更低"
            ]
        case .full:
            return [
                "包含极速版的实时码表与上传鉴定",
                "视频画面 AI 生成检测、声画与口型一致性",
                "修音 / 气口 / 美颜 / 机械感等完整旁证链",
                "同曲对照、真假切换分段与互动辨假",
                "全部模型约 6 GB，首次安装时间更长"
            ]
        }
    }

    var port: Int {
        switch self {
        case .lite: return 8766
        case .full: return 8765
        }
    }

    var module: String {
        switch self {
        case .lite: return "lite_app:app"
        case .full: return "app:app"
        }
    }

    var approxDownload: String {
        switch self {
        case .lite: return "首次安装约 4 GB 下载"
        case .full: return "首次安装约 6 GB 下载"
        }
    }
}

enum VTConfig {
    static let appName = "声鉴 VoiceTrace"

    static var supportRoot: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Library/Application Support", isDirectory: true)
        return base.appendingPathComponent("VoiceTrace", isDirectory: true)
    }

    static func appRoot(_ edition: Edition) -> URL {
        supportRoot.appendingPathComponent(edition.rawValue, isDirectory: true)
    }

    static var bundledVersion: String {
        if let v = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String, !v.isEmpty {
            return v
        }
        if let u = resourcesDir?.appendingPathComponent("VERSION"),
           let v = try? String(contentsOf: u, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
           !v.isEmpty {
            return v
        }
        if let env = ProcessInfo.processInfo.environment["VOICETRACE_RESOURCES_DIR"] {
            let u = URL(fileURLWithPath: env).appendingPathComponent("VERSION")
            if let v = try? String(contentsOf: u, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines), !v.isEmpty {
                return v
            }
        }
        return "0.0.0"
    }

    static var resourcesDir: URL? {
        if let env = ProcessInfo.processInfo.environment["VOICETRACE_RESOURCES_DIR"], !env.isEmpty {
            let u = URL(fileURLWithPath: env, isDirectory: true)
            if FileManager.default.fileExists(atPath: u.path) { return u }
        }
        if let u = Bundle.main.resourceURL, FileManager.default.fileExists(atPath: u.path) {
            return u
        }
        return nil
    }

    static var audioHelperPath: String? {
        let fm = FileManager.default
        var candidates: [URL] = []
        if let exe = Bundle.main.executableURL {
            candidates.append(exe.deletingLastPathComponent().appendingPathComponent("VoiceTraceAudioHelper"))
            candidates.append(exe.deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("Helpers/VoiceTraceAudioHelper"))
            candidates.append(exe.deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("Helpers/VoiceTraceAudioHelper.app/Contents/MacOS/VoiceTraceAudioHelper"))
        }
        if let res = resourcesDir {
            candidates.append(res.appendingPathComponent("VoiceTraceAudioHelper"))
            candidates.append(res.appendingPathComponent("Helpers/VoiceTraceAudioHelper"))
            candidates.append(res.appendingPathComponent("Helpers/VoiceTraceAudioHelper.app/Contents/MacOS/VoiceTraceAudioHelper"))
        }
        candidates.append(Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/VoiceTraceAudioHelper"))
        candidates.append(Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/VoiceTraceAudioHelper.app/Contents/MacOS/VoiceTraceAudioHelper"))
        for u in candidates {
            if fm.isExecutableFile(atPath: u.path) { return u.path }
        }
        return nil
    }

    static func installedVersion(_ edition: Edition) -> String? {
        let root = appRoot(edition)
        let fm = FileManager.default
        guard fm.fileExists(atPath: root.appendingPathComponent(".venv/bin/python").path),
              fm.fileExists(atPath: root.appendingPathComponent("data/install_info.txt").path) else {
            return nil
        }
        let v = (try? String(contentsOf: root.appendingPathComponent("VERSION"), encoding: .utf8))?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return (v?.isEmpty == false) ? v : VTConfig.bundledVersion
    }

    static func isInstalled(_ edition: Edition) -> Bool {
        installedVersion(edition) != nil
    }

    static func versionGreater(_ a: String, _ b: String) -> Bool {
        let pa = a.split(separator: ".").map { Int($0) ?? 0 }
        let pb = b.split(separator: ".").map { Int($0) ?? 0 }
        let n = max(pa.count, pb.count)
        for i in 0..<n {
            let x = i < pa.count ? pa[i] : 0
            let y = i < pb.count ? pb[i] : 0
            if x != y { return x > y }
        }
        return false
    }
}
