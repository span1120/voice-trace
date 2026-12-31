// 声鉴 VoiceTrace 轻量 EXE 客户端安装器 / 启动器 —— 核心检测与安装引擎
// 编译：scripts/build_setup_client.ps1（.NET Framework 4 WinForms，单文件轻量 exe，无额外运行库）
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Management;
using System.Net;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

namespace VoiceTraceSetup
{
    internal static class Program
    {
        internal const string AppVersion = "{{APP_VERSION}}";

        [STAThread]
        private static int Main(string[] args)
        {
            try
            {
                // .NET Framework 4.x 默认可能未启用 TLS 1.2；3072 = Tls12
                ServicePointManager.SecurityProtocol = ServicePointManager.SecurityProtocol | (SecurityProtocolType)3072;
                ServicePointManager.Expect100Continue = false;
                // v1.37：.NET Framework 默认每主机仅 2 个并发连接，放开后分段多线程才真正并行
                ServicePointManager.DefaultConnectionLimit = 32;
            }
            catch { }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            SetupOptions opt = SetupOptions.Parse(args);
            if (opt.DetectOnly)
            {
                HardwareInfo hw = HardwareDetector.Detect();
                string report = hw.ToReport();
                if (!String.IsNullOrEmpty(opt.ReportPath))
                {
                    try { File.WriteAllText(opt.ReportPath, report, new UTF8Encoding(false)); } catch { }
                }
                Console.WriteLine(report);
                return 0;
            }

            string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
            if (!opt.ForceInstaller && IsInstalledLayout(exeDir))
            {
                return VoiceTraceClient.Program.Run(args);
            }

            SetupForm form = new SetupForm(opt, exeDir);
            Application.Run(form);
            return form.ExitCode;
        }

        internal static bool IsInstalledLayout(string dir)
        {
            try
            {
                return File.Exists(Path.Combine(dir, "app.py"))
                    && File.Exists(Path.Combine(dir, "VERSION"))
                    && Directory.Exists(Path.Combine(dir, "core"));
            }
            catch { return false; }
        }
    }

    internal sealed class SetupOptions
    {
        public bool DetectOnly;
        public bool AutoInstall;
        public bool AutoExit;
        public bool NoShortcut;
        public bool NoLaunch;
        public bool NoBrowser;
        public bool ForceInstaller;
        public string InstallDir = "";
        public string Profile = "";
        public string Source = "";
        public string MaxPhase = "";
        public string ReportPath = "";
        public string LogFile = "";

        public static SetupOptions Parse(string[] args)
        {
            SetupOptions o = new SetupOptions();
            for (int i = 0; i < (args == null ? 0 : args.Length); i++)
            {
                string a = args[i] ?? "";
                string key = a;
                string val = null;
                int eq = a.IndexOf('=');
                if (eq > 0) { key = a.Substring(0, eq); val = a.Substring(eq + 1); }
                switch (key.ToLowerInvariant())
                {
                    case "--detect": o.DetectOnly = true; break;
                    case "--install": o.ForceInstaller = true; break;
                    case "--auto-install": o.AutoInstall = true; o.ForceInstaller = true; break;
                    case "--auto-exit": o.AutoExit = true; break;
                    case "--no-shortcut": o.NoShortcut = true; break;
                    case "--no-launch": o.NoLaunch = true; break;
                    case "--no-browser": o.NoBrowser = true; break;
                    case "--install-dir":
                        o.InstallDir = val ?? Next(args, ref i); o.ForceInstaller = true; break;
                    case "--profile":
                        o.Profile = (val ?? Next(args, ref i)).Trim().ToLowerInvariant(); break;
                    case "--source":
                        o.Source = val ?? Next(args, ref i); break;
                    case "--max-phase":
                        o.MaxPhase = (val ?? Next(args, ref i)).Trim().ToLowerInvariant(); break;
                    case "--report":
                        o.ReportPath = val ?? Next(args, ref i); break;
                    case "--log-file":
                        o.LogFile = val ?? Next(args, ref i); break;
                }
            }
            return o;
        }

        private static string Next(string[] args, ref int i)
        {
            if (args != null && i + 1 < args.Length) { i++; return args[i] ?? ""; }
            return "";
        }
    }

    internal sealed class DriveItem
    {
        public string Root = "";
        public string Label = "";
        public double FreeGb;
        public double TotalGb;

        public string ShortText()
        {
            return Root.TrimEnd('\\') + " 可用 " + FreeGb.ToString("0.0", CultureInfo.InvariantCulture) + " GB";
        }
    }

    internal sealed class HardwareInfo
    {
        public string CpuName = "";
        public int Cores;
        public int Threads;
        public double RamGb;
        public string GpuName = "";
        public int VramMb;
        public bool HasNvidia;
        public string GpuDriver = "";
        public string GpuFallback = "";
        public List<DriveItem> Drives = new List<DriveItem>();
        public string ExistingDir = "";
        public string ExistingVersion = "";
        public string ExistingProfile = "";
        public bool Python312;
        public string PythonDisplay = "";
        public string RecommendedDir = "";
        public string RecommendedProfile = "full";
        public double RequiredFreeGb = 22;
        public string Reason = "";

        public DriveItem FindDrive(string path)
        {
            try
            {
                if (String.IsNullOrEmpty(path)) return null;
                string root = Path.GetPathRoot(Path.GetFullPath(path));
                if (String.IsNullOrEmpty(root)) return null;
                if (root.Length == 2) root += "\\";
                foreach (DriveItem d in Drives)
                {
                    if (String.Equals(d.Root, root, StringComparison.OrdinalIgnoreCase)) return d;
                }
            }
            catch { }
            return null;
        }

        public string DrivesText()
        {
            List<string> parts = new List<string>();
            foreach (DriveItem d in Drives)
            {
                if (d.Root.StartsWith("C:", StringComparison.OrdinalIgnoreCase)) continue;
                parts.Add(d.ShortText());
            }
            if (parts.Count == 0)
            {
                foreach (DriveItem d in Drives) parts.Add(d.ShortText());
            }
            return String.Join("  ·  ", parts.ToArray());
        }

        public string ToReport()
        {
            StringBuilder sb = new StringBuilder();
            sb.AppendLine("version=" + Program.AppVersion);
            sb.AppendLine("cpu=" + OneLine(CpuName));
            sb.AppendLine("cores=" + Cores);
            sb.AppendLine("threads=" + Threads);
            sb.AppendLine("ram_gb=" + RamGb.ToString("0.0", CultureInfo.InvariantCulture));
            sb.AppendLine("gpu=" + OneLine(GpuName));
            sb.AppendLine("vram_mb=" + VramMb);
            sb.AppendLine("nvidia=" + (HasNvidia ? "true" : "false"));
            sb.AppendLine("gpu_driver=" + OneLine(GpuDriver));
            foreach (DriveItem d in Drives)
            {
                sb.AppendLine("drive." + d.Root.TrimEnd('\\') + "=" + d.FreeGb.ToString("0.0", CultureInfo.InvariantCulture) + "/" + d.TotalGb.ToString("0.0", CultureInfo.InvariantCulture));
            }
            sb.AppendLine("recommended_dir=" + RecommendedDir);
            sb.AppendLine("recommended_profile=" + RecommendedProfile);
            sb.AppendLine("required_free_gb=" + RequiredFreeGb.ToString("0.0", CultureInfo.InvariantCulture));
            sb.AppendLine("existing_dir=" + ExistingDir);
            sb.AppendLine("existing_version=" + ExistingVersion);
            sb.AppendLine("python312=" + (Python312 ? "true" : "false"));
            sb.AppendLine("python=" + OneLine(PythonDisplay));
            sb.AppendLine("reason=" + OneLine(Reason));
            return sb.ToString();
        }

        private static string OneLine(string s)
        {
            if (s == null) return "";
            return s.Replace("\r", " ").Replace("\n", " ").Trim();
        }
    }

    internal static class HardwareDetector
    {
        public static HardwareInfo Detect()
        {
            HardwareInfo h = new HardwareInfo();
            DetectCpuRam(h);
            DetectNvidia(h);
            DetectVideoFallback(h);
            DetectDrives(h);
            DetectExisting(h);
            DetectPython(h);
            PickPlan(h);
            return h;
        }

        private static void DetectCpuRam(HardwareInfo h)
        {
            try
            {
                using (ManagementObjectSearcher s = new ManagementObjectSearcher("SELECT Name, NumberOfCores, NumberOfLogicalProcessors FROM Win32_Processor"))
                {
                    foreach (ManagementObject mo in s.Get())
                    {
                        h.CpuName = Convert.ToString(mo["Name"] ?? "").Trim();
                        h.Cores = ToInt(mo["NumberOfCores"]);
                        h.Threads = ToInt(mo["NumberOfLogicalProcessors"]);
                        break;
                    }
                }
            }
            catch { }
            try
            {
                using (ManagementObjectSearcher s = new ManagementObjectSearcher("SELECT TotalPhysicalMemory FROM Win32_ComputerSystem"))
                {
                    foreach (ManagementObject mo in s.Get())
                    {
                        double bytes = ToDouble(mo["TotalPhysicalMemory"]);
                        h.RamGb = Math.Round(bytes / 1073741824.0, 1);
                        break;
                    }
                }
            }
            catch { }
            if (h.CpuName.Length == 0) h.CpuName = "未知处理器";
        }

        private static void DetectNvidia(HardwareInfo h)
        {
            List<string> candidates = new List<string>();
            try
            {
                string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
                foreach (string dir in pathEnv.Split(';'))
                {
                    string d = dir.Trim().Trim('"');
                    if (d.Length == 0) continue;
                    try
                    {
                        string exe = Path.Combine(d, "nvidia-smi.exe");
                        if (File.Exists(exe) && !candidates.Contains(exe)) candidates.Add(exe);
                    }
                    catch { }
                }
            }
            catch { }
            try
            {
                string sys = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "System32", "nvidia-smi.exe");
                if (File.Exists(sys) && !candidates.Contains(sys)) candidates.Add(sys);
            }
            catch { }
            foreach (string exe in candidates)
            {
                string outp = RunCapture(exe, "--query-gpu=name,memory.total,driver_version --format=csv,noheader", 4500);
                if (String.IsNullOrEmpty(outp)) continue;
                foreach (string raw in outp.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    string[] cols = raw.Split(',');
                    if (cols.Length < 2) continue;
                    string name = cols[0].Trim();
                    int mb = 0;
                    Match m = Regex.Match(cols[1], @"(\d+)");
                    if (m.Success) int.TryParse(m.Groups[1].Value, out mb);
                    string drv = cols.Length > 2 ? cols[2].Trim() : "";
                    if (mb > h.VramMb || !h.HasNvidia)
                    {
                        h.GpuName = name;
                        h.VramMb = mb;
                        h.GpuDriver = drv;
                        h.HasNvidia = true;
                    }
                }
                if (h.HasNvidia) break;
            }
            if (!h.HasNvidia)
            {
                // 某些环境 PATH 中找不到 nvidia-smi，再尝试一次直接调用（可能由系统别名解析）
                string outp = RunCapture("nvidia-smi.exe", "--query-gpu=name,memory.total,driver_version --format=csv,noheader", 3500);
                if (!String.IsNullOrEmpty(outp))
                {
                    string[] cols = outp.Trim().Split(',');
                    if (cols.Length >= 2)
                    {
                        h.GpuName = cols[0].Trim();
                        Match m = Regex.Match(cols[1], @"(\d+)");
                        if (m.Success) int.TryParse(m.Groups[1].Value, out h.VramMb);
                        h.GpuDriver = cols.Length > 2 ? cols[2].Trim() : "";
                        h.HasNvidia = h.VramMb > 0;
                    }
                }
            }
        }

        private static void DetectVideoFallback(HardwareInfo h)
        {
            try
            {
                using (ManagementObjectSearcher s = new ManagementObjectSearcher("SELECT Name, AdapterRAM FROM Win32_VideoController"))
                {
                    foreach (ManagementObject mo in s.Get())
                    {
                        string name = Convert.ToString(mo["Name"] ?? "").Trim();
                        if (name.Length == 0) continue;
                        if (h.GpuFallback.Length == 0) h.GpuFallback = name;
                        if (name.IndexOf("NVIDIA", StringComparison.OrdinalIgnoreCase) >= 0 && !h.HasNvidia)
                        {
                            h.GpuName = name;
                            h.HasNvidia = true;
                        }
                    }
                }
            }
            catch { }
            if (!h.HasNvidia && h.GpuFallback.Length == 0) h.GpuFallback = "未检测到独立显卡";
        }

        private static void DetectDrives(HardwareInfo h)
        {
            List<DriveItem> list = new List<DriveItem>();
            try
            {
                foreach (DriveInfo di in DriveInfo.GetDrives())
                {
                    try
                    {
                        if (di.DriveType != DriveType.Fixed || !di.IsReady) continue;
                        if (di.TotalSize <= 0) continue;
                        DriveItem item = new DriveItem();
                        item.Root = di.RootDirectory.FullName;
                        item.Label = di.VolumeLabel ?? "";
                        item.FreeGb = di.AvailableFreeSpace / 1073741824.0;
                        item.TotalGb = di.TotalSize / 1073741824.0;
                        list.Add(item);
                    }
                    catch { }
                }
            }
            catch { }
            list = list.OrderBy(d => d.Root, StringComparer.OrdinalIgnoreCase).ToList();
            h.Drives = list;
        }

        private static void DetectExisting(HardwareInfo h)
        {
            List<string> candidates = new List<string>();
            foreach (DriveItem d in h.Drives) candidates.Add(Path.Combine(d.Root, "VoiceTrace"));
            try
            {
                string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                if (!String.IsNullOrEmpty(local)) candidates.Add(Path.Combine(local, "VoiceTrace"));
            }
            catch { }
            foreach (string dir in candidates)
            {
                try
                {
                    if (File.Exists(Path.Combine(dir, "app.py")) && File.Exists(Path.Combine(dir, "VERSION")))
                    {
                        h.ExistingDir = dir;
                        h.ExistingVersion = File.ReadAllText(Path.Combine(dir, "VERSION")).Trim();
                        try
                        {
                            string infoPath = Path.Combine(dir, @"data\install_info.txt");
                            if (File.Exists(infoPath))
                            {
                                foreach (string line in File.ReadAllLines(infoPath))
                                {
                                    if (line.StartsWith("profile=", StringComparison.OrdinalIgnoreCase))
                                        h.ExistingProfile = line.Substring(8).Trim().ToLowerInvariant();
                                }
                            }
                        }
                        catch { }
                        if (String.IsNullOrEmpty(h.ExistingProfile)) h.ExistingProfile = "full";
                        break;
                    }
                }
                catch { }
            }
        }

        private static void DetectPython(HardwareInfo h)
        {
            h.PythonDisplay = "未检测到 Python 3.12，安装时自动准备";
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            string[] paths = new string[]
            {
                Path.Combine(local, @"Programs\Python\Python312\python.exe"),
                Path.Combine(pf, @"Python312\python.exe")
            };
            foreach (string p in paths)
            {
                try
                {
                    if (File.Exists(p))
                    {
                        h.Python312 = true;
                        h.PythonDisplay = "已检测到 Python 3.12（将直接复用）";
                        return;
                    }
                }
                catch { }
            }
            string v = RunCapture("py.exe", "-3.12 --version", 1600);
            if (v == null || v.IndexOf("Python 3.12", StringComparison.OrdinalIgnoreCase) < 0)
                v = RunCapture("python.exe", "--version", 1600);
            if (v != null && v.IndexOf("Python 3.12", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                h.Python312 = true;
                h.PythonDisplay = "已检测到 Python 3.12（将直接复用）";
            }
        }

        private static void PickPlan(HardwareInfo h)
        {
            const double needFull = 22.0;
            const double needAudio = 18.0;
            const double needLite = 8.0;
            bool canFull = h.HasNvidia && h.VramMb >= 11500;
            bool canAudioGpu = h.HasNvidia && h.VramMb >= 7500;
            string baseProfile = canFull ? "full" : (canAudioGpu ? "audio" : "lite");
            double baseNeed = baseProfile == "full" ? needFull : (baseProfile == "audio" ? needAudio : needLite);

            DriveItem existingDrive = String.IsNullOrEmpty(h.ExistingDir) ? null : h.FindDrive(h.ExistingDir);
            DriveItem dDrive = null;
            foreach (DriveItem d in h.Drives)
            {
                if (d.Root.TrimEnd('\\').Equals("D:", StringComparison.OrdinalIgnoreCase)) { dDrive = d; break; }
            }
            DriveItem maxDrive = null;
            foreach (DriveItem d in h.Drives)
            {
                if (maxDrive == null || d.FreeGb > maxDrive.FreeGb) maxDrive = d;
            }
            if (dDrive == null && existingDrive == null) dDrive = maxDrive;

            h.RecommendedProfile = baseProfile;
            h.RequiredFreeGb = baseNeed;

            string dir = "";
            if (existingDrive != null)
            {
                dir = h.ExistingDir;
            }
            else
            {
                DriveItem pick = null;
                if (dDrive != null && dDrive.FreeGb >= baseNeed) pick = dDrive;
                else if (maxDrive != null && maxDrive.FreeGb >= baseNeed) pick = maxDrive;
                else pick = dDrive ?? maxDrive;
                if (pick != null) dir = Path.Combine(pick.Root, "VoiceTrace");
            }
            h.RecommendedDir = String.IsNullOrEmpty(dir) ? @"D:\VoiceTrace" : dir;

            DriveItem rd = h.FindDrive(h.RecommendedDir);
            string reason = "";
            if (canFull)
            {
                if (rd != null && rd.FreeGb < needFull)
                {
                    if (rd.FreeGb >= needAudio)
                    {
                        h.RecommendedProfile = "audio";
                        h.RequiredFreeGb = needAudio;
                        reason = String.Format(CultureInfo.InvariantCulture,
                            "检测到 NVIDIA 显卡（约 {0} GB 显存），但目标盘可用空间不足 {1} GB，自动推荐「本地音频优先版」。", h.VramMb / 1024.0, needFull);
                    }
                    else if (rd.FreeGb >= needLite)
                    {
                        h.RecommendedProfile = "lite";
                        h.RequiredFreeGb = needLite;
                        reason = String.Format(CultureInfo.InvariantCulture,
                            "检测到 NVIDIA 显卡（约 {0} GB 显存），但目标盘可用空间不足 {1} GB，自动推荐「极速轻量版」（实时码表 + 音频文件报告，约 {2} GB）。", h.VramMb / 1024.0, needFull, needLite);
                    }
                    else
                    {
                        h.RecommendedProfile = "audio";
                        h.RequiredFreeGb = needAudio;
                        reason = String.Format(CultureInfo.InvariantCulture,
                            "检测到 NVIDIA 显卡（约 {0} GB 显存），但目标盘可用空间不足 {1} GB，自动推荐「本地音频优先版」。", h.VramMb / 1024.0, needFull);
                    }
                }
                else
                {
                    reason = String.Format(CultureInfo.InvariantCulture,
                        "检测到 NVIDIA 显卡（约 {0} GB 显存），满足视频全功能要求，自动推荐「完整本地版」。", h.VramMb / 1024.0);
                }
            }
            else if (canAudioGpu)
            {
                if (rd != null && rd.FreeGb < needAudio && rd.FreeGb >= needLite)
                {
                    h.RecommendedProfile = "lite";
                    h.RequiredFreeGb = needLite;
                    reason = String.Format(CultureInfo.InvariantCulture,
                        "检测到 NVIDIA 显卡（约 {0} GB 显存），但目标盘可用空间不足 {1} GB，自动推荐「极速轻量版」（实时码表 + 音频文件报告，约 {2} GB）。", h.VramMb / 1024.0, needAudio, needLite);
                }
                else
                {
                    h.RecommendedProfile = "audio";
                    h.RequiredFreeGb = needAudio;
                    reason = String.Format(CultureInfo.InvariantCulture,
                        "检测到 NVIDIA 显卡（约 {0} GB 显存）：可流畅运行本地音频/歌唱/修音/同曲鉴定，自动跳过画面 AI 模型，选择「本地音频优先版」。", h.VramMb / 1024.0);
                }
            }
            else if (h.HasNvidia)
            {
                h.RecommendedProfile = "lite";
                h.RequiredFreeGb = needLite;
                reason = String.Format(CultureInfo.InvariantCulture,
                    "检测到 NVIDIA 显卡但显存约 {0} GB，低于 8 GB：自动推荐「极速轻量版」（实时码表 + 音频文件报告，约 {1} GB 空间）。", h.VramMb / 1024.0, needLite);
            }
            else
            {
                h.RecommendedProfile = "lite";
                h.RequiredFreeGb = needLite;
                reason = "未检测到 NVIDIA 显卡：自动推荐「极速轻量版」（实时码表 + 音频文件报告，CPU 即可运行，磁盘至少 8 GB；不含视频画面、人声分离、同曲鉴定）。";
            }
            h.Reason = reason;

            string vers = h.ExistingVersion.Length > 0 ? " v" + h.ExistingVersion : "";
            if (!String.IsNullOrEmpty(h.ExistingDir))
            {
                string existingProf = String.IsNullOrEmpty(h.ExistingProfile) ? "full" : h.ExistingProfile;
                if (h.RecommendedProfile == "lite" && existingProf != "lite")
                {
                    // 已有完整版 / 音频优先版时，极速轻量版单独装到同级 VoiceTraceLite 目录，避免切换原安装的启动模式
                    string liteDir = Path.Combine(Path.GetPathRoot(h.ExistingDir), "VoiceTraceLite");
                    h.RecommendedDir = liteDir;
                    h.Reason += " 检测到已有安装：" + h.ExistingDir + vers + "（" + ProfileDisplayName(existingProf) + "）；极速轻量版将单独安装到 " + liteDir + "，不覆盖原版本。";
                }
                else
                {
                    h.Reason += " 检测到已有安装：" + h.ExistingDir + vers + "，将直接在该目录补齐或修复。";
                }
            }
            DriveItem finalDrive = h.FindDrive(h.RecommendedDir);
            if (finalDrive != null && finalDrive.FreeGb < h.RequiredFreeGb)
            {
                h.Reason += String.Format(CultureInfo.InvariantCulture, " 当前推荐盘可用 {0:0.0} GB，低于建议 {1:0} GB，请选择空间更大的磁盘或清理磁盘。", finalDrive.FreeGb, h.RequiredFreeGb);
            }
        }

        private static string ProfileDisplayName(string profile)
        {
            if (profile == "full") return "完整本地版";
            if (profile == "audio") return "本地音频优先版";
            if (profile == "lite") return "极速轻量版";
            return profile ?? "";
        }

        private static int ToInt(object o)
        {
            try { return Convert.ToInt32(o, CultureInfo.InvariantCulture); } catch { return 0; }
        }

        private static double ToDouble(object o)
        {
            try { return Convert.ToDouble(o, CultureInfo.InvariantCulture); } catch { return 0; }
        }

        internal static string RunCapture(string exe, string args, int timeoutMs)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(exe, args);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                psi.StandardErrorEncoding = Encoding.UTF8;
                using (Process p = Process.Start(psi))
                {
                    StringBuilder sb = new StringBuilder();
                    p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) sb.AppendLine(e.Data); };
                    p.BeginOutputReadLine();
                    if (!p.WaitForExit(timeoutMs))
                    {
                        try { p.Kill(); } catch { }
                        return "";
                    }
                    p.WaitForExit();
                    return sb.ToString().Trim();
                }
            }
            catch { return ""; }
        }
    }

    internal enum StepStatus
    {
        Pending = 0,
        Running = 1,
        Done = 2,
        Skipped = 3,
        Error = 4
    }

    internal sealed class InstallStep
    {
        public string Id = "";
        public string Title = "";
        public string Hint = "";
        public int Weight;
        public StepStatus Status = StepStatus.Pending;
        public double Fraction;
        public bool HasExplicitFraction;
        public bool Excluded;
        public string Detail = "";
        public DateTime StartedAt;

        public InstallStep Clone()
        {
            InstallStep s = new InstallStep();
            s.Id = Id; s.Title = Title; s.Hint = Hint; s.Weight = Weight;
            s.Status = Status; s.Fraction = Fraction; s.HasExplicitFraction = HasExplicitFraction;
            s.Excluded = Excluded;
            s.Detail = Detail; s.StartedAt = StartedAt;
            return s;
        }
    }

    internal sealed class InstallerEngine
    {
        private readonly SetupOptions _opt;
        private readonly string _installerExe;
        private readonly string _installerDir;
        private readonly string _targetDir;
        private readonly string _profile;
        private readonly object _sync = new object();
        private readonly object _procLock = new object();
        private readonly List<InstallStep> _steps = new List<InstallStep>();
        private readonly List<string> _logLines = new List<string>();
        private Process _activeProcess;
        private volatile bool _cancelRequested;
        private bool _modelsHasAggregate;
        private double _modelsProgressFraction;
        private string _zipPath = "";
        private string _extractDetail = "";
        private string _finishDetail = "";
        private EnvironmentReport _envReport;

        public Action<bool, bool, string> OnFinished;
        public bool Succeeded;
        public bool Cancelled;
        public bool Launched;
        public string ErrorMessage = "";
        public string ErrorAdvice = "";
        public string TargetDir { get { return _targetDir; } }
        public string Profile { get { return _profile; } }

        public InstallerEngine(SetupOptions opt, string installerExe, string targetDir, string profile)
        {
            _opt = opt;
            _installerExe = installerExe;
            _installerDir = Path.GetDirectoryName(installerExe);
            _targetDir = Path.GetFullPath(targetDir);
            _profile = (profile == "full") ? "full" : (profile == "lite" ? "lite" : "audio");
            BuildSteps();
        }

        private InstallStep AddStep(string id, string title, string hint, int weight)
        {
            InstallStep s = new InstallStep();
            s.Id = id; s.Title = title; s.Hint = hint; s.Weight = weight;
            _steps.Add(s);
            return s;
        }

        private void BuildSteps()
        {
            bool lite = _profile == "lite";
            AddStep("preflight", "检测运行环境并自动补齐", "Windows 64 位、PowerShell、VC++ 运行库、目录权限、旧进程与网络", 3);
            AddStep("download", "准备一键安装包", "约 75 MB · 多源并发测速 + 多线程分块下载（支持断点续传）", 6);
            AddStep("extract", "解压程序与基础资源", "源码、网页界面与 SOFIA / MediaPipe 小模型", 3);
            AddStep("copy", "写入客户端启动器", "安装完成后同一个 exe 即启动入口", 1);
            AddStep("python", "准备 Python 3.12 运行环境", "已安装则复用；缺失时自动从国内镜像静默安装并校验", 4);
            AddStep("venv", "创建独立虚拟环境 (.venv)", "不污染系统 Python", 2);
            AddStep("deps", "安装并校验 Python 依赖",
                lite ? "极速轻量版：CPU 版 PyTorch / FastAPI / 歌曲复核 demucs + scipy 等约 0.8 GB · uv 多连接并发安装 + pip 自动回退 + 导入自检"
                     : "PyTorch / FastAPI 等约 5 GB · uv 多连接并发安装 + pip 自动回退 + 导入自检",
                lite ? 8 : 16);
            AddStep("ffmpeg", "准备并校验 FFmpeg 音视频工具", "优先复用依赖内置版本，多源回退", 3);
            int modelWeight = lite ? 22 : (27 + 8 + 3 + 2 + (_profile == "full" ? 7 : 0));
            AddStep("models", lite ? "下载并校验双旗舰与歌曲复核模型（AASIST4 + Spectra + SOFIA + AST + Demucs）" : "并行下载并校验全部检测模型",
                lite ? "约 3.8 GB · 多文件同时下载 + 8 MB 分块并发 · 自动选最快镜像并支持断点续传"
                     : "多文件同时下载 + 8 MB 分块并发 · 约 5–6 GB · 自动选最快镜像并支持断点续传",
                modelWeight);
            AddStep("finish", "创建快捷方式与最终全量自检", "校验文件、Python、依赖、FFmpeg 与全部所选模型", 2);
            InstallStep launch = AddStep("launch", lite ? "启动声鉴 VoiceTrace 极速版" : "启动声鉴 VoiceTrace", "自动打开启动窗口与本地检测台", 2);
            if (_opt.NoLaunch)
            {
                launch.Status = StepStatus.Skipped;
                launch.Excluded = true;
                launch.Detail = "已关闭自动启动";
            }
        }

        public List<InstallStep> GetStepsSnapshot()
        {
            lock (_sync)
            {
                List<InstallStep> list = new List<InstallStep>();
                foreach (InstallStep s in _steps) list.Add(s.Clone());
                return list;
            }
        }

        public bool IsFinished { get; private set; }

        public void RequestCancel()
        {
            _cancelRequested = true;
            KillActiveProcess();
        }

        private void KillActiveProcess()
        {
            Process p = null;
            lock (_procLock) { p = _activeProcess; }
            if (p == null) return;
            try
            {
                if (!p.HasExited)
                {
                    ProcessStartInfo psi = new ProcessStartInfo("taskkill.exe", "/PID " + p.Id + " /T /F");
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.RedirectStandardOutput = true;
                    psi.RedirectStandardError = true;
                    using (Process k = Process.Start(psi))
                    {
                        try { k.WaitForExit(2500); } catch { }
                    }
                }
            }
            catch { }
            try { if (!p.HasExited) p.Kill(); } catch { }
        }

        private void Log(string msg)
        {
            string line = "[" + DateTime.Now.ToString("HH:mm:ss") + "] " + msg;
            lock (_sync)
            {
                _logLines.Add(line);
                if (_logLines.Count > 4000) _logLines.RemoveRange(0, 800);
            }
            if (!String.IsNullOrEmpty(_opt.LogFile))
            {
                try { File.AppendAllText(_opt.LogFile, line + Environment.NewLine, new UTF8Encoding(false)); } catch { }
            }
        }

        public string GetLogText()
        {
            lock (_sync) { return String.Join(Environment.NewLine, _logLines.ToArray()); }
        }

        private void UpdateStep(int idx, string detail, double fraction)
        {
            lock (_sync)
            {
                if (idx < 0 || idx >= _steps.Count) return;
                InstallStep s = _steps[idx];
                if (detail != null) s.Detail = detail;
                if (fraction >= 0)
                {
                    s.HasExplicitFraction = true;
                    s.Fraction = Math.Max(0, Math.Min(0.99, fraction));
                }
            }
        }

        private void SetDetail(int idx, string detail)
        {
            lock (_sync)
            {
                if (idx >= 0 && idx < _steps.Count) _steps[idx].Detail = detail ?? "";
            }
        }

        public int GetOverallPercent()
        {
            lock (_sync)
            {
                double total = 0;
                double done = 0;
                DateTime now = DateTime.Now;
                foreach (InstallStep s in _steps)
                {
                    if (s.Excluded) continue;
                    total += s.Weight;
                    if (s.Status == StepStatus.Done) done += s.Weight;
                    else if (s.Status == StepStatus.Running)
                    {
                        double f;
                        if (s.HasExplicitFraction) f = s.Fraction;
                        else
                        {
                            double sec = Math.Max(0, (now - s.StartedAt).TotalSeconds);
                            f = Math.Min(0.94, 0.04 + 0.90 * (1.0 - Math.Exp(-sec / 70.0)));
                        }
                        done += s.Weight * f;
                    }
                }
                if (total <= 0) return IsFinished && Succeeded ? 100 : 0;
                int pct = (int)Math.Round(100.0 * done / total);
                if (pct < 0) pct = 0;
                if (pct > 100) pct = 100;
                return pct;
            }
        }

        public void Run()
        {
            ErrorMessage = "";
            ErrorAdvice = "";
            Succeeded = false;
            Cancelled = false;
            Launched = false;
            try
            {
                int count;
                lock (_sync) { count = _steps.Count; }
                for (int i = 0; i < count; i++)
                {
                    InstallStep st;
                    lock (_sync) { st = _steps[i]; }
                    if (st.Status == StepStatus.Skipped) continue;
                    if (_cancelRequested)
                    {
                        Cancelled = true;
                        SkipRemaining(i, "已取消");
                        break;
                    }
                    lock (_sync)
                    {
                        st.Status = StepStatus.Running;
                        st.StartedAt = DateTime.Now;
                        st.Fraction = 0;
                        st.HasExplicitFraction = false;
                        st.Detail = "准备中…";
                    }
                    Log("==> [" + (i + 1) + "/" + count + "] " + st.Title);
                    Exception lastEx = null;
                    int maxAttempts = MaxAttemptsFor(st.Id);
                    for (int attempt = 1; attempt <= maxAttempts; attempt++)
                    {
                        try
                        {
                            ExecuteStep(i, st);
                            lastEx = null;
                            break;
                        }
                        catch (OperationCanceledException) { throw; }
                        catch (Exception ex)
                        {
                            lastEx = ex;
                            if (attempt >= maxAttempts || !CanAutoRecover(st.Id, ex)) break;
                            Log("!! 第 " + attempt + " 次执行失败：" + st.Title + " — " + ex.Message);
                            Log("↻ 自动恢复（" + attempt + "/" + (maxAttempts - 1) + "）：" + Shorten(ex.Message, 90) + "；自动修复处理后重试…");
                            UpdateStep(i, "自动恢复（" + attempt + "/" + (maxAttempts - 1) + "）：" + Shorten(ex.Message, 40) + " · 正在修复后重试", -1);
                            try { PrepareAutoRecovery(i, st, ex, attempt); }
                            catch (OperationCanceledException) { throw; }
                            catch (Exception rex) { Log("自动恢复预处理提示：" + rex.Message); }
                            if (_cancelRequested) throw new OperationCanceledException();
                            Thread.Sleep(900 * attempt);
                            lock (_sync)
                            {
                                _steps[i].Status = StepStatus.Running;
                                _steps[i].Fraction = 0;
                                _steps[i].HasExplicitFraction = false;
                                _steps[i].Detail = "自动恢复完成，正在重试…";
                            }
                        }
                    }
                    try
                    {
                        if (lastEx != null) throw lastEx;
                        if (_cancelRequested) throw new OperationCanceledException();
                        string doneDetail = null;
                        lock (_sync)
                        {
                            doneDetail = _steps[i].Detail;
                            _steps[i].Status = StepStatus.Done;
                            _steps[i].Fraction = 1;
                            _steps[i].HasExplicitFraction = true;
                        }
                        Log("<== 完成：" + st.Title + (String.IsNullOrEmpty(doneDetail) ? "" : " — " + doneDetail));
                    }
                    catch (OperationCanceledException)
                    {
                        Cancelled = true;
                        lock (_sync) { _steps[i].Status = StepStatus.Skipped; _steps[i].Detail = "已取消"; }
                        SkipRemaining(i + 1, "已取消");
                        Log("用户取消安装。");
                        break;
                    }
                    catch (Exception ex)
                    {
                        ErrorMessage = st.Title + "：" + ex.Message;
                        ErrorAdvice = RecoveryAdvice.ForMessage(ex.Message);
                        lock (_sync) { _steps[i].Status = StepStatus.Error; _steps[i].Detail = ex.Message; }
                        Log("!! 失败：" + st.Title + " — " + ex.Message);
                        Log("诊断建议：" + ErrorAdvice);
                        SkipRemaining(i + 1, "未执行（前一步失败）");
                        break;
                    }
                    if (!String.IsNullOrEmpty(_opt.MaxPhase) && String.Equals(st.Id, _opt.MaxPhase, StringComparison.OrdinalIgnoreCase))
                    {
                        SkipRemaining(i + 1, "已按测试参数停止");
                        _finishDetail = "已按测试参数在阶段 [" + st.Id + "] 后停止";
                        break;
                    }
                }
                if (ErrorMessage.Length == 0 && !Cancelled) Succeeded = true;
            }
            catch (Exception ex)
            {
                ErrorMessage = ex.Message;
                ErrorAdvice = RecoveryAdvice.ForMessage(ex.Message);
                Succeeded = false;
                Log("!! 安装引擎异常：" + ex.Message);
            }
            finally
            {
                IsFinished = true;
                try { if (OnFinished != null) OnFinished(Succeeded, Cancelled, ErrorMessage); } catch { }
            }
        }

        // ---------------- v1.38 自动恢复策略 ----------------

        private int MaxAttemptsFor(string stepId)
        {
            switch (stepId)
            {
                case "preflight": return 1;
                case "download": return 2;
                case "extract": return 2;
                case "copy": return 3;
                case "python": return 2;
                case "venv": return 2;
                case "deps": return 2;      // 每次失败后准备恢复（清缓存/补 VC++）再重跑
                case "ffmpeg": return 2;
                case "models": return 3;    // 网络抖动时自动进行 2 轮续传重试
                case "finish": return 2;
                default: return 1;
            }
        }

        private static bool HasText(string text, params string[] words)
        {
            if (String.IsNullOrEmpty(text)) return false;
            foreach (string w in words)
            {
                if (!String.IsNullOrEmpty(w) && text.IndexOf(w, StringComparison.OrdinalIgnoreCase) >= 0) return true;
            }
            return false;
        }

        private bool CanAutoRecover(string stepId, Exception ex)
        {
            if (stepId == "preflight" || stepId == "launch") return false;
            string m = ex != null ? (ex.Message ?? "") : "";
            if (HasText(m, "需要 64 位 Windows", "需要 Windows 10", "不能直接安装到磁盘根目录", "安装目录不可写或无法创建", "路径过长", "文件名或扩展名太长"))
                return false;
            return true;
        }

        private static void TryDeleteDirectory(string dir, Action<string> log)
        {
            try
            {
                if (!Directory.Exists(dir)) return;
                try
                {
                    foreach (string f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories))
                    {
                        try { File.SetAttributes(f, FileAttributes.Normal); } catch { }
                    }
                }
                catch { }
                Directory.Delete(dir, true);
                if (log != null) log("已清理目录：" + dir);
            }
            catch (Exception ex)
            {
                if (log != null) log("清理目录提示（" + dir + "）：" + ex.Message);
            }
        }

        private static bool IsPackageCorruption(Exception ex)
        {
            string m = ex != null ? (ex.Message ?? "") : "";
            return HasText(m, "SHA-256", "校验", "版本", "不是有效的 ZIP", "结构不完整", "文件数异常", "文件过小", "安装包", "Central Directory", "corrupt", "InvalidData");
        }

        private void PrepareAutoRecovery(int idx, InstallStep st, Exception ex, int failedAttempt)
        {
            string id = st.Id;
            string msg = ex != null ? (ex.Message ?? "") : "";
            if (HasText(msg, "磁盘空间不足", "空间不足", "No space", "not enough space", "ENOSPC", "There is not enough space"))
            {
                Log("检测到磁盘空间不足，自动清理可安全删除的缓存、临时文件与旧版本缓存…");
                EnvironmentDoctor.CleanupForDiskSpace(_targetDir, Log);
            }
            if (HasText(msg, "正在使用", "being used", "另一个程序", "被占用", "无法写入", "拒绝访问", "Access denied", "UnauthorizedAccess", "无法访问"))
            {
                int killed = EnvironmentDoctor.StopTargetProcesses(_targetDir, Log);
                if (killed > 0) Log("已自动关闭占用安装目录的旧进程（" + killed + " 个）");
                Thread.Sleep(600);
            }
            switch (id)
            {
                case "download":
                    if (IsPackageCorruption(ex))
                    {
                        string cacheDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoiceTraceSetup", "cache");
                        string cache = Path.Combine(cacheDir, "VoiceTrace-OneClick-Setup-v" + Program.AppVersion + ".zip");
                        TryDeleteFile(cache);
                        TryDeleteFile(cache + ".part");
                        TryDeleteDirectory(cache + ".part.vtdl", Log);
                        Log("已清理损坏/校验失败的安装包缓存，重试时将重新下载");
                    }
                    else
                    {
                        Log("网络类失败：保留已下载分片（.part / .vtdl），重试时自动续传");
                    }
                    _zipPath = "";
                    break;
                case "extract":
                    EnvironmentDoctor.StopTargetProcesses(_targetDir, Log);
                    if (HasText(msg, "CRC", "Central Directory", "corrupt", "InvalidData", "损坏", "不是有效", "解压", "invalid", "End of Central Directory"))
                    {
                        string cacheDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoiceTraceSetup", "cache");
                        string fullZip = "";
                        try { fullZip = String.IsNullOrEmpty(_zipPath) ? "" : Path.GetFullPath(_zipPath); } catch { }
                        if (fullZip.Length > 0 && fullZip.StartsWith(cacheDir, StringComparison.OrdinalIgnoreCase))
                        {
                            TryDeleteFile(fullZip);
                            TryDeleteDirectory(fullZip + ".vtdl", Log);
                        }
                        _zipPath = "";
                        Log("检测到安装包解压数据损坏，正在自动重新准备安装包…");
                        UpdateStep(idx, "安装包损坏，正在自动重新下载/准备…", -1);
                        DoDownload(idx);
                        ValidatePackageZip(_zipPath);
                    }
                    break;
                case "copy":
                    EnvironmentDoctor.StopTargetProcesses(_targetDir, Log);
                    Thread.Sleep(500);
                    break;
                case "python":
                    try
                    {
                        string tmp = Path.Combine(_targetDir, @"data\.tmp");
                        if (Directory.Exists(tmp)) foreach (string f in Directory.GetFiles(tmp, "python-3.12*.exe")) TryDeleteFile(f);
                    }
                    catch { }
                    break;
                case "venv":
                    EnvironmentDoctor.StopTargetProcesses(_targetDir, Log);
                    if (EnvironmentDoctor.FindPython312Exe().Length == 0)
                    {
                        Log("虚拟环境恢复：未找到可用的 Python 3.12（64 位），先自动补齐 Python 再重建 .venv");
                        UpdateStep(idx, "未找到 Python 3.12，正在自动补齐…", -1);
                        try { RunPhase(idx, "python", null); }
                        catch (Exception pex) { Log("自动补齐 Python 仍失败：" + pex.Message); }
                    }
                    TryDeleteDirectory(Path.Combine(_targetDir, ".venv"), Log);
                    Log("已自动移除损坏/不完整的 .venv，重试时将重新创建");
                    break;
                case "deps":
                    try
                    {
                        string tmp = Path.Combine(_targetDir, @"data\.tmp");
                        if (Directory.Exists(tmp))
                        {
                            foreach (string f in Directory.GetFiles(tmp)) TryDeleteFile(f);
                        }
                    }
                    catch { }
                    string vcMissing;
                    if (!EnvironmentDoctor.GetVcRuntimeFilesOk(out vcMissing))
                    {
                        Log("依赖恢复：检测到 VC++ 运行库仍缺少 " + vcMissing + "，正在再次尝试自动补齐…");
                        string vcDetail;
                        EnvironmentDoctor.EnsureVcRuntime(Log, delegate(string m) { UpdateStep(idx, m, -1); }, out vcDetail);
                    }
                    // 空间偏低时清理 uv/pip 缓存与临时文件，空间充足时保留缓存避免重下
                    try
                    {
                        long free = EnvironmentDoctor.GetFreeBytes(_targetDir);
                        if (free >= 0 && free < 2L * 1024 * 1024 * 1024)
                        {
                            Log("依赖恢复：磁盘可用空间偏低，自动清理 pip/uv 缓存与临时文件…");
                            EnvironmentDoctor.CleanupForDiskSpace(_targetDir, Log);
                        }
                    }
                    catch { }
                    break;
                case "ffmpeg":
                    TryDeleteFile(Path.Combine(_targetDir, @"tools\ffmpeg\bin\ffmpeg.exe"));
                    try
                    {
                        string tmp = Path.Combine(_targetDir, @"data\.tmp");
                        if (Directory.Exists(tmp))
                        {
                            foreach (string f in Directory.GetFiles(tmp, "voicetrace-ffmpeg*")) TryDeleteFile(f);
                            foreach (string d in Directory.GetDirectories(tmp, "voicetrace-ffmpeg*")) TryDeleteDirectory(d, Log);
                        }
                    }
                    catch { }
                    Log("FFmpeg 恢复：已移除可能损坏的 ffmpeg.exe，重试时自动重新准备");
                    break;
                case "models":
                    try
                    {
                        string modelsDir = Path.Combine(_targetDir, "models");
                        if (Directory.Exists(modelsDir))
                        {
                            foreach (string f in Directory.GetFiles(modelsDir, "*.tmp", SearchOption.AllDirectories)) TryDeleteFile(f);
                            foreach (string f in Directory.GetFiles(modelsDir, "*.assembling", SearchOption.AllDirectories)) TryDeleteFile(f);
                        }
                    }
                    catch { }
                    Log("模型下载恢复：保留已完成文件与分块（.vtdl）用于断点续传，清理临时文件后重试");
                    break;
                case "finish":
                    EnvironmentDoctor.StopTargetProcesses(_targetDir, Log);
                    break;
            }
        }

        private void SkipRemaining(int from, string detail)
        {
            lock (_sync)
            {
                for (int j = from; j < _steps.Count; j++)
                {
                    if (_steps[j].Status == StepStatus.Pending)
                    {
                        _steps[j].Status = StepStatus.Skipped;
                        _steps[j].Detail = detail;
                    }
                }
            }
        }

        private void ExecuteStep(int idx, InstallStep st)
        {
            switch (st.Id)
            {
                case "preflight": DoPreflight(idx); break;
                case "download": DoDownload(idx); break;
                case "extract": DoExtract(idx); break;
                case "copy": DoCopyClient(idx); break;
                case "python":
                    RunPhase(idx, "python", null);
                    {
                        string pyExe = EnvironmentDoctor.FindPython312Exe();
                        if (pyExe.Length == 0) throw new Exception("Python 3.12 安装后校验失败：未找到可用的 Python 3.12 解释器");
                        SetDetail(idx, "Python 3.12 环境已就绪（" + pyExe + "）");
                    }
                    break;
                case "venv":
                    RunPhase(idx, "venv", null);
                    {
                        string vd;
                        if (!EnvironmentDoctor.VerifyVenvPython(Path.Combine(_targetDir, @".venv\Scripts\python.exe"), out vd))
                            throw new Exception("虚拟环境校验失败：" + vd);
                        SetDetail(idx, "独立虚拟环境 .venv 已就绪（Python 3.12）");
                    }
                    break;
                case "deps": DoDeps(idx); break;
                case "ffmpeg":
                    RunPhase(idx, "ffmpeg", null);
                    {
                        string fd;
                        if (!EnvironmentDoctor.VerifyFfmpeg(Path.Combine(_targetDir, @"tools\ffmpeg\bin\ffmpeg.exe"), out fd))
                            throw new Exception("FFmpeg 校验失败：" + fd);
                        SetDetail(idx, "FFmpeg 已就绪并通过运行校验");
                    }
                    break;
                case "models":
                    RunModelsParallel(idx);
                    break;
                case "finish": DoFinish(idx); break;
                case "launch": DoLaunch(idx); break;
                default: throw new Exception("未知安装步骤：" + st.Id);
            }
        }

        // ---------------- 环境体检与自动补齐 ----------------

        private void DoPreflight(int idx)
        {
            Action<string> progress = delegate(string msg) { SetDetail(idx, msg); };
            Log("========== 运行环境体检与自动补齐 ==========");
            EnvironmentReport rep = EnvironmentDoctor.Preflight(_targetDir, Log, progress);
            _envReport = rep;
            if (rep.Fatal)
            {
                throw new Exception(rep.FatalMessage);
            }
            bool existing = (File.Exists(Path.Combine(_targetDir, "app.py")) && File.Exists(Path.Combine(_targetDir, "VERSION")))
                || File.Exists(Path.Combine(_targetDir, @".venv\Scripts\python.exe"));
            double needGb = existing ? 3.0 : (_profile == "full" ? 22.0 : (_profile == "lite" ? 8.0 : 18.0));
            EnvironmentDoctor.EnsureDiskSpace(_targetDir, needGb, existing ? "安装/修复前检查" : "安装前检查", Log, progress);
            SetDetail(idx, rep.Summary);
            Log("========== 环境体检完成 ==========");
        }

        private void DoDeps(int idx)
        {
            RunPhase(idx, "deps", null);
            string venvPy = Path.Combine(_targetDir, @".venv\Scripts\python.exe");
            string detail;
            bool cuda;
            string gpuNote;
            bool ok = EnvironmentDoctor.VerifyVenvImports(venvPy, _targetDir, _profile, out detail, out cuda, out gpuNote);
            if (!ok)
            {
                Log("依赖导入自检未通过：" + detail);
                string vcMissing;
                if (!EnvironmentDoctor.GetVcRuntimeFilesOk(out vcMissing))
                {
                    Log("检测到 VC++ 运行库仍缺少 " + vcMissing + "，自动补齐后再重试依赖安装…");
                    string vcDetail;
                    EnvironmentDoctor.EnsureVcRuntime(Log, delegate(string m) { UpdateStep(idx, m, -1); }, out vcDetail);
                }
                // 抛出给安装引擎的自动恢复循环：清理缓存后重跑 deps 阶段
                throw new Exception("Python 依赖自检失败：" + detail);
            }
            Log("依赖导入自检通过：" + detail);
            if (_profile == "lite")
            {
                Log("极速轻量版依赖说明：" + gpuNote);
                SetDetail(idx, "Python 轻量依赖已安装并通过自检（CPU 版 PyTorch，实时码表毫秒级）");
            }
            else if (cuda)
            {
                Log("GPU 运行环境：PyTorch CUDA 可用");
                SetDetail(idx, "Python 依赖已安装并通过自检（PyTorch CUDA 可用）");
            }
            else
            {
                Log("警告：" + gpuNote);
                SetDetail(idx, "Python 依赖已安装并通过自检（CUDA 不可用，将使用 CPU 模式）");
            }
            if (_profile != "lite")
            {
                string mpDir = Path.Combine(_targetDir, @"tools\mp_libs");
                if (!Directory.Exists(mpDir)) Log("提示：未发现 tools\\mp_libs 目录（MediaPipe 声画模块可能受限），稍后模型校验阶段会继续检查。");
            }
        }

        private void RunModelsParallel(int idx)
        {
            List<string> groups = new List<string>();
            if (_profile == "lite")
            {
                // 极速轻量版：双旗舰（约 3.4 GB）+ 按需歌曲复核（SOFIA、AST-AudioSet、Demucs 约 0.5 GB）；其余模型一律跳过
                groups.Add("core"); groups.Add("lite_review"); groups.Add("sofia"); groups.Add("demucs");
            }
            else
            {
                groups.Add("core"); groups.Add("extra"); groups.Add("music");
                if (_profile == "full") groups.Add("vision");
                groups.Add("sofia"); groups.Add("mediapipe");
            }
            lock (_sync) { _modelsHasAggregate = false; _modelsProgressFraction = 0; }
            RunPhase(idx, "models", String.Join(",", groups.ToArray()));
            VerifyModels(idx, groups.ToArray(), _profile == "lite" ? "双旗舰与歌曲复核模型" : "全部检测模型");
            SetDetail(idx, _profile == "lite" ? "双旗舰与歌曲复核模型已并行下载并通过校验（AASIST4 + Spectra + SOFIA + AST-AudioSet + Demucs，共约 3.8 GB）" : "全部检测模型已并行下载并通过校验");
        }

        private void VerifyModels(int idx, string[] groups, string label)
        {
            string venvPy = Path.Combine(_targetDir, @".venv\Scripts\python.exe");
            if (!File.Exists(venvPy)) throw new Exception("缺少 .venv，无法校验模型文件");
            string script = Path.Combine(_targetDir, @"scripts\setup_models.py");
            if (!File.Exists(script)) throw new Exception("缺少模型校验脚本 scripts\\setup_models.py");
            string groupArgs = String.Join(" ", groups);
            string args = "-u scripts\\setup_models.py " + groupArgs + " --check";
            UpdateStep(idx, "校验" + label + "文件完整性…", -1);
            Log("---- 模型完整性校验：" + groupArgs + " ----");
            string outp = RunChildProcess(idx, venvPy, args, "模型校验（" + groupArgs + "）", 180000, false, delegate(string line)
            {
                if (line == null) return;
                if (line.IndexOf("缺失", StringComparison.Ordinal) >= 0 || line.IndexOf("失败", StringComparison.Ordinal) >= 0 ||
                    line.IndexOf("MISSING", StringComparison.OrdinalIgnoreCase) >= 0 || line.IndexOf("全部模型文件就绪", StringComparison.Ordinal) >= 0)
                {
                    Log(line);
                    if (line.Length < 100) SetDetail(idx, "模型校验：" + line.Trim());
                }
            });
            if (outp.IndexOf("全部模型文件就绪", StringComparison.Ordinal) < 0 && outp.IndexOf("全部", StringComparison.Ordinal) < 0)
            {
                // setup_models.py --check 在成功时返回 0 且最后输出“全部模型文件就绪”；以防日志格式变化，仅退出码非 0 才失败
            }
            Log("模型校验通过：" + groupArgs);
        }

        private string RunChildProcess(int idx, string exe, string args, string label, int timeoutMs, bool logLines, Action<string> onLine)
        {
            ProcessStartInfo psi = new ProcessStartInfo(exe, args);
            psi.WorkingDirectory = _targetDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = new UTF8Encoding(false);
            psi.StandardErrorEncoding = new UTF8Encoding(false);
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            StringBuilder sb = new StringBuilder();
            object sbLock = new object();
            Process p = new Process();
            p.StartInfo = psi;
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data == null) return;
                lock (sbLock) { sb.AppendLine(e.Data); }
                if (logLines) Log(e.Data);
                try { if (onLine != null) onLine(e.Data); } catch { }
            };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data == null) return;
                lock (sbLock) { sb.AppendLine(e.Data); }
                if (logLines) Log("[stderr] " + e.Data);
                try { if (onLine != null) onLine(e.Data); } catch { }
            };
            try
            {
                if (!p.Start()) throw new Exception("无法启动校验进程：" + label);
                lock (_procLock) { _activeProcess = p; }
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                DateTime start = DateTime.Now;
                while (!p.WaitForExit(200))
                {
                    if (_cancelRequested)
                    {
                        KillActiveProcess();
                        throw new OperationCanceledException();
                    }
                    if ((DateTime.Now - start).TotalMilliseconds > timeoutMs)
                    {
                        KillActiveProcess();
                        throw new Exception(label + " 超时（" + (timeoutMs / 1000) + " 秒）");
                    }
                }
                p.WaitForExit();
                if (_cancelRequested) throw new OperationCanceledException();
                int code = p.ExitCode;
                string outp;
                lock (sbLock) { outp = sb.ToString(); }
                if (code != 0)
                {
                    string tail = Shorten(outp.Replace("\r", " ").Replace("\n", " "), 500);
                    throw new Exception(label + " 未通过（退出码 " + code + "）：" + tail);
                }
                return outp;
            }
            finally
            {
                lock (_procLock) { if (_activeProcess == p) _activeProcess = null; }
                try { p.Dispose(); } catch { }
            }
        }

        // ---------------- 下载与解压 ----------------

        private void DoDownload(int idx)
        {
            string src = _opt.Source ?? "";
            if (src.Length > 0 && File.Exists(src))
            {
                _zipPath = Path.GetFullPath(src);
                VerifyLocalShaIfPresent(_zipPath);
                ValidatePackageZip(_zipPath);
                SetDetail(idx, "使用本地安装包：" + Path.GetFileName(_zipPath));
                Log("使用本地安装包：" + _zipPath);
                return;
            }
            if (src.Length > 0 && IsHttpUrl(src))
            {
                DownloadFromUrls(idx, new string[] { src });
                return;
            }
            string adjacent = Path.Combine(_installerDir, "VoiceTrace-OneClick-Setup.zip");
            if (File.Exists(adjacent))
            {
                try
                {
                    VerifyLocalShaIfPresent(adjacent);
                    ValidatePackageZip(adjacent);
                    _zipPath = adjacent;
                    SetDetail(idx, "使用同目录安装包：" + Path.GetFileName(adjacent));
                    Log("发现同目录安装包，直接使用：" + adjacent);
                    return;
                }
                catch (Exception ex)
                {
                    // v1.38：同目录压缩包损坏时不再直接失败，自动忽略并继续使用缓存/网络下载
                    Log("同目录安装包无效（" + ex.Message + "），已自动跳过并尝试其它来源");
                }
            }

            string cacheDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoiceTraceSetup", "cache");
            string cache = Path.Combine(cacheDir, "VoiceTrace-OneClick-Setup-v" + Program.AppVersion + ".zip");
            if (File.Exists(cache))
            {
                try
                {
                    ValidatePackageZip(cache);
                    _zipPath = cache;
                    SetDetail(idx, "使用已缓存安装包（校验通过）");
                    Log("使用已缓存安装包：" + cache);
                    return;
                }
                catch (Exception ex)
                {
                    Log("缓存安装包无效，重新下载：" + ex.Message);
                    try { File.Delete(cache); } catch { }
                }
            }
            string ver = Program.AppVersion;
            List<string> urls = new List<string>();
            urls.Add("https://gitee.com/span98/voice-trace/releases/download/v" + ver + "/VoiceTrace-OneClick-Setup.zip");
            urls.Add("https://github.com/span1120/voice-trace/releases/download/v" + ver + "/VoiceTrace-OneClick-Setup.zip");
            urls.Add("https://gitee.com/span98/voice-trace/releases/latest/download/VoiceTrace-OneClick-Setup.zip");
            urls.Add("https://github.com/span1120/voice-trace/releases/latest/download/VoiceTrace-OneClick-Setup.zip");
            DownloadFromUrls(idx, urls.ToArray());
        }

        private sealed class DownloadProbe
        {
            public string Url = "";
            public bool Ok;
            public bool RangeOk;
            public long TotalSize;
            public double LatencyMs;
            public string Error = "";
        }

        private sealed class RangeNotSupportedException : Exception
        {
            public RangeNotSupportedException(string message) : base(message) { }
        }

        private sealed class ChunkRequestContext
        {
            public volatile HttpWebRequest Request;
            public volatile bool Aborted;
            public void Abort()
            {
                Aborted = true;
                try
                {
                    HttpWebRequest r = Request;
                    if (r != null) r.Abort();
                }
                catch { }
            }
        }

        // v1.37：并发探测所有候选镜像，优先选延迟最低的源；失败源仍排在后面兜底
        private List<DownloadProbe> ProbeUrls(string[] urls)
        {
            int n = urls == null ? 0 : urls.Length;
            DownloadProbe[] results = new DownloadProbe[n];
            Thread[] threads = new Thread[n];
            for (int i = 0; i < n; i++)
            {
                int slot = i;
                threads[i] = new Thread(delegate()
                {
                    try { results[slot] = ProbeOne(urls[slot]); }
                    catch (Exception ex)
                    {
                        DownloadProbe p = new DownloadProbe();
                        p.Url = urls[slot]; p.Error = ex.Message;
                        results[slot] = p;
                    }
                });
                threads[i].IsBackground = true;
                threads[i].Start();
            }
            DateTime deadline = DateTime.UtcNow.AddMilliseconds(4500);
            for (int i = 0; i < n; i++)
            {
                int remain = (int)(deadline - DateTime.UtcNow).TotalMilliseconds;
                if (remain > 0) threads[i].Join(remain);
            }
            List<DownloadProbe> good = new List<DownloadProbe>();
            List<DownloadProbe> bad = new List<DownloadProbe>();
            for (int i = 0; i < n; i++)
            {
                DownloadProbe p = results[i];
                if (p == null)
                {
                    p = new DownloadProbe();
                    p.Url = urls[i]; p.Error = "探测超时";
                }
                if (p.Ok) good.Add(p); else bad.Add(p);
                if (p.Ok)
                    Log("下载源探测：" + HostOf(p.Url) + " 可用（" + p.LatencyMs.ToString("0", CultureInfo.InvariantCulture) + " ms"
                        + (p.RangeOk ? "，支持分段并发" : "，不支持分段并发") + "）");
                else
                    Log("下载源探测：" + HostOf(p.Url) + " 不可用（" + Shorten(p.Error, 80) + "）");
            }
            // 保持原有下载源优先级（Gitee 优先），只把探测失败的源排到后面跳过/兜底
            good.AddRange(bad);
            return good;
        }

        private HttpWebResponse OpenRangeResponse(string url, long start, long end, int timeoutMs, int readWriteTimeoutMs, ChunkRequestContext ctx)
        {
            string cur = url;
            for (int hop = 0; hop < 6; hop++)
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(cur);
                req.UserAgent = "VoiceTrace-Setup/" + Program.AppVersion + " (Windows NT 10.0; Win64; x64)";
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = readWriteTimeoutMs;
                req.AllowAutoRedirect = false;
                req.Method = "GET";
                if (start >= 0)
                {
                    if (end >= start) req.AddRange(start, end);
                    else req.AddRange(start);
                }
                if (ctx != null) ctx.Request = req;
                HttpWebResponse resp = null;
                try
                {
                    resp = (HttpWebResponse)req.GetResponse();
                }
                catch (WebException we)
                {
                    HttpWebResponse err = we.Response as HttpWebResponse;
                    if (err != null)
                    {
                        int est = (int)err.StatusCode;
                        string eloc = err.Headers["Location"];
                        if ((est == 301 || est == 302 || est == 303 || est == 307 || est == 308) && !String.IsNullOrEmpty(eloc))
                        {
                            try { err.Close(); } catch { }
                            if (ctx != null) ctx.Request = null;
                            cur = new Uri(new Uri(cur), eloc).AbsoluteUri;
                            continue;
                        }
                    }
                    throw;
                }
                int code = (int)resp.StatusCode;
                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308)
                {
                    string loc = resp.Headers["Location"];
                    resp.Close();
                    if (ctx != null) ctx.Request = null;
                    if (String.IsNullOrEmpty(loc)) throw new Exception("下载源重定向缺少 Location");
                    cur = new Uri(new Uri(cur), loc).AbsoluteUri;
                    continue;
                }
                return resp;
            }
            throw new Exception("下载源重定向次数过多");
        }

        private DownloadProbe ProbeOne(string url)
        {
            DownloadProbe p = new DownloadProbe();
            p.Url = url;
            Stopwatch sw = Stopwatch.StartNew();
            try
            {
                using (HttpWebResponse resp = OpenRangeResponse(url, 0, 0, 3500, 3500, null))
                {
                    p.LatencyMs = sw.Elapsed.TotalMilliseconds;
                    int code = (int)resp.StatusCode;
                    string ct = resp.ContentType ?? "";
                    if (ct.IndexOf("text/html", StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        p.Error = "返回网页而非安装包";
                        return p;
                    }
                    if (code == 206)
                    {
                        string cr = resp.Headers["Content-Range"] ?? "";
                        Match m = Regex.Match(cr, @"bytes\s+(\d+)-(\d+)/(\d+|\*)");
                        if (!m.Success || m.Groups[1].Value != "0")
                        {
                            p.Error = "Content-Range 异常：" + cr;
                            return p;
                        }
                        p.RangeOk = true;
                        long total;
                        if (m.Groups[3].Value != "*" && long.TryParse(m.Groups[3].Value, out total)) p.TotalSize = total;
                        p.Ok = true;
                        return p;
                    }
                    if (code == 200)
                    {
                        p.RangeOk = false;
                        p.TotalSize = resp.ContentLength > 0 ? resp.ContentLength : 0;
                        p.Ok = true;
                        return p;
                    }
                    p.Error = "HTTP " + code;
                    return p;
                }
            }
            catch (Exception ex)
            {
                p.LatencyMs = sw.Elapsed.TotalMilliseconds;
                p.Error = ex.Message;
                return p;
            }
        }

        private void DownloadFromUrls(int idx, string[] urls)
        {
            string cacheDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoiceTraceSetup", "cache");
            string cache = Path.Combine(cacheDir, "VoiceTrace-OneClick-Setup-v" + Program.AppVersion + ".zip");
            string part = cache + ".part";
            string lastErr = "没有可用下载源";
            try { Directory.CreateDirectory(cacheDir); } catch { }
            List<DownloadProbe> probes = ProbeUrls(urls);

            // v1.38：上次已经下满整个文件但未来得及移入缓存时，先校验直接复用，避免残缺状态卡住
            try
            {
                long expected = -1;
                foreach (DownloadProbe p0 in probes)
                {
                    if (p0 != null && p0.Ok && p0.TotalSize > 0 && expected < 0) expected = p0.TotalSize;
                }
                if (File.Exists(part))
                {
                    long plen = new FileInfo(part).Length;
                    if (expected > 0 && plen > expected)
                    {
                        Log("缓存安装包大小异常（" + plen + " > " + expected + "），清理后重新下载");
                        TryDeleteFile(part);
                        TryDeleteDirectory(part + ".vtdl", Log);
                    }
                    else if (expected > 0 && plen == expected)
                    {
                        try
                        {
                            string firstUrl = probes.Count > 0 ? probes[0].Url : urls[0];
                            TryVerifyRemoteSha(firstUrl, part);
                            ValidatePackageZip(part);
                            if (File.Exists(cache)) File.Delete(cache);
                            File.Move(part, cache);
                            _zipPath = cache;
                            SetDetail(idx, "复用已完整下载的安装包缓存（校验通过）");
                            Log("安装包缓存完整且校验通过，直接复用：" + cache);
                            return;
                        }
                        catch (Exception ex)
                        {
                            Log("完整大小的安装包缓存校验未通过，自动清理后重新下载：" + ex.Message);
                            TryDeleteFile(part);
                            TryDeleteDirectory(part + ".vtdl", Log);
                        }
                    }
                }
            }
            catch { }

            // v1.38：每个源最多跑两轮（第二轮重新探测），网络短暂抖动时自动恢复
            for (int round = 0; round < 2; round++)
            {
                if (round > 0)
                {
                    Log("第一轮下载源均未成功，2 秒后自动重新探测并重试…");
                    UpdateStep(idx, "下载源暂时不可用，正在自动重新探测并重试…", -1);
                    Thread.Sleep(2000);
                    probes = ProbeUrls(urls);
                }
                foreach (DownloadProbe probe in probes)
                {
                    string url = probe.Url;
                    if (_cancelRequested) throw new OperationCanceledException();
                    try
                    {
                        Log("尝试下载源" + (round > 0 ? "（第 2 轮）" : "") + "：" + url);
                        UpdateStep(idx, "连接下载源：" + HostOf(url), -1);
                        DownloadOnceFast(idx, url, part, probe);
                        TryVerifyRemoteSha(url, part);
                        ValidatePackageZip(part);
                        if (File.Exists(cache)) File.Delete(cache);
                        File.Move(part, cache);
                        _zipPath = cache;
                        long len = new FileInfo(cache).Length;
                        SetDetail(idx, "下载完成并校验通过（" + (len / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB）");
                        Log("安装包下载完成：" + cache + "（" + len + " 字节）");
                        return;
                    }
                    catch (OperationCanceledException) { throw; }
                    catch (Exception ex)
                    {
                        lastErr = ex.Message;
                        Log("下载源失败：" + HostOf(url) + " — " + ex.Message);
                        if (IsPackageCorruption(ex))
                        {
                            TryDeleteFile(part);
                            TryDeleteDirectory(part + ".vtdl", Log);
                        }
                    }
                }
            }

            // v1.38 兜底：.NET 下载全部失败时，尝试 Windows 10/11 自带的 curl.exe（可绕开 .NET 代理/TLS 兼容问题）
            string curlExe = FindCurlExe();
            if (curlExe.Length > 0)
            {
                Log("常规下载方式均失败，启用系统 curl 兜底重试…");
                foreach (string url in urls)
                {
                    if (_cancelRequested) throw new OperationCanceledException();
                    try
                    {
                        DownloadWithCurl(idx, curlExe, url, part);
                        TryVerifyRemoteSha(url, part);
                        ValidatePackageZip(part);
                        if (File.Exists(cache)) File.Delete(cache);
                        File.Move(part, cache);
                        _zipPath = cache;
                        long len = new FileInfo(cache).Length;
                        SetDetail(idx, "curl 兜底下载完成并校验通过（" + (len / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB）");
                        Log("安装包下载完成（curl 兜底）：" + cache + "（" + len + " 字节）");
                        return;
                    }
                    catch (OperationCanceledException) { throw; }
                    catch (Exception ex)
                    {
                        lastErr = ex.Message;
                        Log("curl 兜底源失败：" + HostOf(url) + " — " + ex.Message);
                        if (IsPackageCorruption(ex))
                        {
                            TryDeleteFile(part);
                            TryDeleteDirectory(part + ".vtdl", Log);
                        }
                    }
                }
            }
            throw new Exception("下载失败（已自动尝试所有镜像、多轮重试与 curl 兜底）：" + lastErr);
        }

        private static string FindCurlExe()
        {
            try
            {
                string p = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "curl.exe");
                if (File.Exists(p)) return p;
                p = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), @"System32\curl.exe");
                if (File.Exists(p)) return p;
            }
            catch { }
            return "";
        }

        private void DownloadWithCurl(int idx, string curlExe, string url, string dest)
        {
            TryDeleteFile(dest);
            UpdateStep(idx, "改用系统 curl 重新下载：" + HostOf(url), -1);
            Log("使用系统 curl 兜底下载：" + url);
            string args = "-L --fail --silent --show-error --connect-timeout 20 --retry 3 --retry-delay 2 --max-time 1800 -o \"" + dest + "\" \"" + url + "\"";
            ProcessStartInfo psi = new ProcessStartInfo(curlExe, args);
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            StringBuilder err = new StringBuilder();
            using (Process p = new Process())
            {
                p.StartInfo = psi;
                p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
                {
                    if (e.Data != null && err.Length < 1200) { try { err.AppendLine(e.Data); } catch { } }
                };
                if (!p.Start()) throw new Exception("无法启动 curl.exe");
                p.BeginErrorReadLine();
                p.BeginOutputReadLine();
                DateTime start = DateTime.Now;
                while (!p.WaitForExit(200))
                {
                    if (_cancelRequested)
                    {
                        try { if (!p.HasExited) p.Kill(); } catch { }
                        throw new OperationCanceledException();
                    }
                    if ((DateTime.Now - start).TotalMilliseconds > 1800000)
                    {
                        try { if (!p.HasExited) p.Kill(); } catch { }
                        throw new Exception("curl 下载超时");
                    }
                }
                p.WaitForExit();
                if (p.ExitCode != 0)
                    throw new Exception("curl 下载失败（退出码 " + p.ExitCode + "）：" + Shorten(err.ToString(), 160));
            }
            if (!File.Exists(dest)) throw new Exception("curl 未生成下载文件");
        }

        private void DownloadOnceFast(int idx, string url, string dest, DownloadProbe probe)
        {
            DownloadProbe p = probe != null ? probe : ProbeOne(url);
            long total = p != null && p.Ok ? p.TotalSize : 0;
            bool canParallel = p != null && p.Ok && p.RangeOk && total >= 4L * 1024 * 1024;
            if (!canParallel)
            {
                if (p != null && p.Ok && !p.RangeOk) Log("当前下载源不支持多线程分段，回退单连接下载");
                else if (p != null && !p.Ok) Log("下载源探测失败（" + Shorten(p.Error, 60) + "），尝试单连接下载");
                DownloadSingle(idx, url, dest);
                return;
            }
            try
            {
                DownloadSegmented(idx, url, dest, total);
                return;
            }
            catch (OperationCanceledException) { throw; }
            catch (RangeNotSupportedException ex)
            {
                Log("当前下载源不支持多线程分段（" + ex.Message + "），自动回退单连接下载");
                try { string cd = dest + ".vtdl"; if (Directory.Exists(cd)) Directory.Delete(cd, true); } catch { }
                DownloadSingle(idx, url, dest);
                return;
            }
            catch (Exception ex)
            {
                Log("多线程分段下载失败（" + ex.Message + "），保留已完成分块，回退单连接续传…");
                try
                {
                    DownloadSingle(idx, url, dest);
                    try { string cd = dest + ".vtdl"; if (Directory.Exists(cd)) Directory.Delete(cd, true); } catch { }
                }
                catch (OperationCanceledException) { throw; }
                catch (Exception ex2)
                {
                    throw new Exception(ex.Message + "；单连接回退失败：" + ex2.Message);
                }
            }
        }

        private static string ChunkFilePath(string chunkDir, int idx)
        {
            return Path.Combine(chunkDir, idx.ToString("00000", CultureInfo.InvariantCulture) + ".part");
        }

        private void ReportSegmentedProgress(int idx, long done, long total, int workers, bool force, DateTime[] lastUi, object uiLock)
        {
            bool emit = false;
            lock (uiLock)
            {
                DateTime now = DateTime.UtcNow;
                if (force || (now - lastUi[0]).TotalMilliseconds >= 180)
                {
                    lastUi[0] = now;
                    emit = true;
                }
            }
            if (!emit) return;
            double frac = total > 0 ? Math.Min(0.99, (double)done / total) : -1;
            string detail;
            if (total > 0)
            {
                int pct = (int)(frac * 100);
                detail = "多线程下载中 " + (done / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " / "
                    + (total / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB（" + pct + "%）· " + workers + " 线程";
            }
            else detail = "多线程下载中 " + (done / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB · " + workers + " 线程";
            UpdateStep(idx, detail, frac);
        }

        private void DownloadSegmented(int idx, string url, string dest, long total)
        {
            const long chunkSize = 8L * 1024 * 1024;
            int maxWorkers = 6;
            string envWorkers = Environment.GetEnvironmentVariable("VOICETRACE_DL_WORKERS");
            int parsedWorkers;
            if (!String.IsNullOrEmpty(envWorkers) && int.TryParse(envWorkers, out parsedWorkers) && parsedWorkers >= 1 && parsedWorkers <= 16)
                maxWorkers = parsedWorkers;
            string chunkDir = dest + ".vtdl";
            string metaFile = Path.Combine(chunkDir, "meta.txt");
            string meta = url + "\n" + total.ToString(CultureInfo.InvariantCulture) + "\n" + chunkSize.ToString(CultureInfo.InvariantCulture);
            bool reusable = false;
            try
            {
                if (Directory.Exists(chunkDir) && File.Exists(metaFile) &&
                    String.Equals(File.ReadAllText(metaFile, Encoding.UTF8), meta, StringComparison.Ordinal))
                    reusable = true;
            }
            catch { }
            if (!reusable)
            {
                try { if (Directory.Exists(chunkDir)) Directory.Delete(chunkDir, true); } catch { }
                Directory.CreateDirectory(chunkDir);
                File.WriteAllText(metaFile, meta, new UTF8Encoding(false));
            }
            else Log("发现未完成的分段下载缓存，继续断点续传：" + chunkDir);
            try
            {
                foreach (string tmp in Directory.GetFiles(chunkDir, "*.tmp")) TryDeleteFile(tmp);
            }
            catch { }

            int chunkCount = (int)((total + chunkSize - 1) / chunkSize);
            long doneBytes = 0;
            for (int i = 0; i < chunkCount; i++)
            {
                long start = (long)i * chunkSize;
                long end = Math.Min(total - 1, start + chunkSize - 1);
                long want = end - start + 1;
                string cp = ChunkFilePath(chunkDir, i);
                try { if (File.Exists(cp) && new FileInfo(cp).Length == want) doneBytes += want; } catch { }
            }
            int workers = Math.Min(maxWorkers, Math.Max(1, chunkCount));
            Log("开始多线程分段下载：" + (total / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB / "
                + chunkCount + " 块 / " + workers + " 线程"
                + (doneBytes > 0 ? "，已续传 " + (doneBytes / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB" : ""));

            object stateLock = new object();
            object uiLock = new object();
            DateTime[] lastUi = new DateTime[] { DateTime.MinValue };
            int nextIndex = 0;
            bool stop = false;
            Exception fatal = null;
            long progressDone = doneBytes;
            ReportSegmentedProgress(idx, progressDone, total, workers, true, lastUi, uiLock);

            Thread[] threads = new Thread[workers];
            for (int w = 0; w < workers; w++)
            {
                threads[w] = new Thread(delegate()
                {
                    while (true)
                    {
                        int chunkIdx;
                        lock (stateLock)
                        {
                            if (stop) return;
                            chunkIdx = nextIndex;
                            nextIndex++;
                        }
                        if (chunkIdx >= chunkCount) return;
                        long start = (long)chunkIdx * chunkSize;
                        long end = Math.Min(total - 1, start + chunkSize - 1);
                        long want = end - start + 1;
                        string cp = ChunkFilePath(chunkDir, chunkIdx);
                        try
                        {
                            bool already = false;
                            try { already = File.Exists(cp) && new FileInfo(cp).Length == want; } catch { }
                            if (already) continue;
                            FetchRangeChunk(url, cp, start, end, want);
                            long snapshot;
                            lock (stateLock) { progressDone += want; snapshot = progressDone; }
                            ReportSegmentedProgress(idx, snapshot, total, workers, false, lastUi, uiLock);
                        }
                        catch (OperationCanceledException)
                        {
                            lock (stateLock) { stop = true; if (fatal == null) fatal = new OperationCanceledException(); }
                            return;
                        }
                        catch (Exception ex)
                        {
                            lock (stateLock) { stop = true; if (fatal == null) fatal = ex; }
                            return;
                        }
                    }
                });
                threads[w].IsBackground = true;
                threads[w].Start();
            }
            for (int w = 0; w < workers; w++)
            {
                while (threads[w].IsAlive)
                {
                    if (_cancelRequested)
                    {
                        lock (stateLock) { stop = true; if (fatal == null) fatal = new OperationCanceledException(); }
                    }
                    threads[w].Join(200);
                }
            }
            if (_cancelRequested) throw new OperationCanceledException();
            lock (stateLock)
            {
                if (fatal != null)
                {
                    if (fatal is OperationCanceledException) throw new OperationCanceledException();
                    throw fatal;
                }
            }

            for (int i = 0; i < chunkCount; i++)
            {
                long start = (long)i * chunkSize;
                long end = Math.Min(total - 1, start + chunkSize - 1);
                long want = end - start + 1;
                string cp = ChunkFilePath(chunkDir, i);
                if (!File.Exists(cp) || new FileInfo(cp).Length != want)
                    throw new Exception("分块 " + (i + 1) + "/" + chunkCount + " 缺失或不完整");
            }
            string assembling = dest + ".assembling";
            try
            {
                using (FileStream outFs = new FileStream(assembling, FileMode.Create, FileAccess.Write, FileShare.None))
                {
                    byte[] buf = new byte[1024 * 1024];
                    for (int i = 0; i < chunkCount; i++)
                    {
                        if (_cancelRequested) throw new OperationCanceledException();
                        using (FileStream inFs = new FileStream(ChunkFilePath(chunkDir, i), FileMode.Open, FileAccess.Read, FileShare.Read))
                        {
                            int n;
                            while ((n = inFs.Read(buf, 0, buf.Length)) > 0) outFs.Write(buf, 0, n);
                        }
                    }
                }
                long asmLen = new FileInfo(assembling).Length;
                if (asmLen != total) throw new Exception("分块拼合后大小不符（" + asmLen + " != " + total + "）");
                if (File.Exists(dest))
                {
                    try { File.SetAttributes(dest, FileAttributes.Normal); } catch { }
                    File.Delete(dest);
                }
                File.Move(assembling, dest);
            }
            finally
            {
                TryDeleteFile(assembling);
            }
            try { Directory.Delete(chunkDir, true); } catch { }
            ReportSegmentedProgress(idx, total, total, workers, true, lastUi, uiLock);
            Log("多线程下载完成：" + (total / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB（" + workers + " 线程分段）");
        }

        private void FetchRangeChunk(string url, string chunkPath, long start, long end, long want)
        {
            Exception last = null;
            string tmp = chunkPath + "." + Thread.CurrentThread.ManagedThreadId + ".tmp";
            for (int attempt = 0; attempt < 3; attempt++)
            {
                if (_cancelRequested) throw new OperationCanceledException();
                ChunkRequestContext ctx = new ChunkRequestContext();
                System.Threading.Timer watchdog = null;
                try
                {
                    // 单个分块最长 25 秒；遇到 CDN 并发限速或半开连接立即中断并换新连接重试
                    watchdog = new System.Threading.Timer(delegate(object st) { ctx.Abort(); }, null, 25000, Timeout.Infinite);
                    using (HttpWebResponse resp = OpenRangeResponse(url, start, end, 12000, 12000, ctx))
                    {
                        int code = (int)resp.StatusCode;
                        string ct = resp.ContentType ?? "";
                        if (ct.IndexOf("text/html", StringComparison.OrdinalIgnoreCase) >= 0)
                            throw new Exception("下载源返回网页而非安装包");
                        if (code == 200) throw new RangeNotSupportedException("下载源忽略 Range 请求");
                        if (code != 206) throw new Exception("HTTP " + code);
                        string cr = resp.Headers["Content-Range"] ?? "";
                        Match m = Regex.Match(cr, @"bytes\s+(\d+)-(\d+)/(\d+|\*)");
                        if (!m.Success) throw new Exception("缺少 Content-Range：" + cr);
                        long rs = 0, re = 0;
                        long.TryParse(m.Groups[1].Value, out rs);
                        long.TryParse(m.Groups[2].Value, out re);
                        if (rs != start || re != end) throw new Exception("Content-Range 与请求分块不符：" + cr);
                        TryDeleteFile(tmp);
                        using (Stream rsStream = resp.GetResponseStream())
                        using (FileStream fs = new FileStream(tmp, FileMode.Create, FileAccess.Write, FileShare.None))
                        {
                            byte[] buf = new byte[65536];
                            long got = 0;
                            int n;
                            while ((n = rsStream.Read(buf, 0, buf.Length)) > 0)
                            {
                                if (_cancelRequested) throw new OperationCanceledException();
                                fs.Write(buf, 0, n);
                                got += n;
                                if (got > want) throw new Exception("分块响应超过请求大小");
                            }
                            if (got != want) throw new IOException("分块不完整：" + got + " / " + want + " 字节");
                        }
                    }
                    try
                    {
                        if (File.Exists(chunkPath))
                        {
                            try { File.SetAttributes(chunkPath, FileAttributes.Normal); } catch { }
                            File.Delete(chunkPath);
                        }
                    }
                    catch { }
                    File.Move(tmp, chunkPath);
                    return;
                }
                catch (OperationCanceledException) { TryDeleteFile(tmp); throw; }
                catch (RangeNotSupportedException) { TryDeleteFile(tmp); throw; }
                catch (Exception ex)
                {
                    TryDeleteFile(tmp);
                    last = ex;
                    if (ctx.Aborted) last = new Exception("分块请求超时");
                    WebException we = ex as WebException;
                    if (we != null)
                    {
                        HttpWebResponse wr = we.Response as HttpWebResponse;
                        int st = wr != null ? (int)wr.StatusCode : 0;
                        if (st == 404 || st == 403 || st == 410) throw new Exception("HTTP " + st);
                    }
                    if (attempt == 2) break;
                    Thread.Sleep(500 + attempt * 400);
                }
                finally
                {
                    try { if (watchdog != null) watchdog.Dispose(); } catch { }
                    ctx.Request = null;
                }
            }
            if (last != null) throw new Exception(last.Message, last);
            throw new Exception("分块下载失败");
        }

        private static void TryDeleteFile(string path)
        {
            try
            {
                if (File.Exists(path))
                {
                    try { File.SetAttributes(path, FileAttributes.Normal); } catch { }
                    File.Delete(path);
                }
            }
            catch { }
        }

        private void DownloadSingle(int idx, string url, string dest)
        {
            Exception last = null;
            for (int attempt = 0; attempt < 3; attempt++)
            {
                if (_cancelRequested) throw new OperationCanceledException();
                try
                {
                    long existing = File.Exists(dest) ? new FileInfo(dest).Length : 0;
                    HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
                    req.UserAgent = "VoiceTrace-Setup/" + Program.AppVersion + " (Windows NT 10.0; Win64; x64)";
                    req.Timeout = 30000;
                    req.ReadWriteTimeout = 60000;
                    req.AllowAutoRedirect = true;
                    req.Method = "GET";
                    if (existing > 0) req.AddRange(existing);
                    using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                    {
                        int code = (int)resp.StatusCode;
                        string ct = resp.ContentType ?? "";
                        if (ct.IndexOf("text/html", StringComparison.OrdinalIgnoreCase) >= 0)
                            throw new Exception("下载源返回网页而非安装包");
                        long total = resp.ContentLength;
                        bool append = existing > 0 && code == 206;
                        if (!append) existing = 0;
                        if (total > 0) total += existing;
                        using (Stream rs = resp.GetResponseStream())
                        using (FileStream fs = new FileStream(dest, append ? FileMode.Append : FileMode.Create, FileAccess.Write, FileShare.None))
                        {
                            byte[] buf = new byte[65536];
                            long got = existing;
                            DateTime lastReport = DateTime.MinValue;
                            int n;
                            while ((n = rs.Read(buf, 0, buf.Length)) > 0)
                            {
                                if (_cancelRequested) throw new OperationCanceledException();
                                fs.Write(buf, 0, n);
                                got += n;
                                if ((DateTime.UtcNow - lastReport).TotalMilliseconds >= 160)
                                {
                                    lastReport = DateTime.UtcNow;
                                    string detail;
                                    double frac = -1;
                                    if (total > 0)
                                    {
                                        frac = Math.Min(0.99, (double)got / total);
                                        detail = "下载中 " + (got / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " / " + (total / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB（" + (int)(frac * 100) + "%）";
                                    }
                                    else detail = "下载中 " + (got / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB";
                                    UpdateStep(idx, detail, frac);
                                }
                            }
                        }
                    }
                    return;
                }
                catch (OperationCanceledException) { throw; }
                catch (WebException we)
                {
                    last = we;
                    HttpWebResponse wr = we.Response as HttpWebResponse;
                    int status = wr != null ? (int)wr.StatusCode : 0;
                    if (status == 404 || status == 403 || status == 410) throw new Exception("HTTP " + status);
                    if (attempt == 2) throw new Exception(we.Status + "：" + we.Message);
                    Thread.Sleep(700);
                }
                catch (IOException ioe)
                {
                    last = ioe;
                    if (attempt == 2) throw;
                    Thread.Sleep(700);
                }
            }
            if (last != null) throw last;
        }

        private void VerifyLocalShaIfPresent(string path)
        {
            try
            {
                string side = path + ".sha256";
                if (!File.Exists(side)) return;
                string expected = ParseSha(File.ReadAllText(side, Encoding.UTF8));
                if (expected.Length != 64) return;
                string actual = ComputeSha256(path);
                if (!String.Equals(expected, actual, StringComparison.OrdinalIgnoreCase))
                    throw new Exception("本地安装包 SHA-256 校验失败，请重新下载安装包");
                Log("本地安装包 SHA-256 校验通过");
            }
            catch (Exception ex)
            {
                if (ex.Message.IndexOf("SHA-256", StringComparison.Ordinal) >= 0) throw;
                Log("本地 SHA-256 校验跳过：" + ex.Message);
            }
        }

        private void TryVerifyRemoteSha(string url, string path)
        {
            try
            {
                if (url.IndexOf("github.com", StringComparison.OrdinalIgnoreCase) < 0) return;
                string text = HttpGetText(url + ".sha256", 5000);
                string expected = ParseSha(text);
                if (expected.Length != 64)
                {
                    Log("未获取到远程 .sha256，跳过哈希校验（继续做压缩包结构与版本校验）");
                    return;
                }
                string actual = ComputeSha256(path);
                if (!String.Equals(expected, actual, StringComparison.OrdinalIgnoreCase))
                    throw new Exception("SHA-256 校验失败");
                Log("SHA-256 校验通过（GitHub .sha256）");
            }
            catch (Exception ex)
            {
                if (ex.Message.IndexOf("SHA-256", StringComparison.Ordinal) >= 0) throw;
                Log("远程 SHA-256 校验跳过：" + ex.Message);
            }
        }

        private void ValidatePackageZip(string path)
        {
            if (!File.Exists(path)) throw new Exception("安装包不存在：" + path);
            long len = new FileInfo(path).Length;
            if (len < 30L * 1024 * 1024) throw new Exception("安装包文件过小或不是有效 zip（" + len + " 字节）");
            try
            {
                using (ZipArchive za = ZipFile.OpenRead(path))
                {
                    bool hasApp = false, hasCore = false, hasStatic = false, hasVersion = false;
                    string ver = "";
                    int count = 0;
                    foreach (ZipArchiveEntry e in za.Entries)
                    {
                        count++;
                        string n = e.FullName.Replace('\\', '/');
                        if (n == "app.py") hasApp = true;
                        else if (n == "core/config.py") hasCore = true;
                        else if (n == "static/index.html") hasStatic = true;
                        else if (n == "VERSION")
                        {
                            hasVersion = true;
                            using (StreamReader sr = new StreamReader(e.Open(), Encoding.UTF8))
                                ver = sr.ReadToEnd().Trim();
                        }
                    }
                    if (!hasApp || !hasCore || !hasStatic || !hasVersion)
                        throw new Exception("安装包结构不完整（缺少 app.py / core / static / VERSION）");
                    if (count < 50) throw new Exception("安装包文件数异常（" + count + "）");
                    if (!String.Equals(ver, Program.AppVersion, StringComparison.OrdinalIgnoreCase))
                        throw new Exception("安装包版本 v" + ver + " 与客户端 v" + Program.AppVersion + " 不一致，请下载对应版本");
                }
            }
            catch (InvalidDataException) { throw new Exception("安装包不是有效的 ZIP 文件"); }
        }

        private void DoExtract(int idx)
        {
            if (String.IsNullOrEmpty(_zipPath) || !File.Exists(_zipPath)) throw new Exception("缺少安装包，无法解压");
            Directory.CreateDirectory(_targetDir);
            string rootFull = Path.GetFullPath(_targetDir);
            if (!rootFull.EndsWith(Path.DirectorySeparatorChar.ToString())) rootFull += Path.DirectorySeparatorChar;
            int total = 0, done = 0;
            using (ZipArchive za = ZipFile.OpenRead(_zipPath))
            {
                foreach (ZipArchiveEntry e in za.Entries)
                {
                    if (String.IsNullOrEmpty(e.Name) && e.FullName.EndsWith("/")) continue;
                    total++;
                }
                if (total == 0) throw new Exception("安装包为空");
                Log("开始解压到：" + _targetDir + "（共 " + total + " 个文件）");
                foreach (ZipArchiveEntry e in za.Entries)
                {
                    if (_cancelRequested) throw new OperationCanceledException();
                    string raw = e.FullName.Replace('\\', '/');
                    if (raw.StartsWith("__MACOSX/", StringComparison.Ordinal)) continue;
                    string rel = raw.Replace('/', Path.DirectorySeparatorChar);
                    string dest = Path.GetFullPath(Path.Combine(_targetDir, rel));
                    if (!dest.StartsWith(rootFull, StringComparison.OrdinalIgnoreCase)) continue;
                    if (String.IsNullOrEmpty(e.Name) && raw.EndsWith("/"))
                    {
                        Directory.CreateDirectory(dest);
                        continue;
                    }
                    string parent = Path.GetDirectoryName(dest);
                    if (!String.IsNullOrEmpty(parent)) Directory.CreateDirectory(parent);
                    if (File.Exists(dest))
                    {
                        try { File.SetAttributes(dest, FileAttributes.Normal); } catch { }
                    }
                    e.ExtractToFile(dest, true);
                    done++;
                    UpdateStep(idx, "解压 " + Shorten(Path.GetFileName(dest), 32) + "（" + done + "/" + total + "）", (double)done / total);
                    if (done % 15 == 0) Log("已解压 " + done + "/" + total + "：" + raw);
                }
            }
            _extractDetail = "已解压 " + done + " 个文件到安装目录";
            SetDetail(idx, _extractDetail);
            Log("解压完成：" + _extractDetail);
        }

        private void DoCopyClient(int idx)
        {
            string src = Application.ExecutablePath;
            string dest = Path.Combine(_targetDir, "声鉴VoiceTrace.exe");
            if (String.Equals(Path.GetFullPath(src), Path.GetFullPath(dest), StringComparison.OrdinalIgnoreCase))
            {
                SetDetail(idx, "客户端已在安装目录中");
                return;
            }
            string tmp = dest + ".new";
            Exception last = null;
            // v1.38：旧版启动器可能仍占用目标文件，自动停止旧进程并重试覆盖（最多 3 次）
            for (int attempt = 1; attempt <= 3; attempt++)
            {
                try
                {
                    if (File.Exists(tmp)) { try { File.SetAttributes(tmp, FileAttributes.Normal); } catch { } File.Delete(tmp); }
                    File.Copy(src, tmp, true);
                    if (File.Exists(dest))
                    {
                        try { File.SetAttributes(dest, FileAttributes.Normal); } catch { }
                        File.Delete(dest);
                    }
                    File.Move(tmp, dest);
                    Log("已写入客户端启动器：" + dest + (attempt > 1 ? "（第 " + attempt + " 次尝试成功）" : ""));
                    SetDetail(idx, "客户端已写入 声鉴VoiceTrace.exe");
                    return;
                }
                catch (Exception ex)
                {
                    last = ex;
                    Log("写入客户端启动器失败（第 " + attempt + "/3 次）：" + ex.Message);
                    try { if (File.Exists(tmp)) File.Delete(tmp); } catch { }
                    if (attempt < 3)
                    {
                        EnvironmentDoctor.StopTargetProcesses(_targetDir, Log);
                        UpdateStep(idx, "旧版启动器占用文件，正在自动关闭并重试…", -1);
                        Thread.Sleep(700 + attempt * 300);
                    }
                }
            }
            throw new Exception("无法写入 " + Path.GetFileName(dest) + "（已自动关闭旧进程并重试 3 次）：" + (last != null ? last.Message : "未知错误"));
        }

        // ---------------- PowerShell 分阶段安装 ----------------

        private void RunPhase(int idx, string phase, string modelGroup)
        {
            string script = Path.Combine(_targetDir, @"scripts\setup_windows.ps1");
            if (!File.Exists(script)) throw new Exception("缺少安装脚本：" + script);
            string args = "-NoProfile -ExecutionPolicy Bypass -File \"" + script + "\" -Phase " + phase + " -Profile " + _profile;
            if (!String.IsNullOrEmpty(modelGroup)) args += " -ModelGroups " + modelGroup;
            string label = phase == "models" ? "models/" + modelGroup : phase;
            Log("---- setup_windows.ps1 -Phase " + phase + " -Profile " + _profile + (modelGroup != null ? " -ModelGroups " + modelGroup : "") + " ----");
            string phaseLabel = phase == "python" ? "检查 Python 3.12" :
                                phase == "venv" ? "创建虚拟环境" :
                                phase == "deps" ? "安装 Python 依赖（uv 并行，失败回退 pip）" :
                                phase == "ffmpeg" ? "准备 FFmpeg" :
                                phase == "models" ? "多线程并行下载模型：" + modelGroup : phase;
            UpdateStep(idx, phaseLabel + "…", -1);

            ProcessStartInfo psi = new ProcessStartInfo("powershell.exe", args);
            psi.WorkingDirectory = _targetDir;
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = new UTF8Encoding(false);
            psi.StandardErrorEncoding = new UTF8Encoding(false);
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";
            psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            if (phase == "models") psi.EnvironmentVariables["VOICETRACE_AGG_PROGRESS"] = "1";
            try
            {
                string tmpDir = Path.Combine(_targetDir, @"data\.tmp");
                string pipCache = Path.Combine(_targetDir, @"data\.pip-cache");
                Directory.CreateDirectory(tmpDir);
                Directory.CreateDirectory(pipCache);
                // 把临时目录与 pip 缓存放在安装盘，避免占满空间较小的 C 盘
                psi.EnvironmentVariables["TEMP"] = tmpDir;
                psi.EnvironmentVariables["TMP"] = tmpDir;
                psi.EnvironmentVariables["PIP_CACHE_DIR"] = pipCache;
                psi.EnvironmentVariables["PIP_DISABLE_PIP_VERSION_CHECK"] = "1";
            }
            catch { }

            Process p = new Process();
            p.StartInfo = psi;
            object lineLock = new object();
            string lastLine = "";
            p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data != null)
                {
                    if (!e.Data.StartsWith("VT_PROGRESS ", StringComparison.Ordinal) && e.Data.Trim().Length > 0)
                    {
                        lock (lineLock) { lastLine = e.Data; }
                    }
                    HandlePhaseLine(idx, phase, modelGroup, e.Data);
                }
            };
            p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
            {
                if (e.Data == null) return;
                string line = e.Data.Trim();
                if (line.Length == 0) return;
                lock (lineLock) { lastLine = line; }
                Log("[stderr] " + line);
                if (phase != "models" && line.Length > 4 && line.Length < 100) SetDetail(idx, Shorten(line, 60));
            };
            try
            {
                if (!p.Start()) throw new Exception("无法启动 PowerShell 安装进程");
                lock (_procLock) { _activeProcess = p; }
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                while (!p.WaitForExit(200))
                {
                    if (_cancelRequested)
                    {
                        KillActiveProcess();
                        break;
                    }
                }
                p.WaitForExit();
                if (_cancelRequested) throw new OperationCanceledException();
                int code = p.ExitCode;
                if (code != 0)
                {
                    string tail;
                    lock (lineLock) { tail = lastLine; }
                    throw new Exception("阶段 " + label + " 失败（退出码 " + code + "）" + (tail.Length > 0 ? "：" + Shorten(tail, 180) : "，请点击「日志」查看详细原因"));
                }
            }
            finally
            {
                lock (_procLock) { if (_activeProcess == p) _activeProcess = null; }
                try { p.Dispose(); } catch { }
            }
        }

        private void HandlePhaseLine(int idx, string phase, string modelGroup, string line)
        {
            if (line == null) return;
            string t = line.TrimEnd();
            if (t.Length > 0 && !t.StartsWith("VT_PROGRESS ", StringComparison.Ordinal)) Log(t);
            if (t.Length == 0) return;
            if (phase == "models")
            {
                Match pg = Regex.Match(t, @"VT_PROGRESS\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)");
                if (pg.Success)
                {
                    long done = 0, total = 0;
                    int filesDone = 0, filesTotal = 0;
                    long.TryParse(pg.Groups[1].Value, out done);
                    long.TryParse(pg.Groups[2].Value, out total);
                    int.TryParse(pg.Groups[3].Value, out filesDone);
                    int.TryParse(pg.Groups[4].Value, out filesTotal);
                    double frac = total > 0 ? Math.Min(0.97, (double)done / total) : -1;
                    lock (_sync)
                    {
                        _modelsHasAggregate = true;
                        if (frac >= 0 && frac > _modelsProgressFraction) _modelsProgressFraction = frac;
                        if (frac >= 0) frac = _modelsProgressFraction;
                    }
                    string detail;
                    if (total > 0)
                    {
                        int pct = frac >= 0 ? (int)Math.Min(99, Math.Round(frac * 100)) : 0;
                        detail = "多线程并行下载模型：" + (done / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " / "
                            + (total / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB（" + pct + "%）· 已就绪 "
                            + filesDone + "/" + filesTotal + " 个文件";
                    }
                    else detail = "多线程并行下载模型：已就绪 " + filesDone + "/" + filesTotal + " 个文件";
                    UpdateStep(idx, detail, frac);
                    return;
                }
                bool hasAggregate;
                lock (_sync) { hasAggregate = _modelsHasAggregate; }
                if (hasAggregate)
                {
                    if (t.IndexOf("全部模型文件就绪", StringComparison.Ordinal) >= 0) SetDetail(idx, "模型校验通过");
                    return;
                }
                Match m = Regex.Match(t, @"(\d+)/(\d+)\s*MB\s*\((\d+)%\)");
                if (m.Success)
                {
                    int pct = 0;
                    int.TryParse(m.Groups[3].Value, out pct);
                    string name = "";
                    int colon = t.IndexOf(':');
                    if (colon > 0)
                    {
                        string prefix = t.Substring(0, colon).Trim();
                        int sp = prefix.LastIndexOf(' ');
                        name = sp >= 0 ? prefix.Substring(sp + 1).Trim() : prefix;
                    }
                    string detail = (name.Length > 0 ? Shorten(name, 28) + " · " : "") + m.Groups[1].Value + "/" + m.Groups[2].Value + " MB · " + pct + "%";
                    UpdateStep(idx, detail, Math.Min(0.97, pct / 100.0));
                    return;
                }
                Match g = Regex.Match(t, @"GET\s+(\S+)\s+->");
                if (g.Success) { SetDetail(idx, "下载 " + Shorten(g.Groups[1].Value, 44)); return; }
                if (t.IndexOf("SKIP ", StringComparison.Ordinal) >= 0) { SetDetail(idx, "已有模型文件，校验通过"); return; }
                if (t.IndexOf("全部模型文件就绪", StringComparison.Ordinal) >= 0) { SetDetail(idx, "模型校验通过"); return; }
                if (t.IndexOf("引导资源包", StringComparison.Ordinal) >= 0 || t.IndexOf("OK ", StringComparison.Ordinal) == 0)
                {
                    if (t.Length < 90) SetDetail(idx, t.StartsWith("OK", StringComparison.Ordinal) ? "校验通过 " + Shorten(t.Substring(2).Trim(), 44) : Shorten(t, 48));
                    return;
                }
            }
            if (t.StartsWith("[声鉴]", StringComparison.Ordinal))
            {
                string msg = t.Substring(4).Trim();
                if (msg.Length > 0 && msg.Length < 120) SetDetail(idx, Shorten(msg, 60));
            }
        }

        // ---------------- 收尾与启动 ----------------

        private void DoFinish(int idx)
        {
            if (_cancelRequested) throw new OperationCanceledException();
            UpdateStep(idx, "最终自检：核对核心文件…", 0.08);
            string[] required = new string[]
            {
                "app.py", "VERSION", @"core\config.py", @"core\updater.py", @"core\pipeline.py", @"core\same_song.py",
                @"core\app_audio.py",
                @"static\index.html", @"static\app.js", @"static\styles.css",
                @"static\float.html", @"static\float.js", @"static\float.css",
                @"scripts\setup_windows.ps1", @"scripts\setup_models.py", @"scripts\fast_download.py",
                @".venv\Scripts\python.exe", @"tools\ffmpeg\bin\ffmpeg.exe", "声鉴VoiceTrace.exe"
            };
            if (_profile == "lite")
            {
                required = new string[]
                {
                    "lite_app.py", "requirements-lite.txt", @"static\lite.html", @"static\lite.js", @"static\lite.css",
                    @"static\float.html", @"static\float.js", @"static\float.css",
                    "VERSION", @"core\config.py", @"core\live_suspicion.py", @"core\lite_kind.py", @"core\models.py",
                    @"core\app_audio.py",
                    @"core\singing.py", @"core\dual_view.py", @"core\lite_review.py", @"core\sofia_runtime.py",
                    @"scripts\setup_windows.ps1", @"scripts\setup_models.py",
                    @".venv\Scripts\python.exe", @"tools\ffmpeg\bin\ffmpeg.exe", "声鉴VoiceTrace.exe"
                };
            }
            List<string> missing = new List<string>();
            foreach (string rel in required)
            {
                string full = Path.Combine(_targetDir, rel);
                if (!File.Exists(full) || new FileInfo(full).Length == 0) missing.Add(rel);
            }
            if (missing.Count > 0) throw new Exception("安装校验缺少文件：" + String.Join("、", missing.ToArray()));

            if (_cancelRequested) throw new OperationCanceledException();
            UpdateStep(idx, "最终自检：Python 虚拟环境与 FFmpeg 可执行性…", 0.22);
            string venvPy = Path.Combine(_targetDir, @".venv\Scripts\python.exe");
            string detail;
            if (!EnvironmentDoctor.VerifyVenvPython(venvPy, out detail)) throw new Exception("最终自检失败：" + detail);
            if (!EnvironmentDoctor.VerifyFfmpeg(Path.Combine(_targetDir, @"tools\ffmpeg\bin\ffmpeg.exe"), out detail)) throw new Exception("最终自检失败：" + detail);
            Log("最终自检：Python 3.12 虚拟环境与 FFmpeg 运行正常");

            if (_cancelRequested) throw new OperationCanceledException();
            UpdateStep(idx, "最终自检：验证 PyTorch 等全部依赖可导入…", 0.36);
            bool cuda;
            string gpuNote;
            if (!EnvironmentDoctor.VerifyVenvImports(venvPy, _targetDir, _profile, out detail, out cuda, out gpuNote))
                throw new Exception("最终自检失败：Python 依赖不可用（" + detail + "）");
            Log("最终自检：依赖导入通过（" + detail + "）");
            if (_profile == "lite") Log("极速轻量版：" + gpuNote);
            else if (!cuda) Log("提示：" + gpuNote);

            if (_cancelRequested) throw new OperationCanceledException();
            List<string> groups = new List<string>();
            if (_profile == "lite")
            {
                groups.Add("core"); groups.Add("lite_review"); groups.Add("sofia"); groups.Add("demucs");
            }
            else
            {
                groups.Add("core"); groups.Add("extra"); groups.Add("music");
                if (_profile == "full") groups.Add("vision");
                groups.Add("sofia"); groups.Add("mediapipe");
            }
            string groupArgs = String.Join(" ", groups.ToArray());
            UpdateStep(idx, _profile == "lite" ? "最终自检：校验双旗舰与歌曲复核模型文件完整性与校验和…" : "最终自检：校验全部所选模型文件完整性与校验和…", 0.55);
            Log("---- 最终全量模型校验：" + groupArgs + " ----");
            string modelOut = RunChildProcess(idx, venvPy, "-u scripts\\setup_models.py " + groupArgs + " --check",
                "最终模型完整性校验", 420000, false, delegate(string line)
                {
                    if (line == null) return;
                    if (line.IndexOf("缺失", StringComparison.Ordinal) >= 0 || line.IndexOf("失败", StringComparison.Ordinal) >= 0 ||
                        line.IndexOf("全部模型文件就绪", StringComparison.Ordinal) >= 0 || line.IndexOf("=== 模型就绪检查", StringComparison.Ordinal) >= 0)
                        Log(line);
                });
            string lastLine = "";
            if (!String.IsNullOrEmpty(modelOut))
            {
                string[] lines = modelOut.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
                if (lines.Length > 0) lastLine = lines[lines.Length - 1].Trim();
            }
            Log("最终自检：模型完整性校验通过（" + groupArgs + "）" + (lastLine.Length > 0 ? " — " + lastLine : ""));
            if (_cancelRequested) throw new OperationCanceledException();

            UpdateStep(idx, "最终自检：记录安装信息与创建快捷方式…", 0.85);
            try
            {
                string info = "version=" + Program.AppVersion + Environment.NewLine + "profile=" + _profile + Environment.NewLine
                    + "installed_at=" + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + Environment.NewLine
                    + "install_dir=" + _targetDir + Environment.NewLine + "environment=" + (_envReport != null ? _envReport.Summary : "checked") + Environment.NewLine;
                File.WriteAllText(Path.Combine(_targetDir, @"data\install_info.txt"), info, new UTF8Encoding(false));
            }
            catch { }

            string shortcutDetail = "";
            if (_opt.NoShortcut)
            {
                shortcutDetail = "已跳过创建桌面快捷方式";
                Log("按参数跳过创建桌面快捷方式");
            }
            else
            {
                // v1.38：桌面受控文件夹/权限拦截时，自动回退到公共桌面或开始菜单；快捷方式失败不阻断安装
                List<string> shortcutDirs = new List<string>();
                try { shortcutDirs.Add(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory)); } catch { }
                try { shortcutDirs.Add(Environment.GetFolderPath(Environment.SpecialFolder.CommonDesktopDirectory)); } catch { }
                try { shortcutDirs.Add(Environment.GetFolderPath(Environment.SpecialFolder.Programs)); } catch { }
                string exe = Path.Combine(_targetDir, "声鉴VoiceTrace.exe");
                string icon = Path.Combine(_targetDir, @"static\assets\favicon.ico");
                if (!File.Exists(icon)) icon = Path.Combine(_targetDir, "声鉴VoiceTrace.exe") + ",0";
                string shortcutName = _profile == "lite" ? "声鉴 VoiceTrace 极速版" : "声鉴 VoiceTrace";
                string created = "";
                Exception lastShortcutEx = null;
                foreach (string dir in shortcutDirs)
                {
                    if (String.IsNullOrEmpty(dir)) continue;
                    try
                    {
                        string lnk = Path.Combine(dir, shortcutName + ".lnk");
                        CreateShortcut(lnk, exe, _targetDir, icon);
                        if (File.Exists(lnk)) { created = lnk; break; }
                    }
                    catch (Exception ex)
                    {
                        lastShortcutEx = ex;
                        Log("快捷方式创建位置不可用（" + dir + "）：" + ex.Message + "，自动尝试下一个位置…");
                    }
                }
                if (created.Length > 0)
                {
                    shortcutDetail = "已创建快捷方式「" + shortcutName + "」";
                    Log(shortcutDetail + "：" + created);
                    // v1.42：同时创建桌面「声鉴实时检测悬浮窗」快捷方式（--float 直接拉起置顶小窗，完整版/极速版共用）
                    try
                    {
                        string fdir = Path.GetDirectoryName(created);
                        if (!String.IsNullOrEmpty(fdir))
                        {
                            string floatLnk = Path.Combine(fdir, "声鉴实时检测悬浮窗.lnk");
                            CreateShortcut(floatLnk, exe, _targetDir, icon, "--float", "声鉴 VoiceTrace — 实时检测悬浮窗（置顶小窗 · 麦克风 / 虚拟跳线实时检测）");
                            if (File.Exists(floatLnk))
                            {
                                shortcutDetail += " + 悬浮窗快捷方式「声鉴实时检测悬浮窗」";
                                Log("已创建悬浮窗快捷方式：" + floatLnk);
                            }
                        }
                    }
                    catch (Exception fex)
                    {
                        Log("悬浮窗快捷方式未创建（不影响启动，可在启动器或页面点击「悬浮窗模式」）：" + fex.Message);
                    }
                }
                else
                {
                    shortcutDetail = "快捷方式未创建（不影响启动，可双击安装目录中的 声鉴VoiceTrace.exe）";
                    Log("警告：" + shortcutDetail + (lastShortcutEx != null ? "：" + lastShortcutEx.Message : ""));
                }
            }

            try
            {
                string tmp = Path.Combine(_targetDir, @"data\.tmp");
                if (Directory.Exists(tmp))
                {
                    foreach (string f in Directory.GetFiles(tmp)) { try { File.Delete(f); } catch { } }
                    foreach (string d in Directory.GetDirectories(tmp)) { try { Directory.Delete(d, true); } catch { } }
                }
            }
            catch { }

            string vcMissing;
            if (!EnvironmentDoctor.GetVcRuntimeFilesOk(out vcMissing))
                Log("提示：最终检查发现 VC++ 运行库文件仍不完整（" + vcMissing + "）；PyTorch 导入已通过，如后续出现 DLL 错误请手动安装 vc_redist.x64.exe。");

            UpdateStep(idx, "全部环境、依赖与模型校验通过", 1.0);
            _finishDetail = "全量自检通过（Python 3.12 / 依赖 / FFmpeg / " + (_profile == "lite" ? "双旗舰与歌曲复核模型" : "全部所选模型") + "），" + shortcutDetail + "；以后双击桌面图标或 声鉴VoiceTrace.exe 即可启动";
            SetDetail(idx, _finishDetail);
        }

        private static void CreateShortcut(string lnk, string target, string workDir, string icon, string arguments = null, string description = null)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null) throw new Exception("系统未注册 WScript.Shell，无法创建快捷方式");
            object shell = Activator.CreateInstance(shellType);
            object sc = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnk });
            Type scType = sc.GetType();
            scType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, sc, new object[] { target });
            scType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, sc, new object[] { workDir });
            scType.InvokeMember("IconLocation", BindingFlags.SetProperty, null, sc, new object[] { icon });
            if (!String.IsNullOrEmpty(arguments))
                scType.InvokeMember("Arguments", BindingFlags.SetProperty, null, sc, new object[] { arguments });
            string desc = String.IsNullOrEmpty(description) ? "声鉴 VoiceTrace — AI 假唱 / 修音 / 画面取证" : description;
            scType.InvokeMember("Description", BindingFlags.SetProperty, null, sc, new object[] { desc });
            scType.InvokeMember("Save", BindingFlags.InvokeMethod, null, sc, null);
        }

        private void DoLaunch(int idx)
        {
            string exe = Path.Combine(_targetDir, "声鉴VoiceTrace.exe");
            if (!File.Exists(exe)) throw new Exception("未找到启动器：" + exe);
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(exe);
                psi.WorkingDirectory = _targetDir;
                psi.UseShellExecute = true;
                Process.Start(psi);
                Launched = true;
                SetDetail(idx, "已启动 声鉴VoiceTrace.exe");
                Log("已启动客户端：" + exe);
            }
            catch (Exception ex)
            {
                // v1.38：安装已全部通过，自动启动失败不再把安装结果判为失败，允许点击「立即启动」重试
                Launched = false;
                Log("提示：自动启动失败（安装本身已完成）：" + ex.Message + "；可点击「立即启动」或稍后双击桌面图标。");
                SetDetail(idx, "安装已完成，但自动启动未成功：" + Shorten(ex.Message, 80) + "；请点击「立即启动」或双击桌面图标。");
            }
        }

        // ---------------- 小工具 ----------------

        private static bool IsHttpUrl(string s)
        {
            return s.StartsWith("http://", StringComparison.OrdinalIgnoreCase) || s.StartsWith("https://", StringComparison.OrdinalIgnoreCase);
        }

        private static string HostOf(string url)
        {
            try { return new Uri(url).Host; } catch { return url; }
        }

        private static string Shorten(string s, int max)
        {
            if (String.IsNullOrEmpty(s)) return "";
            s = s.Replace("\r", " ").Replace("\n", " ").Trim();
            if (s.Length <= max) return s;
            return s.Substring(0, Math.Max(1, max - 1)) + "…";
        }

        private static string ParseSha(string text)
        {
            Match m = Regex.Match(text ?? "", @"\b[0-9a-fA-F]{64}\b");
            return m.Success ? m.Value.ToLowerInvariant() : "";
        }

        private static string ComputeSha256(string path)
        {
            using (SHA256 sha = SHA256.Create())
            using (FileStream fs = File.OpenRead(path))
            {
                byte[] hash = sha.ComputeHash(fs);
                StringBuilder sb = new StringBuilder();
                foreach (byte b in hash) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        private static string HttpGetText(string url, int timeoutMs)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
                req.UserAgent = "VoiceTrace-Setup/" + Program.AppVersion;
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.AllowAutoRedirect = true;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (StreamReader sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                    return sr.ReadToEnd();
            }
            catch { return ""; }
        }
    }
}