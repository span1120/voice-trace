// 声鉴 VoiceTrace 便携版启动器（C# 5 / .NET Framework 4 WinForms，由 scripts/build_portable.ps1 编译）
// 功能：双击后检查本机引擎 → 隐藏启动内置 Python/Uvicorn → 轮询健康检查 → 自动打开浏览器；
//       窗口提供“打开检测台 / 停止并退出 / 查看日志”，点主窗口 × 最小化到系统托盘继续运行，「停止并退出」或托盘菜单退出时才停止引擎。
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Management;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

namespace VoiceTracePortable
{
    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            bool noBrowser = false;
            bool floatMode = false;
            int port = 8765;
            int parsed;
            string envPort = Environment.GetEnvironmentVariable("VOICETRACE_PORT");
            if (!string.IsNullOrEmpty(envPort) && int.TryParse(envPort, out parsed) && parsed > 0 && parsed < 65536)
                port = parsed;
            foreach (string a in args)
            {
                if (string.Equals(a, "--no-browser", StringComparison.OrdinalIgnoreCase)) noBrowser = true;
                if (string.Equals(a, "--float", StringComparison.OrdinalIgnoreCase)) floatMode = true;
                if (a.StartsWith("--port=", StringComparison.OrdinalIgnoreCase) &&
                    int.TryParse(a.Substring(7), out parsed) && parsed > 0 && parsed < 65536)
                    port = parsed;
            }
            if (floatMode)
            {
                string baseDirProbe = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
                Environment.ExitCode = VoiceTraceFloat.FloatProgram.Run(baseDirProbe, port);
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new LauncherForm(port, noBrowser));
        }
    }

    internal sealed class LauncherForm : Form
    {
        private readonly int _port;
        private readonly bool _noBrowser;
        private readonly string _baseDir;
        private readonly string _pythonExe;
        private readonly string _pidFile;
        private readonly string _outLog;
        private readonly string _errLog;
        private readonly string _url;
        private readonly object _logLock = new object();

        private Label _lblTitle;
        private Label _lblSub;
        private Label _lblStatus;
        private Label _lblHint;
        private Label _lblUrl;
        private ProgressBar _bar;
        private Button _btnOpen;
        private Button _btnFloat;
        private Button _btnStop;
        private Button _btnLog;

        private Process _server;
        private volatile bool _ownsServer;
        private volatile bool _browserOpened;
        private volatile bool _starting;
        private int _lastShownSec = -1;
        private System.Windows.Forms.Timer _watchTimer;
        private int _watchFails = 0;
        private NotifyIcon _tray;
        private bool _exiting;
        private bool _trayHintShown;

        public LauncherForm(int port, bool noBrowser)
        {
            _port = port;
            _noBrowser = noBrowser;
            _baseDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
            // 绿色便携版使用内置 runtime；在线一键安装版使用 .venv
            string runtimePy = Path.Combine(_baseDir, Path.Combine("runtime", Path.Combine("python", "python.exe")));
            string venvPy = Path.Combine(_baseDir, Path.Combine(".venv", Path.Combine("Scripts", "python.exe")));
            _pythonExe = File.Exists(runtimePy) ? runtimePy : venvPy;
            _pidFile = Path.Combine(_baseDir, Path.Combine("data", "server.pid"));
            _outLog = Path.Combine(_baseDir, Path.Combine("data", "server.out.log"));
            _errLog = Path.Combine(_baseDir, Path.Combine("data", "server.err.log"));
            _url = "http://127.0.0.1:" + _port + "/";

            BuildUi();
            BuildTray();
            _watchTimer = new System.Windows.Forms.Timer();
            _watchTimer.Interval = 2500;
            _watchTimer.Tick += delegate { WatchHealth(); };
            Shown += delegate { BeginInitialize(); };
            FormClosing += OnFormClosing;
        }

        private string ReadDisplayVersion()
        {
            // 优先读取安装目录的 VERSION / portable.json / core/config.py，自动更新覆盖源码后无需重编译 exe 也能显示新版本号
            try
            {
                string vf = Path.Combine(_baseDir, "VERSION");
                if (File.Exists(vf))
                {
                    string v = File.ReadAllText(vf).Trim().TrimStart('v', 'V');
                    if (v.Length > 0 && v.Length <= 24) return v;
                }
            }
            catch { }
            try
            {
                string pf = Path.Combine(_baseDir, "portable.json");
                if (File.Exists(pf))
                {
                    Match m = Regex.Match(File.ReadAllText(pf), "\"version\"\\s*:\\s*\"([^\"]+)\"");
                    if (m.Success && m.Groups[1].Value.Length > 0) return m.Groups[1].Value.TrimStart('v', 'V');
                }
            }
            catch { }
            try
            {
                string cf = Path.Combine(_baseDir, Path.Combine("core", "config.py"));
                if (File.Exists(cf))
                {
                    Match m = Regex.Match(File.ReadAllText(cf), "APP_VERSION\\s*=\\s*\"([^\"]+)\"");
                    if (m.Success && m.Groups[1].Value.Length > 0) return m.Groups[1].Value;
                }
            }
            catch { }
            return "{{APP_VERSION}}";
        }

        private void BuildUi()
        {
            Text = "声鉴 VoiceTrace";
            ClientSize = new Size(580, 360);
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            BackColor = Color.FromArgb(8, 13, 24);
            ForeColor = Color.FromArgb(226, 232, 240);
            Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular, GraphicsUnit.Point);
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96F, 96F);
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            _lblTitle = new Label();
            _lblTitle.Text = "声鉴 VoiceTrace";
            _lblTitle.Font = new Font("Microsoft YaHei UI", 21F, FontStyle.Bold, GraphicsUnit.Point);
            _lblTitle.ForeColor = Color.White;
            _lblTitle.Bounds = new Rectangle(30, 20, 520, 42);

            _lblSub = new Label();
            _lblSub.Text = "AI 假唱 · 修音 · 画面 AI 检测  |  VoiceTrace v" + ReadDisplayVersion();
            _lblSub.Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular, GraphicsUnit.Point);
            _lblSub.ForeColor = Color.FromArgb(45, 212, 191);
            _lblSub.Bounds = new Rectangle(32, 64, 520, 22);

            Panel divider = new Panel();
            divider.BackColor = Color.FromArgb(30, 41, 59);
            divider.Bounds = new Rectangle(30, 96, 520, 1);

            _lblStatus = new Label();
            _lblStatus.Text = "正在检查本地检测引擎…";
            _lblStatus.Font = new Font("Microsoft YaHei UI", 10.5F, FontStyle.Regular, GraphicsUnit.Point);
            _lblStatus.ForeColor = Color.FromArgb(226, 232, 240);
            _lblStatus.Bounds = new Rectangle(30, 112, 520, 44);

            _bar = new ProgressBar();
            _bar.Bounds = new Rectangle(30, 160, 520, 12);
            _bar.Style = ProgressBarStyle.Marquee;
            _bar.MarqueeAnimationSpeed = 25;

            _lblHint = new Label();
            _lblHint.Text = "首次启动需要加载模型，约 20–40 秒（显卡首次编译可能稍久）。检测全程在本机完成，不上传云端。";
            _lblHint.Font = new Font("Microsoft YaHei UI", 8.5F, FontStyle.Regular, GraphicsUnit.Point);
            _lblHint.ForeColor = Color.FromArgb(148, 163, 184);
            _lblHint.Bounds = new Rectangle(30, 180, 520, 70);

            _btnOpen = new Button();
            _btnOpen.Text = "打开检测台";
            _btnOpen.Bounds = new Rectangle(30, 262, 140, 44);
            _btnOpen.FlatStyle = FlatStyle.Flat;
            _btnOpen.FlatAppearance.BorderSize = 0;
            _btnOpen.BackColor = Color.FromArgb(45, 212, 191);
            _btnOpen.ForeColor = Color.FromArgb(6, 32, 28);
            _btnOpen.Font = new Font("Microsoft YaHei UI", 10F, FontStyle.Bold, GraphicsUnit.Point);
            _btnOpen.UseVisualStyleBackColor = false;
            _btnOpen.Enabled = false;
            _btnOpen.Cursor = Cursors.Hand;
            _btnOpen.Click += delegate { OpenBrowser(); };

            _btnFloat = new Button();
            _btnFloat.Text = "悬浮窗模式";
            _btnFloat.Bounds = new Rectangle(178, 262, 148, 44);
            _btnFloat.FlatStyle = FlatStyle.Flat;
            _btnFloat.FlatAppearance.BorderSize = 1;
            _btnFloat.FlatAppearance.BorderColor = Color.FromArgb(45, 212, 191);
            _btnFloat.BackColor = Color.FromArgb(16, 42, 48);
            _btnFloat.ForeColor = Color.FromArgb(125, 240, 226);
            _btnFloat.Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold, GraphicsUnit.Point);
            _btnFloat.UseVisualStyleBackColor = false;
            _btnFloat.Enabled = false;
            _btnFloat.Cursor = Cursors.Hand;
            _btnFloat.Click += delegate { LaunchFloat(); };

            _btnStop = new Button();
            _btnStop.Text = "停止并退出";
            _btnStop.Bounds = new Rectangle(334, 262, 116, 44);
            _btnStop.FlatStyle = FlatStyle.Flat;
            _btnStop.FlatAppearance.BorderSize = 1;
            _btnStop.FlatAppearance.BorderColor = Color.FromArgb(51, 65, 85);
            _btnStop.BackColor = Color.FromArgb(30, 41, 59);
            _btnStop.ForeColor = Color.FromArgb(226, 232, 240);
            _btnStop.Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Regular, GraphicsUnit.Point);
            _btnStop.UseVisualStyleBackColor = false;
            _btnStop.Cursor = Cursors.Hand;
            _btnStop.Click += delegate { RequestExit(); };

            _btnLog = new Button();
            _btnLog.Text = "查看日志";
            _btnLog.Bounds = new Rectangle(458, 262, 90, 44);
            _btnLog.FlatStyle = FlatStyle.Flat;
            _btnLog.FlatAppearance.BorderSize = 1;
            _btnLog.FlatAppearance.BorderColor = Color.FromArgb(51, 65, 85);
            _btnLog.BackColor = Color.FromArgb(15, 23, 42);
            _btnLog.ForeColor = Color.FromArgb(148, 163, 184);
            _btnLog.Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Regular, GraphicsUnit.Point);
            _btnLog.UseVisualStyleBackColor = false;
            _btnLog.Cursor = Cursors.Hand;
            _btnLog.Click += delegate { OpenLog(); };

            _lblUrl = new Label();
            _lblUrl.Text = _url;
            _lblUrl.Font = new Font("Microsoft YaHei UI", 8.5F, FontStyle.Regular, GraphicsUnit.Point);
            _lblUrl.ForeColor = Color.FromArgb(100, 116, 139);
            _lblUrl.Bounds = new Rectangle(30, 320, 520, 20);

            Controls.Add(_lblTitle);
            Controls.Add(_lblSub);
            Controls.Add(divider);
            Controls.Add(_lblStatus);
            Controls.Add(_bar);
            Controls.Add(_lblHint);
            Controls.Add(_btnOpen);
            Controls.Add(_btnFloat);
            Controls.Add(_btnStop);
            Controls.Add(_btnLog);
            Controls.Add(_lblUrl);
        }

        private void BuildTray()
        {
            try
            {
                ContextMenuStrip menu = new ContextMenuStrip();
                ToolStripMenuItem openWindow = new ToolStripMenuItem("打开主窗口");
                openWindow.Font = new Font(openWindow.Font, FontStyle.Bold);
                openWindow.Click += delegate { Ui(delegate { ShowMainWindow(); }); };
                ToolStripMenuItem openBrowser = new ToolStripMenuItem("打开检测台");
                openBrowser.Click += delegate
                {
                    Ui(delegate
                    {
                        if (_btnOpen.Enabled)
                        {
                            ShowMainWindow();
                            OpenBrowser();
                        }
                    });
                };
                ToolStripMenuItem stopExit = new ToolStripMenuItem("停止并退出");
                stopExit.Click += delegate { Ui(delegate { RequestExit(); }); };
                menu.Items.Add(openWindow);
                menu.Items.Add(openBrowser);
                menu.Items.Add(new ToolStripSeparator());
                menu.Items.Add(stopExit);

                _tray = new NotifyIcon();
                _tray.Icon = Icon != null ? Icon : SystemIcons.Information;
                _tray.Text = "声鉴 VoiceTrace";
                _tray.ContextMenuStrip = menu;
                _tray.Visible = true;
                _tray.DoubleClick += delegate { Ui(delegate { ShowMainWindow(); }); };
            }
            catch { _tray = null; }
        }

        private void NotifyTray(string title, string text)
        {
            try
            {
                if (_tray == null) return;
                _tray.BalloonTipTitle = title;
                _tray.BalloonTipText = text;
                _tray.BalloonTipIcon = ToolTipIcon.Info;
                _tray.ShowBalloonTip(5000);
            }
            catch { }
        }

        private void ShowMainWindow()
        {
            try
            {
                Show();
                ShowInTaskbar = true;
                if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
                Activate();
                BringToFront();
            }
            catch { }
        }

        private void RequestExit()
        {
            _exiting = true;
            try { if (_tray != null) _tray.Visible = false; } catch { }
            Close();
        }

        private void BeginInitialize()
        {
            if (_starting) return;
            _starting = true;
            Thread t = new Thread(InitWorker);
            t.IsBackground = true;
            t.Start();
        }

        private void InitWorker()
        {
            string health = GetHealth(1000);
            if (IsHealthOk(health))
            {
                Ui(delegate { OnReady(health, false, true); });
                return;
            }

            // 端口已被占用但健康接口尚未返回：给另一个正在启动的声鉴实例最多 25 秒
            if (health == null && IsPortListening(_port))
            {
                for (int i = 0; i < 50; i++)
                {
                    Thread.Sleep(500);
                    health = GetHealth(800);
                    if (health != null) break;
                }
                if (health != null)
                {
                    Ui(delegate { OnReady(health, false, true); });
                }
                else
                {
                    Ui(delegate
                    {
                        OnFailed("本机端口 " + _port + " 已被其他程序占用。请关闭占用该端口的程序，或用命令行参数 --port=8766 启动本程序。");
                    });
                }
                return;
            }

            if (!File.Exists(_pythonExe))
            {
                Ui(delegate
                {
                    OnFailed("未找到本地运行环境（runtime\\python\\python.exe 或 .venv\\Scripts\\python.exe）。请把安装包完整解压，或重新运行「一键安装并启动.bat」补齐环境。");
                });
                return;
            }

            try
            {
                StartServerProcess();
            }
            catch (Exception ex)
            {
                Ui(delegate { OnFailed("无法启动本地引擎：" + ex.Message); });
                return;
            }

            DateTime started = DateTime.Now;
            int timeoutSec = 240;
            while (true)
            {
                if (_server != null && _server.HasExited)
                {
                    int code = -1;
                    try { code = _server.ExitCode; } catch { }
                    Ui(delegate
                    {
                        OnFailed("检测引擎提前退出（退出码 " + code + "）。请点「查看日志」排查，常见原因：显卡驱动过旧、显存不足、安全软件拦截或端口被占用。");
                    });
                    return;
                }

                health = GetHealth(1000);
                if (IsHealthOk(health))
                {
                    Ui(delegate { OnReady(health, true, false); });
                    return;
                }

                int elapsed = (int)(DateTime.Now - started).TotalSeconds;
                if (elapsed >= timeoutSec)
                {
                    Ui(delegate
                    {
                        OnFailed("等待超过 " + timeoutSec + " 秒引擎仍未就绪。请点「查看日志」查看模型加载日志；若为首次启动，可点「停止并退出」后重试。");
                    });
                    return;
                }
                if (elapsed != _lastShownSec)
                {
                    _lastShownSec = elapsed;
                    int shown = elapsed;
                    Ui(delegate { UpdateStarting(shown); });
                }
                Thread.Sleep(500);
            }
        }

        private void StartServerProcess()
        {
            string dataDir = Path.Combine(_baseDir, "data");
            Directory.CreateDirectory(dataDir);
            Directory.CreateDirectory(Path.Combine(dataDir, "jobs"));
            Directory.CreateDirectory(Path.Combine(dataDir, "demos"));
            try
            {
                File.WriteAllText(_outLog, "", new UTF8Encoding(false));
                File.WriteAllText(_errLog, "", new UTF8Encoding(false));
            }
            catch { }

            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = _pythonExe;
            psi.Arguments = "-m uvicorn app:app --host 127.0.0.1 --port " + _port;
            psi.WorkingDirectory = _baseDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = new UTF8Encoding(false);
            psi.StandardErrorEncoding = new UTF8Encoding(false);
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["VOICETRACE_PORT"] = _port.ToString();
            psi.EnvironmentVariables["HF_HUB_OFFLINE"] = "1";
            psi.EnvironmentVariables["TRANSFORMERS_OFFLINE"] = "1";
            psi.EnvironmentVariables["HF_HUB_DISABLE_TELEMETRY"] = "1";
            psi.EnvironmentVariables["HF_HOME"] = Path.Combine(_baseDir, Path.Combine(".cache", "hf"));
            psi.EnvironmentVariables["TORCH_HOME"] = Path.Combine(_baseDir, Path.Combine(".cache", "torch"));
            psi.EnvironmentVariables["MPLCONFIGDIR"] = Path.Combine(dataDir, ".mplconfig");
            psi.EnvironmentVariables["NUMBA_CACHE_DIR"] = Path.Combine(dataDir, ".numba_cache");
            psi.EnvironmentVariables["PYTHONPATH"] = _baseDir + ";" + Path.Combine(_baseDir, Path.Combine("tools", "mp_libs"));
            if (psi.EnvironmentVariables.ContainsKey("PYTHONHOME")) psi.EnvironmentVariables.Remove("PYTHONHOME");

            Process p = new Process();
            p.StartInfo = psi;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data != null) AppendLog(_outLog, e.Data);
            };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data != null) AppendLog(_errLog, e.Data);
            };
            if (!p.Start()) throw new InvalidOperationException("Process.Start 返回 false");
            _server = p;
            _ownsServer = true;
            try { File.WriteAllText(_pidFile, p.Id.ToString(), new UTF8Encoding(false)); } catch { }
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
        }

        private void AppendLog(string path, string line)
        {
            try
            {
                lock (_logLock)
                {
                    File.AppendAllText(path, line + Environment.NewLine, new UTF8Encoding(false));
                }
            }
            catch { }
        }

        private string GetHealth(int timeoutMs)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + _port + "/api/health");
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.Proxy = null;
                req.KeepAlive = false;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (StreamReader sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                {
                    if ((int)resp.StatusCode != 200) return null;
                    return sr.ReadToEnd();
                }
            }
            catch
            {
                return null;
            }
        }

        // 兼容完整版 {"ok":true,"ready":true} 与极速版 {"status":"ok","ready":true} 两种健康接口
        private static bool IsHealthOk(string health)
        {
            if (string.IsNullOrEmpty(health)) return false;
            bool ready = health.IndexOf("\"ready\":true", StringComparison.OrdinalIgnoreCase) >= 0;
            bool ok = health.IndexOf("\"ok\":true", StringComparison.OrdinalIgnoreCase) >= 0
                || health.IndexOf("\"status\":\"ok\"", StringComparison.OrdinalIgnoreCase) >= 0;
            return ready && ok;
        }

        private static bool IsHealthAlive(string health)
        {
            if (string.IsNullOrEmpty(health)) return false;
            return health.IndexOf("\"ok\":true", StringComparison.OrdinalIgnoreCase) >= 0
                || health.IndexOf("\"status\":\"ok\"", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        private static bool IsPortListening(int port)
        {
            try
            {
                using (TcpClient c = new TcpClient())
                {
                    IAsyncResult ar = c.BeginConnect("127.0.0.1", port, null, null);
                    bool ok = ar.AsyncWaitHandle.WaitOne(400, false);
                    if (!ok) return false;
                    c.EndConnect(ar);
                    return true;
                }
            }
            catch
            {
                return false;
            }
        }

        private void StopOwnedServer()
        {
            int myPid = -1;
            try
            {
                if (_server != null && !_server.HasExited)
                {
                    myPid = _server.Id;
                    _server.Kill();
                    _server.WaitForExit(4000);
                }
            }
            catch { }
            try
            {
                // 只清理本次启动器对应的 pid 文件，不误删其他声鉴实例的标记
                if (myPid > 0 && File.Exists(_pidFile) && File.ReadAllText(_pidFile).Trim() == myPid.ToString())
                    File.Delete(_pidFile);
            }
            catch { }
        }

        private void UpdateStarting(int elapsed)
        {
            _lblStatus.ForeColor = Color.FromArgb(226, 232, 240);
            _lblStatus.Text = "正在启动本地检测引擎…  已等待 " + elapsed + " 秒";
            _lblHint.ForeColor = Color.FromArgb(148, 163, 184);
            _lblHint.Text = "正在加载检测模型（首次约 20–40 秒，显卡首次编译可能稍久）。关闭窗口会最小化到托盘继续加载。检测全程在本机完成，不上传云端。";
        }

        private void OnReady(string health, bool ours, bool alreadyRunning)
        {
            _ownsServer = ours;
            try
            {
                Match m = Regex.Match(health, "\"gpu\"\\s*:\\s*\"([^\"]*)\"");
                string gpu = m.Success ? m.Groups[1].Value : "";
                _bar.Style = ProgressBarStyle.Continuous;
                _bar.Value = 100;
                _lblStatus.ForeColor = Color.FromArgb(74, 222, 128);
                _lblStatus.Text = alreadyRunning ? "● 检测到声鉴已在本机运行" : "● 引擎已就绪";
                if (gpu.Length > 0 && gpu != "cpu") _lblStatus.Text += "  ·  " + gpu;
                _lblHint.ForeColor = Color.FromArgb(148, 163, 184);
                if (alreadyRunning && !ours)
                {
                    _btnStop.Text = "停止并退出";
                    _lblHint.Text = "检测到本机 " + _port + " 端口已有声鉴引擎在运行（可能来自开发服务或另一个启动窗口）。关闭本窗口会最小化到系统托盘并保持运行；需要停止引擎时请点「停止并退出」或右键托盘图标退出。";
                }
                else
                {
                    _btnStop.Text = "停止并退出";
                    _lblHint.Text = "检测全程在本机完成，结果和日志保存在同目录的 data 文件夹里。关闭本窗口（×）会最小化到系统托盘继续运行；点「停止并退出」或右键托盘图标才会停止检测引擎。";
                }
                _btnOpen.Enabled = true;
            _btnFloat.Enabled = true;
                _btnOpen.BackColor = Color.FromArgb(45, 212, 191);
                _btnOpen.ForeColor = Color.FromArgb(6, 32, 28);
                _lblUrl.Text = _url;
                _watchFails = 0;
                _watchTimer.Start();
            }
            catch { }
            if (!_noBrowser && !_browserOpened)
            {
                _browserOpened = true;
                OpenBrowser();
            }
        }

        private void OnFailed(string message)
        {
            _starting = false;
            try
            {
                _bar.Style = ProgressBarStyle.Continuous;
                _bar.Value = 0;
                _lblStatus.ForeColor = Color.FromArgb(248, 113, 113);
                _lblStatus.Text = "启动失败";
                _lblHint.ForeColor = Color.FromArgb(203, 213, 225);
                _lblHint.Text = message;
                _btnOpen.Enabled = false;
                _btnFloat.Enabled = false;
                _btnStop.Text = "退出";
            }
            catch { }
        }

        private void OpenBrowser()
        {
            try
            {
                Process.Start(new ProcessStartInfo(_url) { UseShellExecute = true });
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "无法自动打开浏览器：\n" + ex.Message + "\n\n请手动在浏览器打开：\n" + _url,
                    "声鉴 VoiceTrace", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        // v1.42：打开独立置顶的「实时检测悬浮窗」；本窗口保持运行负责引擎生命周期
        private void LaunchFloat()
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(Application.ExecutablePath, "--float --port=" + _port);
                psi.UseShellExecute = false;
                psi.WorkingDirectory = _baseDir;
                Process.Start(psi);
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "无法打开实时检测悬浮窗：\n" + ex.Message + "\n\n也可以点击「打开检测台」后在页面顶部点击「悬浮窗模式」。",
                    "声鉴 VoiceTrace", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private void OpenLog()
        {
            string path = _errLog;
            try
            {
                if (!File.Exists(path) || new FileInfo(path).Length == 0) path = _outLog;
                if (File.Exists(path) && new FileInfo(path).Length > 0)
                {
                    Process.Start(new ProcessStartInfo(path) { UseShellExecute = true });
                }
                else
                {
                    MessageBox.Show(this, "日志尚未生成：\n" + path, "声鉴 VoiceTrace", MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "无法打开日志：" + ex.Message + "\n" + path, "声鉴 VoiceTrace", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private void Ui(Action action)
        {
            try
            {
                if (IsDisposed || Disposing) return;
                if (IsHandleCreated && InvokeRequired) BeginInvoke(action);
                else action();
            }
            catch (ObjectDisposedException) { }
            catch (InvalidOperationException) { }
        }

        private void WatchHealth()
        {
            // 后台引擎已被其他窗口/外部关闭时，让当前窗口状态同步；不误杀其他程序
            bool alive = false;
            if (_server != null)
            {
                try { alive = !_server.HasExited; } catch { alive = false; }
            }
            if (!alive)
            {
                string h = GetHealth(450);
                alive = IsHealthAlive(h);
            }
            if (alive)
            {
                _watchFails = 0;
                return;
            }
            _watchFails++;
            if (_watchFails < 2) return;
            _watchTimer.Stop();
            try
            {
                _bar.Style = ProgressBarStyle.Continuous;
                _bar.Value = 0;
                _lblStatus.ForeColor = Color.FromArgb(251, 191, 36);
                _lblStatus.Text = "● 引擎已停止";
                _lblHint.ForeColor = Color.FromArgb(203, 213, 225);
                _lblHint.Text = "本地检测引擎已关闭（可能由另一个启动窗口或外部停止）。如需继续使用，请点「停止并退出」退出本窗口后重新双击 声鉴VoiceTrace.exe。";
                _btnOpen.Enabled = false;
                _btnFloat.Enabled = false;
                _btnStop.Text = "退出";
            }
            catch { }
        }

        private static bool IsVoiceTraceServerProcess(int pid)
        {
            try
            {
                Process p = Process.GetProcessById(pid);
                string name = p.ProcessName.ToLowerInvariant();
                if (name != "python" && name != "pythonw") return false;
                using (ManagementObjectSearcher searcher = new ManagementObjectSearcher(
                    "SELECT CommandLine FROM Win32_Process WHERE ProcessId = " + pid))
                {
                    foreach (ManagementObject mo in searcher.Get())
                    {
                        object cmdObj = mo["CommandLine"];
                        string cmd = cmdObj == null ? "" : cmdObj.ToString();
                        if (cmd.IndexOf("uvicorn", StringComparison.OrdinalIgnoreCase) >= 0 &&
                            cmd.IndexOf("app:app", StringComparison.OrdinalIgnoreCase) >= 0)
                            return true;
                    }
                }
                return false;
            }
            catch
            {
                return false;
            }
        }

        private int FindVoiceTraceListenerPid()
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo("netstat.exe", "-ano -p tcp");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                using (Process p = Process.Start(psi))
                {
                    string output = p.StandardOutput.ReadToEnd();
                    p.WaitForExit(4000);
                    string suffix = ":" + _port;
                    foreach (string raw in output.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
                    {
                        string line = raw.Trim();
                        if (line.IndexOf("LISTENING", StringComparison.OrdinalIgnoreCase) < 0) continue;
                        string[] parts = line.Split(new char[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);
                        if (parts.Length < 5) continue;
                        if (!parts[1].EndsWith(suffix, StringComparison.Ordinal)) continue;
                        int pid;
                        if (!int.TryParse(parts[parts.Length - 1], out pid)) continue;
                        if (IsVoiceTraceServerProcess(pid)) return pid;
                    }
                }
            }
            catch { }
            return -1;
        }

        private void StopExistingEngine()
        {
            int pid = FindVoiceTraceListenerPid();
            if (pid <= 0) return;
            try
            {
                Process p = Process.GetProcessById(pid);
                p.Kill();
                p.WaitForExit(4000);
            }
            catch { }
            try
            {
                if (File.Exists(_pidFile))
                {
                    int filePid;
                    if (int.TryParse(File.ReadAllText(_pidFile).Trim(), out filePid) && filePid == pid)
                        File.Delete(_pidFile);
                }
            }
            catch { }
        }

        private void OnFormClosing(object sender, FormClosingEventArgs e)
        {
            // 点主窗口的 × 只隐藏到系统托盘，检测引擎继续运行；只有「停止并退出」/托盘菜单退出/系统关机才真正退出
            if (!_exiting && e.CloseReason == CloseReason.UserClosing && _tray != null)
            {
                e.Cancel = true;
                Hide();
                if (!_trayHintShown)
                {
                    _trayHintShown = true;
                    NotifyTray("声鉴 VoiceTrace 已在托盘运行",
                        "主窗口已最小化到系统托盘，检测引擎继续运行。双击托盘图标可重新打开主窗口；右键托盘图标可停止并退出。");
                }
                return;
            }
            try { if (_watchTimer != null) _watchTimer.Stop(); } catch { }
            try { if (_tray != null) { _tray.Visible = false; _tray.Dispose(); _tray = null; } } catch { }
            if (_server != null)
            {
                if (!_server.HasExited) StopOwnedServer();
            }
            // 自动更新后引擎可能已由重启助手接管（不再是 _server 子进程）；退出启动器时也一并停止本机声鉴服务
            StopExistingEngine();
        }
    }
}