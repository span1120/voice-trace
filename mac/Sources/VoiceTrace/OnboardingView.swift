import SwiftUI

struct OnboardingView: View {
    @EnvironmentObject var state: AppState

    var body: some View {
        ZStack {
            LinearGradient(colors: [Color(red: 0.03, green: 0.05, blue: 0.08), Color(red: 0.05, green: 0.08, blue: 0.12)],
                           startPoint: .topLeading, endPoint: .bottomTrailing)
                .ignoresSafeArea()
            switch state.phase {
            case .installing:
                installingView
            case .starting:
                startingView
            case .failed:
                failedView
            default:
                chooserView
            }
        }
        .preferredColorScheme(.dark)
    }

    // MARK: - 版本选择
    private var chooserView: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 8) {
                Text("声鉴 VoiceTrace")
                    .font(.system(size: 32, weight: .bold, design: .rounded))
                    .foregroundColor(.white)
                Text("选择要安装到这台 Mac 的版本；两个版本可以共存，之后可在菜单栏随时切换。")
                    .font(.system(size: 13))
                    .foregroundColor(.white.opacity(0.7))
                Text("Apple Silicon（M1 及以上）· macOS 14.2+ · 版本 \(VTConfig.bundledVersion)")
                    .font(.system(size: 12))
                    .foregroundColor(.white.opacity(0.45))
            }
            HStack(alignment: .top, spacing: 18) {
                ForEach(Edition.allCases) { e in
                    editionCard(e)
                }
            }
            if !state.failureMessage.isEmpty {
                Text(state.failureMessage)
                    .font(.system(size: 12))
                    .foregroundColor(Color(red: 1.0, green: 0.55, blue: 0.45))
                    .textSelection(.enabled)
            }
            HStack(spacing: 12) {
                Button("打开数据目录") { state.openDataDirectory() }
                    .buttonStyle(.bordered)
                Spacer()
                Text("首次安装会联网下载运行环境与模型权重，安装在 ~/Library/Application Support/VoiceTrace")
                    .font(.system(size: 11))
                    .foregroundColor(.white.opacity(0.45))
            }
        }
        .padding(36)
        .frame(maxWidth: 980, maxHeight: .infinity, alignment: .center)
    }

    private func editionCard(_ e: Edition) -> some View {
        let installed = state.installedEditions.contains(e)
        let version = VTConfig.installedVersion(e)
        return VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(e.title)
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundColor(.white)
                Spacer()
                if installed {
                    Text("已安装 \(version ?? "")")
                        .font(.system(size: 11, weight: .medium))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(Color.green.opacity(0.18)))
                        .foregroundColor(Color(red: 0.55, green: 0.95, blue: 0.75))
                }
            }
            Text(e.subtitle)
                .font(.system(size: 13))
                .foregroundColor(.white.opacity(0.75))
                .fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 7) {
                ForEach(e.features, id: \.self) { f in
                    HStack(alignment: .top, spacing: 7) {
                        Text("•").foregroundColor(Color(red: 0.35, green: 0.75, blue: 1.0))
                        Text(f)
                            .font(.system(size: 12.5))
                            .foregroundColor(.white.opacity(0.82))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            Spacer(minLength: 4)
            Text(e.approxDownload)
                .font(.system(size: 11))
                .foregroundColor(.white.opacity(0.45))
            Button {
                if installed {
                    state.activateEdition(e)
                } else {
                    state.beginInstall(e)
                }
            } label: {
                Text(installed ? "启动\(e.shortTitle)" : "安装\(e.title)")
                    .font(.system(size: 14, weight: .semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 8)
            }
            .buttonStyle(.borderedProminent)
            .tint(installed ? Color(red: 0.2, green: 0.55, blue: 0.95) : Color(red: 0.25, green: 0.62, blue: 1.0))
            if installed {
                Button("重新安装") { state.beginInstall(e) }
                    .buttonStyle(.plain)
                    .font(.system(size: 11))
                    .foregroundColor(.white.opacity(0.5))
                    .frame(maxWidth: .infinity)
            }
        }
        .padding(20)
        .frame(maxWidth: .infinity, minHeight: 390, alignment: .topLeading)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(Color.white.opacity(0.045))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(Color.white.opacity(0.1), lineWidth: 1)
        )
    }

    // MARK: - 安装中
    private var installingView: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                ProgressView().controlSize(.regular)
                VStack(alignment: .leading, spacing: 3) {
                    Text("正在安装\(state.installingEdition.title)…")
                        .font(.system(size: 20, weight: .semibold))
                        .foregroundColor(.white)
                    Text("首次安装需要下载模型与依赖；下载失败会自动重试，已下载内容会保留。请保持网络连接。")
                        .font(.system(size: 12))
                        .foregroundColor(.white.opacity(0.65))
                }
                Spacer()
            }
            logView
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            HStack {
                Text("安装目录：\(VTConfig.appRoot(state.installingEdition).path)")
                    .font(.system(size: 11))
                    .foregroundColor(.white.opacity(0.45))
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer()
                Button("取消安装") { state.cancelInstall() }
                    .buttonStyle(.bordered)
            }
        }
        .padding(32)
        .frame(maxWidth: 980, maxHeight: .infinity)
    }

    // MARK: - 启动中
    private var startingView: some View {
        VStack(spacing: 16) {
            ProgressView().controlSize(.large)
            Text("正在启动\(state.edition.title)…")
                .font(.system(size: 20, weight: .semibold))
                .foregroundColor(.white)
            Text(state.backendStatus.isEmpty ? "正在加载检测引擎，首次启动可能需要几十秒。" : state.backendStatus)
                .font(.system(size: 13))
                .foregroundColor(.white.opacity(0.7))
            Text("如果长时间没有响应，日志位于 \(VTConfig.appRoot(state.edition).appendingPathComponent("data/server.err.log").path)")
                .font(.system(size: 11))
                .foregroundColor(.white.opacity(0.4))
                .textSelection(.enabled)
        }
        .padding(40)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    // MARK: - 失败
    private var failedView: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("安装或启动没有完成")
                .font(.system(size: 22, weight: .semibold))
                .foregroundColor(.white)
            Text(state.failureMessage.isEmpty ? "发生未知错误" : state.failureMessage)
                .font(.system(size: 13))
                .foregroundColor(Color(red: 1.0, green: 0.6, blue: 0.5))
                .textSelection(.enabled)
            if !state.installLog.isEmpty {
                logView.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                Spacer()
            }
            HStack(spacing: 12) {
                if state.canRetryStart {
                    Button("重试启动") { state.retryStart() }
                        .buttonStyle(.borderedProminent)
                    if !state.installLog.isEmpty {
                        Button("重试安装") { state.beginInstall(state.installingEdition) }
                            .buttonStyle(.bordered)
                    }
                } else if !state.installLog.isEmpty {
                    Button("重试安装") { state.beginInstall(state.installingEdition) }
                        .buttonStyle(.borderedProminent)
                }
                Button("返回版本选择") { state.returnToOnboarding() }
                    .buttonStyle(.bordered)
                Button("打开数据目录") { state.openDataDirectory() }
                    .buttonStyle(.bordered)
                Spacer()
            }
        }
        .padding(32)
        .frame(maxWidth: 980, maxHeight: .infinity)
    }

    private var logView: some View {
        ScrollViewReader { proxy in
            ScrollView {
                Text(state.installLog.isEmpty ? "等待安装输出…" : state.installLog)
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundColor(Color(red: 0.78, green: 0.88, blue: 0.96))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(12)
                    .id("log-bottom")
            }
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(Color.black.opacity(0.35))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(Color.white.opacity(0.08), lineWidth: 1)
            )
            .onChange(of: state.installLog) { _, _ in
                proxy.scrollTo("log-bottom", anchor: .bottom)
            }
        }
    }
}
