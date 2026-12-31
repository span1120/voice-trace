import SwiftUI
import WebKit
import AppKit
import UniformTypeIdentifiers

struct WebView: NSViewRepresentable {
    let url: URL
    var transparent: Bool = false
    var onMessage: (([String: Any]) -> Void)? = nil
    var onFinishLoad: (() -> Void)? = nil

    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }

    func makeNSView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.mediaTypesRequiringUserActionForPlayback = []
        config.websiteDataStore = .default()
        let controller = WKUserContentController()
        controller.add(context.coordinator, name: "voicetrace")
        config.userContentController = controller
        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = context.coordinator
        webView.uiDelegate = context.coordinator
        webView.allowsBackForwardNavigationGestures = false
        if transparent {
            webView.setValue(false, forKey: "drawsBackground")
        }
        webView.allowsMagnification = false
        context.coordinator.webView = webView
        context.coordinator.loadIfNeeded(url)
        return webView
    }

    func updateNSView(_ nsView: WKWebView, context: Context) {
        context.coordinator.parent = self
        if context.coordinator.webView !== nsView {
            context.coordinator.webView = nsView
        }
        if context.coordinator.lastLoadedURL != url.absoluteString {
            context.coordinator.loadIfNeeded(url)
        }
    }

    final class Coordinator: NSObject, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler, WKDownloadDelegate {
        var parent: WebView
        weak var webView: WKWebView?
        var lastLoadedURL: String = ""

        init(_ parent: WebView) {
            self.parent = parent
        }

        func loadIfNeeded(_ url: URL) {
            guard lastLoadedURL != url.absoluteString else { return }
            lastLoadedURL = url.absoluteString
            webView?.load(URLRequest(url: url))
        }

        // MARK: - JS bridge（悬浮窗 postMessage）
        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            guard message.name == "voicetrace" else { return }
            if let dict = message.body as? [String: Any] {
                parent.onMessage?(dict)
            } else if let text = message.body as? String,
                      let data = text.data(using: .utf8),
                      let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                parent.onMessage?(obj)
            }
        }

        // MARK: - 文件上传（<input type="file">）
        func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
            let panel = NSOpenPanel()
            panel.canChooseFiles = true
            panel.canChooseDirectories = false
            panel.allowsMultipleSelection = parameters.allowsMultipleSelection
            panel.resolvesAliases = true
            panel.allowedContentTypes = [.audio, .movie, .video, .data]
            panel.message = "选择要鉴定的音频或视频文件"
            if let window = webView.window {
                panel.beginSheetModal(for: window) { response in
                    completionHandler(response == .OK ? panel.urls : nil)
                }
            } else {
                completionHandler(panel.runModal() == .OK ? panel.urls : nil)
            }
        }

        // MARK: - 麦克风权限（仅放行本机页面）
        @available(macOS 12.0, *)
        func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                     initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                     decisionHandler: @escaping (WKPermissionDecision) -> Void) {
            if origin.host == "127.0.0.1" || origin.host == "localhost" {
                decisionHandler(.grant)
            } else {
                decisionHandler(.deny)
            }
        }

        // MARK: - 导航与下载
        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            if let url = navigationAction.request.url {
                if url.scheme == "http" || url.scheme == "https" {
                    let host = url.host ?? ""
                    if host != "127.0.0.1" && host != "localhost" && navigationAction.navigationType == .linkActivated {
                        NSWorkspace.shared.open(url)
                        decisionHandler(.cancel)
                        return
                    }
                } else if url.scheme == "voicetrace" {
                    NSWorkspace.shared.open(url)
                    decisionHandler(.cancel)
                    return
                }
            }
            if navigationAction.shouldPerformDownload {
                decisionHandler(.download)
            } else {
                decisionHandler(.allow)
            }
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            if !navigationResponse.canShowMIMEType {
                decisionHandler(.download)
                return
            }
            decisionHandler(.allow)
        }

        func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
            download.delegate = self
        }

        func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
            download.delegate = self
        }

        func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                      suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
            let downloads = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
                ?? URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("Downloads", isDirectory: true)
            try? FileManager.default.createDirectory(at: downloads, withIntermediateDirectories: true)
            var name = suggestedFilename
            if name.isEmpty { name = "voicetrace-download" }
            var dest = downloads.appendingPathComponent(name)
            var idx = 2
            let ext = dest.pathExtension
            let base = dest.deletingPathExtension().lastPathComponent
            while FileManager.default.fileExists(atPath: dest.path) {
                let next = ext.isEmpty ? "\(base) (\(idx))" : "\(base) (\(idx)).\(ext)"
                dest = downloads.appendingPathComponent(next)
                idx += 1
            }
            completionHandler(dest)
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            parent.onFinishLoad?()
        }
    }
}
