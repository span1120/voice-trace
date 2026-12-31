// 声鉴 VoiceTrace · 实时检测悬浮窗（默认形态 CASE-05 战术声鉴匣，520×720）原生宿主
// 与安装版启动器 / 便携版启动器一起编译：声鉴VoiceTrace.exe --float [--port=8765]
// 职责：无边框置顶小窗 + 内嵌 WebView2 加载本机 /float?embed=1&form=case 页面 + 麦克风权限自动放行
//       + 后台引擎未运行时按需拉起 + 关闭时清理自己拉起的引擎。WebView2 不可用时回退默认浏览器。
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace VoiceTraceFloat
{
    internal static class FloatBootstrap
    {
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool SetDllDirectory(string lpPathName);

        private static bool _registered;
        private static string _kitDir;

        public static string KitDir(string baseDir)
        {
            return Path.Combine(Path.Combine(baseDir, "scripts"), "float_host");
        }

        public static void Register(string baseDir)
        {
            if (_registered) return;
            _registered = true;
            _kitDir = KitDir(baseDir);
            try { if (Directory.Exists(_kitDir)) SetDllDirectory(_kitDir); } catch { }
            AppDomain.CurrentDomain.AssemblyResolve += OnResolve;
            // 预加载托管包装，确保 WebView2Loader.dll 从 float_host 目录解析
            foreach (string name in new[] { "Microsoft.Web.WebView2.Core", "Microsoft.Web.WebView2.WinForms" })
            {
                try
                {
                    string p = Path.Combine(_kitDir, name + ".dll");
                    if (File.Exists(p)) Assembly.LoadFrom(p);
                }
                catch { }
            }
        }

        private static Assembly OnResolve(object sender, ResolveEventArgs args)
        {
            try
            {
                string simple = new AssemblyName(args.Name).Name;
                if (string.Equals(simple, "Microsoft.Web.WebView2.Core", StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(simple, "Microsoft.Web.WebView2.WinForms", StringComparison.OrdinalIgnoreCase))
                {
                    string p = Path.Combine(_kitDir, simple + ".dll");
                    if (File.Exists(p)) return Assembly.LoadFrom(p);
                }
            }
            catch { }
            return null;
        }
    }

    internal static class FloatProgram
    {
        [DllImport("user32.dll")]
        private static extern bool SetProcessDPIAware();

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern IntPtr FindWindow(string lpClassName, string lpWindowName);

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [STAThread]
        public static int Run(string baseDir, int port)
        {
            string mutexName = "Local\\VoiceTraceFloat_" + port;
            bool createdNew;
            Mutex mutex = new Mutex(true, mutexName, out createdNew);
            if (!createdNew)
            {
                try
                {
                    IntPtr h = FindWindow(null, "声鉴实时检测悬浮窗");
                    if (h != IntPtr.Zero)
                    {
                        ShowWindow(h, 9); // SW_RESTORE
                        SetForegroundWindow(h);
                    }
                }
                catch { }
                try { mutex.Dispose(); } catch { }
                return 0;
            }
            try
            {
                try { SetProcessDPIAware(); } catch { }
                try { Application.EnableVisualStyles(); } catch { }
                try { Application.SetCompatibleTextRenderingDefault(false); } catch { }
                FloatBootstrap.Register(baseDir);
                RunForm(baseDir, port);
                return 0;
            }
            finally
            {
                try { mutex.ReleaseMutex(); } catch { }
                try { mutex.Dispose(); } catch { }
            }
        }

        // 独立方法避免 JIT 在 FloatBootstrap.Register 之前加载 WebView2 类型
        [System.Runtime.CompilerServices.MethodImpl(System.Runtime.CompilerServices.MethodImplOptions.NoInlining)]
        private static void RunForm(string baseDir, int port)
        {
            Application.Run(new FloatForm(baseDir, port));
        }
    }

    internal sealed class FloatForm : Form
    {
        [DllImport("user32.dll")]
        private static extern bool ReleaseCapture();

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern IntPtr SendMessage(IntPtr hWnd, int Msg, IntPtr wParam, IntPtr lParam);

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        private const int DWMWA_BORDER_COLOR = 34;
        private const int DWMWCP_ROUND = 2;

        private readonly string _baseDir;
        private readonly int _port;
        private readonly string _urlBase;
        private readonly string _version;
        private readonly bool _isLite;
        private readonly Label _splash;
        private WebView2 _web;
        private CoreWebView2 _core;
        private CoreWebView2Controller _controller;
        private Process _serverProcess;
        private bool _ownsServer;
        private bool _pinned = true;
        private bool _webReady;
        private bool _fallbackDone;
        private int _baseW = 520;
        private int _baseH = 720;
        private float _dpiScale = 1f;

        public FloatForm(string baseDir, int port)
        {
            _baseDir = baseDir.TrimEnd(Path.DirectorySeparatorChar);
            _port = port;
            _urlBase = "http://127.0.0.1:" + port;
            _version = ReadVersion(_baseDir);
            _isLite = IsLiteInstall(_baseDir);

            Text = "声鉴实时检测悬浮窗";
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            ShowInTaskbar = true;
            TopMost = true;
            BackColor = Color.FromArgb(4, 6, 10);
            KeyPreview = true;
            DoubleBuffered = true;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            _splash = new Label();
            _splash.Dock = DockStyle.Fill;
            _splash.BackColor = Color.FromArgb(7, 11, 17);
            _splash.ForeColor = Color.FromArgb(223, 238, 252);
            _splash.TextAlign = ContentAlignment.MiddleCenter;
            _splash.Font = new Font("Microsoft YaHei UI", 11.5f, FontStyle.Regular, GraphicsUnit.Point);
            _splash.Text = "声鉴 VOICETRACE\r\n\r\n正在唤醒实时检测悬浮窗…\r\n\r\n首次启动需加载双旗舰模型，约 10–40 秒";
            Controls.Add(_splash);
        }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                // 不再使用 CS_DROPSHADOW：Win11 由 DWM 窗口圆角统一绘制抗锯齿阴影，旧的逐像素阴影会露出方角。
                return cp;
            }
        }

        private static string ReadVersion(string baseDir)
        {
            try
            {
                string p = Path.Combine(baseDir, "VERSION");
                if (File.Exists(p))
                {
                    string v = File.ReadAllText(p).Trim();
                    if (Regex.IsMatch(v, @"^\d+\.\d+\.\d+$")) return v;
                }
            }
            catch { }
            return "1.42.0";
        }

        private static bool IsLiteInstall(string baseDir)
        {
            try
            {
                string info = Path.Combine(baseDir, Path.Combine("data", "install_info.txt"));
                if (File.Exists(info))
                {
                    foreach (string line in File.ReadAllLines(info))
                    {
                        string s = line == null ? "" : line.Trim();
                        if (s.StartsWith("profile=", StringComparison.OrdinalIgnoreCase))
                            return s.Substring(8).Trim().ToLowerInvariant() == "lite";
                    }
                }
                return File.Exists(Path.Combine(baseDir, "lite_app.py")) && !File.Exists(Path.Combine(baseDir, "app.py"));
            }
            catch { return false; }
        }

        private string FindPython()
        {
            string runtimePy = Path.Combine(_baseDir, Path.Combine("runtime", Path.Combine("python", "python.exe")));
            if (File.Exists(runtimePy)) return runtimePy;
            string venvPy = Path.Combine(_baseDir, Path.Combine(".venv", Path.Combine("Scripts", "python.exe")));
            if (File.Exists(venvPy)) return venvPy;
            return null;
        }

        protected override void OnLoad(EventArgs e)
        {
            base.OnLoad(e);
            using (Graphics g = CreateGraphics())
            {
                _dpiScale = Math.Max(1f, g.DpiX / 96f);
            }
            _baseW = (int)Math.Round(520 * _dpiScale);
            _baseH = (int)Math.Round(720 * _dpiScale);
            ClientSize = new Size(_baseW, _baseH);
            _splash.Font = new Font("Microsoft YaHei UI", 11.5f * _dpiScale, FontStyle.Regular, GraphicsUnit.Point);
            ApplyRoundedRegion();
            RestorePosition();
            Shown += async delegate { await StartAsync(); };
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            if (WindowState != FormWindowState.Normal || Width < 80 || Height < 80) return;
            ApplyRoundedRegion();
            if (_web != null && _webReady)
            {
                try { BeginInvoke(new Action(SyncWebViewBounds)); } catch { }
            }
        }

        // 无边框窗口最小化到任务栏再恢复时，WebView2 内部子窗口可能停在最小化时的屏幕坐标导致整窗黑屏；
        // 恢复后显式把控制器 Bounds 同步回客户区，避免必须刷新页面（会丢失实时检测会话）。
        private void SyncWebViewBounds()
        {
            try
            {
                if (_web == null || IsDisposed || !IsHandleCreated) return;
                Rectangle b = new Rectangle(0, 0, ClientSize.Width, ClientSize.Height);
                if (_controller != null)
                {
                    _controller.Bounds = b;
                    _controller.IsVisible = _web.Visible;
                }
                _web.Dock = DockStyle.None;
                _web.Bounds = b;
                _web.Dock = DockStyle.Fill;
                _web.Visible = true;
                _web.BringToFront();
                _web.Invalidate();
                _web.Update();
            }
            catch { }
        }

        private void ApplyRoundedRegion()
        {
            try
            {
                // Win11（22000+）：优先用 DWM 的窗口圆角，边缘由系统做抗锯齿；Win32 Region 是逐像素硬裁剪，
                // 会在圆角处产生阶梯锯齿。只有 DWM 不可用时才退回旧的 Region 方案。
                if (IsHandleCreated)
                {
                    int pref = DWMWCP_ROUND;
                    int hr = DwmSetWindowAttribute(Handle, DWMWA_WINDOW_CORNER_PREFERENCE, ref pref, sizeof(int));
                    if (hr == 0)
                    {
                        int none = unchecked((int)0xFFFFFFFE); // DWMWA_COLOR_NONE：去掉系统描边
                        try { DwmSetWindowAttribute(Handle, DWMWA_BORDER_COLOR, ref none, sizeof(int)); } catch { }
                        Region old = Region;
                        Region = null;
                        if (old != null) old.Dispose();
                        return;
                    }
                }
                int r = (int)Math.Round(24 * _dpiScale);
                using (GraphicsPath gp = RoundedRect(new Rectangle(0, 0, Width, Height), r))
                {
                    Region old = Region;
                    Region = new Region(gp);
                    if (old != null) old.Dispose();
                }
            }
            catch { }
        }

        private static GraphicsPath RoundedRect(Rectangle bounds, int radius)
        {
            int d = radius * 2;
            GraphicsPath path = new GraphicsPath();
            path.AddArc(bounds.X, bounds.Y, d, d, 180, 90);
            path.AddArc(bounds.Right - d, bounds.Y, d, d, 270, 90);
            path.AddArc(bounds.Right - d, bounds.Bottom - d, d, d, 0, 90);
            path.AddArc(bounds.X, bounds.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        private string PosFile
        {
            get
            {
                return Path.Combine(Path.Combine(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoiceTraceFloat"), "pos_" + _port + ".txt"));
            }
        }

        private void RestorePosition()
        {
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            int x = wa.Right - Width - (int)(26 * _dpiScale);
            int y = wa.Top + (int)(34 * _dpiScale);
            try
            {
                if (File.Exists(PosFile))
                {
                    string[] parts = File.ReadAllText(PosFile).Trim().Split(',');
                    int px, py;
                    if (parts.Length == 2 && int.TryParse(parts[0], out px) && int.TryParse(parts[1], out py))
                    {
                        Rectangle r = new Rectangle(px, py, Width, Height);
                        foreach (Screen s in Screen.AllScreens)
                        {
                            if (s.WorkingArea.IntersectsWith(r))
                            {
                                // 至少留出 80px 可抓取区域，避免窗口跑到屏幕外
                                x = Math.Max(s.WorkingArea.Left - Width + 80, Math.Min(s.WorkingArea.Right - 80, px));
                                y = Math.Max(s.WorkingArea.Top, Math.Min(s.WorkingArea.Bottom - 80, py));
                                break;
                            }
                        }
                    }
                }
            }
            catch { }
            Location = new Point(x, y);
        }

        private void SavePosition()
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(PosFile));
                File.WriteAllText(PosFile, Location.X + "," + Location.Y);
            }
            catch { }
        }

        private void SetSplash(string text)
        {
            try
            {
                if (IsDisposed || !IsHandleCreated) return;
                if (InvokeRequired) { BeginInvoke(new Action<string>(SetSplash), text); return; }
                _splash.Text = text;
            }
            catch { }
        }

        private async Task StartAsync()
        {
            try
            {
                await EnsureServerAsync();
                await InitWebViewAsync();
            }
            catch (Exception ex)
            {
                if (!_fallbackDone)
                {
                    // 引擎启动失败：明确告知用户，而不是打开一个同样连不上的页面
                    MessageBox.Show(this, "实时检测悬浮窗启动失败：\n\n" + ex.Message + "\n\n可先打开主程序检测台，再点击页面上的「悬浮窗模式」重试。", "声鉴 VoiceTrace", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    Close();
                }
            }
        }

        private async Task<bool> ProbeHealthAsync(int timeoutMs)
        {
            try
            {
                return await Task.Run(delegate
                {
                    try
                    {
                        HttpWebRequest req = (HttpWebRequest)WebRequest.Create(_urlBase + "/api/health");
                        req.Method = "GET";
                        req.Timeout = timeoutMs;
                        req.ReadWriteTimeout = timeoutMs;
                        req.Proxy = null;
                        using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                        using (StreamReader sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                        {
                            string body = sr.ReadToEnd();
                            return resp.StatusCode == HttpStatusCode.OK && body.IndexOf("\"ready\":true", StringComparison.OrdinalIgnoreCase) >= 0;
                        }
                    }
                    catch { return false; }
                });
            }
            catch { return false; }
        }

        private async Task EnsureServerAsync()
        {
            // 已有启动器或之前的引擎在运行时直接复用，不重复启动
            if (await ProbeHealthAsync(1200)) { _ownsServer = false; return; }
            SetSplash("声鉴 VOICETRACE\r\n\r\n正在启动本地实时检测引擎…\r\n\r\n模型就绪后会自动打开悬浮窗");

            string python = FindPython();
            if (python == null)
                throw new Exception("未找到本地运行环境（runtime\\python\\python.exe 或 .venv\\Scripts\\python.exe）。请重新运行安装器补齐环境。");

            string outLog = Path.Combine(_baseDir, Path.Combine("data", "float_server.out.log"));
            string errLog = Path.Combine(_baseDir, Path.Combine("data", "float_server.err.log"));
            try { Directory.CreateDirectory(Path.GetDirectoryName(outLog)); } catch { }
            try { File.WriteAllText(outLog, ""); File.WriteAllText(errLog, ""); } catch { }

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = python;
            psi.Arguments = "-m uvicorn " + (_isLite ? "lite_app:app" : "app:app") + " --host 127.0.0.1 --port " + _port;
            psi.WorkingDirectory = _baseDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            try
            {
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            }
            catch { }

            Process p = new Process();
            p.StartInfo = psi;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { AppendLog(outLog, e.Data); };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { AppendLog(errLog, e.Data); };
            p.Start();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            _serverProcess = p;
            _ownsServer = true;

            Stopwatch sw = Stopwatch.StartNew();
            while (sw.Elapsed.TotalSeconds < 150)
            {
                if (p.HasExited)
                {
                    string tail = ReadTail(errLog, 500);
                    throw new Exception("本地引擎启动失败（退出码 " + p.ExitCode + "）。" + (tail.Length > 0 ? "\n" + tail : ""));
                }
                if (await ProbeHealthAsync(1200)) return;
                if (sw.Elapsed.TotalSeconds > 8)
                    SetSplash("声鉴 VOICETRACE\r\n\r\n正在加载双旗舰模型并准备实时检测…\r\n\r\n首次启动约 10–40 秒，请稍候");
                await Task.Delay(450);
            }
            throw new Exception("等待本地实时检测引擎就绪超时（150 秒）。请查看 data\\float_server.err.log。");
        }

        private static void AppendLog(string path, string line)
        {
            if (line == null) return;
            try { File.AppendAllText(path, line + Environment.NewLine, Encoding.UTF8); } catch { }
        }

        private static string ReadTail(string path, int maxChars)
        {
            try
            {
                if (!File.Exists(path)) return "";
                string s = File.ReadAllText(path, Encoding.UTF8).Trim();
                if (s.Length > maxChars) s = s.Substring(s.Length - maxChars);
                return s;
            }
            catch { return ""; }
        }

        private async Task InitWebViewAsync()
        {
            string kit = FloatBootstrap.KitDir(_baseDir);
            if (!File.Exists(Path.Combine(kit, "Microsoft.Web.WebView2.Core.dll")) ||
                !File.Exists(Path.Combine(kit, "Microsoft.Web.WebView2.WinForms.dll")) ||
                !File.Exists(Path.Combine(kit, "WebView2Loader.dll")))
            {
                FallbackToBrowser("缺少悬浮窗渲染组件");
                return;
            }
            string userData = Path.Combine(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoiceTraceFloat"), "webview2_" + _port);
            Directory.CreateDirectory(userData);

            CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, userData, null);
            WebView2 web = new WebView2();
            web.Dock = DockStyle.Fill;
            web.Visible = false;
            _web = web;

            await web.EnsureCoreWebView2Async(env);
            _core = web.CoreWebView2;
            try
            {
                FieldInfo cfi = typeof(WebView2).GetField("_coreWebView2Controller", BindingFlags.Instance | BindingFlags.NonPublic);
                if (cfi != null) _controller = cfi.GetValue(web) as CoreWebView2Controller;
            }
            catch { }
            CoreWebView2Settings st = _core.Settings;
            st.AreDefaultContextMenusEnabled = false;
            st.AreDevToolsEnabled = false;
            st.IsStatusBarEnabled = false;
            st.AreBrowserAcceleratorKeysEnabled = false;
            st.IsZoomControlEnabled = false;
            st.IsBuiltInErrorPageEnabled = true;
            try { st.IsPinchZoomEnabled = false; } catch { }

            _core.PermissionRequested += OnPermissionRequested;
            _core.WebMessageReceived += OnWebMessageReceived;
            _core.NewWindowRequested += OnNewWindowRequested;
            _core.NavigationStarting += OnNavigationStarting;
            _core.NavigationCompleted += OnNavigationCompleted;
            _core.ProcessFailed += OnProcessFailed;

            Controls.Add(web);
            web.BringToFront();
            // 等页面载入完成后再显示 WebView，避免白屏/闪烁
            _core.Navigate(_urlBase + "/float?embed=1&form=case&v=" + Uri.EscapeDataString(_version));
        }

        private static bool IsLocalUri(object uriObj)
        {
            string uri = uriObj == null ? "" : uriObj.ToString();
            return uri.StartsWith("http://127.0.0.1:", StringComparison.OrdinalIgnoreCase) ||
                   uri.StartsWith("http://localhost:", StringComparison.OrdinalIgnoreCase);
        }

        private void OnPermissionRequested(object sender, CoreWebView2PermissionRequestedEventArgs e)
        {
            try
            {
                if (IsLocalUri(e.Uri) &&
                    (e.PermissionKind == CoreWebView2PermissionKind.Microphone ||
                     e.PermissionKind == CoreWebView2PermissionKind.ClipboardRead))
                {
                    e.State = CoreWebView2PermissionState.Allow;
                }
                else
                {
                    e.State = CoreWebView2PermissionState.Deny;
                }
                e.Handled = true;
            }
            catch { }
        }

        private void OnNewWindowRequested(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            try
            {
                e.Handled = true;
                if (!string.IsNullOrEmpty(e.Uri) && (e.Uri.StartsWith("http://") || e.Uri.StartsWith("https://")))
                    Process.Start(new ProcessStartInfo(e.Uri) { UseShellExecute = true });
            }
            catch { }
        }

        private void OnNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            try
            {
                if (!IsLocalUri(e.Uri))
                {
                    e.Cancel = true;
                    if (e.Uri.StartsWith("http://") || e.Uri.StartsWith("https://"))
                        Process.Start(new ProcessStartInfo(e.Uri) { UseShellExecute = true });
                }
            }
            catch { }
        }

        private void OnNavigationCompleted(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            try
            {
                if (e.IsSuccess)
                {
                    _webReady = true;
                    _web.Visible = true;
                    _web.BringToFront();
                    _splash.Visible = false;
                    PostPinState();
                }
                else
                {
                    FallbackToBrowser("悬浮窗页面加载失败");
                }
            }
            catch { }
        }

        private void OnProcessFailed(object sender, CoreWebView2ProcessFailedEventArgs e)
        {
            try
            {
                if (!_fallbackDone && !IsDisposed)
                {
                    BeginInvoke(new Action(delegate { FallbackToBrowser("悬浮窗渲染进程异常退出"); }));
                }
            }
            catch { }
        }

        private static string ExtractString(string json, string key)
        {
            Match m = Regex.Match(json, "\"" + key + "\"\\s*:\\s*\"([^\"]*)\"");
            return m.Success ? m.Groups[1].Value : "";
        }

        private static bool ExtractBool(string json, string key, bool fallback)
        {
            Match m = Regex.Match(json, "\"" + key + "\"\\s*:\\s*(true|false)");
            if (!m.Success) return fallback;
            return m.Groups[1].Value == "true";
        }

        private static int ExtractInt(string json, string key, int fallback)
        {
            Match m = Regex.Match(json, "\"" + key + "\"\\s*:\\s*(-?\\d+)");
            if (!m.Success) return fallback;
            int v;
            return int.TryParse(m.Groups[1].Value, out v) ? v : fallback;
        }

        // 声鉴匣 520×720 ⇄ 竖塔 480×768 ⇄ 横控台 760×500 ⇄ 环舱 600×600：按 DPI 换算并以窗口中心为锚点调整，限制在当前屏幕工作区内
        private void ResizeLogical(int logicalW, int logicalH)
        {
            if (WindowState == FormWindowState.Minimized) return;
            int w = (int)Math.Round(logicalW * _dpiScale);
            int h = (int)Math.Round(logicalH * _dpiScale);
            Rectangle wa = Screen.FromControl(this).WorkingArea;
            w = Math.Min(w, Math.Max(360, wa.Width - 16));
            h = Math.Min(h, Math.Max(360, wa.Height - 16));
            int nx = Left + (Width - w) / 2;
            int ny = Top + (Height - h) / 2;
            nx = Math.Max(wa.Left, Math.Min(Math.Max(wa.Left, wa.Right - w), nx));
            ny = Math.Max(wa.Top, Math.Min(Math.Max(wa.Top, wa.Bottom - h), ny));
            Bounds = new Rectangle(nx, ny, w, h);
            ApplyRoundedRegion();
            SyncWebViewBounds();
        }

        private void OnWebMessageReceived(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            try
            {
                string raw = "";
                try { raw = e.TryGetWebMessageAsString(); } catch { raw = e.WebMessageAsJson; }
                if (string.IsNullOrEmpty(raw)) return;
                string typ = ExtractString(raw, "type");
                if (typ == "drag")
                {
                    ReleaseCapture();
                    SendMessage(Handle, 0xA1, (IntPtr)0x2, IntPtr.Zero);
                }
                else if (typ == "minimize")
                {
                    WindowState = FormWindowState.Minimized;
                }
                else if (typ == "close")
                {
                    Close();
                }
                else if (typ == "pin")
                {
                    _pinned = ExtractBool(raw, "pinned", true);
                    TopMost = _pinned;
                    PostPinState();
                }
                else if (typ == "resize")
                {
                    int w = ExtractInt(raw, "width", 0);
                    int h = ExtractInt(raw, "height", 0);
                    if (w >= 400 && h >= 400 && w <= 1000 && h <= 900) ResizeLogical(w, h);
                }
                else if (typ == "openBrowser")
                {
                    string url = ExtractString(raw, "url");
                    if (!string.IsNullOrEmpty(url) && url.StartsWith(_urlBase, StringComparison.OrdinalIgnoreCase))
                        OpenUrl(url);
                    else
                        OpenBrowserFallbackPage();
                }
            }
            catch { }
        }

        private void PostPinState()
        {
            try
            {
                if (_core != null)
                    _core.PostWebMessageAsJson("{\"type\":\"pinState\",\"pinned\":" + (_pinned ? "true" : "false") + "}");
            }
            catch { }
        }

        private void OpenBrowserFallbackPage()
        {
            OpenUrl(_urlBase + "/float?standalone=1&form=case");
        }

        private void OpenUrl(string url)
        {
            try
            {
                if (string.IsNullOrEmpty(url) || !url.StartsWith(_urlBase, StringComparison.OrdinalIgnoreCase)) return;
                Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
            }
            catch { }
        }

        private void FallbackToBrowser(string reason)
        {
            if (_fallbackDone) return;
            _fallbackDone = true;
            OpenBrowserFallbackPage();
            try { Close(); } catch { }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            SavePosition();
            try { if (_web != null) _web.Dispose(); } catch { }
            StopOwnedServer();
            base.OnFormClosing(e);
        }

        private void StopOwnedServer()
        {
            try
            {
                if (_ownsServer && _serverProcess != null)
                {
                    if (!_serverProcess.HasExited)
                    {
                        _serverProcess.Kill();
                        try { _serverProcess.WaitForExit(1500); } catch { }
                    }
                }
            }
            catch { }
            finally
            {
                _serverProcess = null;
                _ownsServer = false;
            }
        }
    }
}
