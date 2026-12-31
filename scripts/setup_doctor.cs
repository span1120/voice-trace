// 声鉴 VoiceTrace 轻量 EXE 客户端安装器 —— 运行环境体检与自动补齐
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using Microsoft.Win32;
using System.Management;

namespace VoiceTraceSetup
{
    internal sealed class EnvironmentReport
    {
        public bool Fatal;
        public string FatalMessage = "";
        public string OsName = "";
        public string PowerShellVersion = "";
        public string DotNetText = "";
        public bool IsAdmin;
        public bool VcRuntimeOk;
        public bool TargetWritable;
        public int OldProcessesStopped;
        public bool NetworkOk;
        public string NetworkSummary = "";
        public string Summary = "";
        public List<string> Warnings = new List<string>();
    }

    internal static class EnvironmentDoctor
    {
        public static bool IsAdministrator()
        {
            try
            {
                using (WindowsIdentity id = WindowsIdentity.GetCurrent())
                {
                    if (id == null) return false;
                    WindowsPrincipal p = new WindowsPrincipal(id);
                    return p.IsInRole(WindowsBuiltInRole.Administrator);
                }
            }
            catch { return false; }
        }

        public static string GetOsDescription(out string error, out bool warn)
        {
            error = "";
            warn = false;
            bool is64 = false;
            try { is64 = Environment.Is64BitOperatingSystem; } catch { }
            if (!is64)
            {
                error = "声鉴 VoiceTrace 需要 64 位 Windows 10 / 11，当前系统不是 64 位，无法安装。";
                return "";
            }
            string product = "Windows";
            string display = "";
            string build = "0";
            string ubr = "";
            int major = 10;
            try
            {
                using (RegistryKey bs = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
                using (RegistryKey k = bs.OpenSubKey(@"SOFTWARE\Microsoft\Windows NT\CurrentVersion"))
                {
                    if (k != null)
                    {
                        product = Convert.ToString(k.GetValue("ProductName") ?? "Windows");
                        display = Convert.ToString(k.GetValue("DisplayVersion") ?? k.GetValue("ReleaseId") ?? "");
                        build = Convert.ToString(k.GetValue("CurrentBuildNumber") ?? "0");
                        ubr = Convert.ToString(k.GetValue("UBR") ?? "");
                        int maj = 0;
                        int.TryParse(Convert.ToString(k.GetValue("CurrentMajorVersionNumber") ?? ""), out maj);
                        if (maj > 0) major = maj;
                    }
                }
            }
            catch { }
            int buildNum = 0;
            int.TryParse(build, out buildNum);
            string osLabel = product;
            if (buildNum >= 22000) osLabel = "Windows 11";
            else if (major >= 10 && buildNum >= 10240) osLabel = "Windows 10";
            string desc = osLabel + (display.Length > 0 ? " " + display : "") + " · Build " + (build.Length > 0 ? build : "?") + (ubr.Length > 0 ? "." + ubr : "") + " · 64 位";
            if (buildNum > 0 && buildNum < 10240)
            {
                error = "声鉴 VoiceTrace 需要 Windows 10 / 11 64 位；当前系统版本较旧（" + desc + "），无法保证 Python 3.12 / PyTorch 可运行，请先升级 Windows。";
                return desc;
            }
            if (buildNum > 0 && buildNum < 17763)
            {
                warn = true;
            }
            return desc;
        }

        public static string GetPowerShellVersion(out string error)
        {
            error = "";
            string outp = HardwareDetector.RunCapture("powershell.exe",
                "-NoProfile -ExecutionPolicy Bypass -Command \"$PSVersionTable.PSVersion.Major.ToString() + '.' + $PSVersionTable.PSVersion.Minor.ToString() + '.' + $PSVersionTable.PSVersion.Build.ToString()\"", 5000);
            string ver = (outp ?? "").Trim();
            Match m = Regex.Match(ver, @"^\d+\.\d+(\.\d+)?");
            if (!m.Success)
            {
                error = "未找到可用的 Windows PowerShell（powershell.exe），无法执行自动安装脚本；请确认系统组件完整或先更新 Windows。";
                return "";
            }
            int major = 0;
            int.TryParse(m.Value.Split('.')[0], out major);
            if (major < 5)
            {
                error = "检测到 Windows PowerShell " + m.Value + "，版本过旧（需要 5.1 及以上）。请更新 Windows Management Framework 5.1 后重试。";
                return m.Value;
            }
            return m.Value;
        }

        public static string GetDotNetText()
        {
            try
            {
                using (RegistryKey bs = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
                using (RegistryKey k = bs.OpenSubKey(@"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full"))
                {
                    if (k != null)
                    {
                        object rel = k.GetValue("Release");
                        int release = 0;
                        if (rel != null) int.TryParse(Convert.ToString(rel), out release);
                        if (release >= 533320) return ".NET Framework 4.8.1（内置）";
                        if (release >= 528040) return ".NET Framework 4.8（满足要求）";
                        if (release >= 394254) return ".NET Framework 4.6.2+（可用）";
                        if (release > 0) return ".NET Framework 4.x（Release " + release + "，可用）";
                    }
                }
            }
            catch { }
            return ".NET Framework 4.x（未读到版本号，按系统默认可用继续）";
        }

        public static bool GetVcRuntimeFilesOk(out string missing)
        {
            missing = "";
            try
            {
                string sys = Environment.GetFolderPath(Environment.SpecialFolder.System);
                string[] files = new string[] { "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll" };
                List<string> miss = new List<string>();
                foreach (string f in files)
                {
                    string p = Path.Combine(sys, f);
                    if (!File.Exists(p)) miss.Add(f);
                }
                if (miss.Count > 0)
                {
                    missing = String.Join("、", miss.ToArray());
                    return false;
                }
                return true;
            }
            catch (Exception ex)
            {
                missing = ex.Message;
                return false;
            }
        }

        public static bool EnsureVcRuntime(Action<string> log, Action<string> progress, out string detail)
        {
            detail = "";
            string missing;
            if (GetVcRuntimeFilesOk(out missing))
            {
                detail = "VC++ 2015–2022 x64 运行库正常";
                if (log != null) log("系统运行库：已检测到 VC++ 2015–2022 x64 运行库（msvcp140 / vcruntime140 / vcruntime140_1）");
                return true;
            }
            if (log != null) log("系统运行库：缺少 " + missing + "，准备自动下载并安装 Microsoft Visual C++ 2015–2022 x64 运行库…");
            if (progress != null) progress("正在补齐 VC++ 2015–2022 x64 运行库（约 25 MB）…");
            string cacheDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoiceTraceSetup", "cache");
            string exe = Path.Combine(cacheDir, "vc_redist.x64.exe");
            bool downloaded = File.Exists(exe) && new FileInfo(exe).Length > 15000000 && VerifyAuthenticode(exe, log);
            if (!downloaded)
            {
                try { Directory.CreateDirectory(cacheDir); } catch { }
                string[] urls = new string[]
                {
                    "https://aka.ms/vs/17/release/vc_redist.x64.exe",
                    "https://aka.ms/vs/16/release/vc_redist.x64.exe"
                };
                string last = "";
                // v1.38：每个源最多尝试 2 轮（短暂断网/限速时自动恢复），仍失败才继续后续步骤
                for (int round = 0; round < 2 && !downloaded; round++)
                {
                    if (round > 0)
                    {
                        if (log != null) log("VC++ 运行库下载源第一轮未成功，2 秒后自动重试…");
                        System.Threading.Thread.Sleep(2000);
                    }
                    foreach (string url in urls)
                    {
                        try
                        {
                            if (log != null) log("下载 VC++ 运行库" + (round > 0 ? "（重试）" : "") + "：" + url);
                            DownloadToFile(url, exe, 180000);
                            if (new FileInfo(exe).Length < 15000000) throw new Exception("文件过小");
                            if (!VerifyAuthenticode(exe, log)) throw new Exception("数字签名校验未通过");
                            downloaded = true;
                            break;
                        }
                        catch (Exception ex)
                        {
                            last = ex.Message;
                            if (log != null) log("VC++ 运行库下载失败：" + ex.Message);
                            try { if (File.Exists(exe)) File.Delete(exe); } catch { }
                        }
                    }
                }
                if (!downloaded)
                {
                    detail = "VC++ 运行库下载失败：" + last;
                    if (log != null) log("警告：无法下载 VC++ 运行库（" + last + "），将继续尝试后续步骤。");
                    return false;
                }
            }

            int exitCode = -999;
            try
            {
                if (log != null) log("正在静默安装 VC++ 2015–2022 x64 运行库（可能需要点击一次 UAC 管理员确认）…");
                ProcessStartInfo psi = new ProcessStartInfo(exe, "/install /quiet /norestart");
                if (IsAdministrator())
                {
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                }
                else
                {
                    psi.UseShellExecute = true;
                    psi.Verb = "runas";
                }
                using (Process p = Process.Start(psi))
                {
                    if (p != null)
                    {
                        if (!p.WaitForExit(300000))
                        {
                            try { p.Kill(); } catch { }
                            if (log != null) log("警告：VC++ 运行库安装超时（5 分钟），继续后续步骤。");
                        }
                        else exitCode = p.ExitCode;
                    }
                }
            }
            catch (Exception ex)
            {
                if (log != null) log("警告：VC++ 运行库自动安装未完成（" + ex.Message + "）。如后续 PyTorch 报缺少 DLL，可手动安装：https://aka.ms/vs/17/release/vc_redist.x64.exe");
            }

            string stillMissing;
            bool ok = GetVcRuntimeFilesOk(out stillMissing);
            if (ok)
            {
                detail = "VC++ 2015–2022 x64 运行库已自动补齐";
                if (log != null) log("系统运行库：VC++ 运行库已补齐（安装程序退出码 " + exitCode + "）");
                return true;
            }
            detail = "VC++ 运行库仍缺少 " + stillMissing + "（后续会自动验证 PyTorch；若失败可通过日志手动安装）";
            if (log != null) log("警告：VC++ 运行库安装后仍缺少 " + stillMissing + "（退出码 " + exitCode + "）；继续后续步骤，并在依赖自检中验证。");
            return false;
        }

        private static bool VerifyAuthenticode(string path, Action<string> log)
        {
            try
            {
                string ps = HardwareDetector.RunCapture("powershell.exe",
                    "-NoProfile -Command \"(Get-AuthenticodeSignature -LiteralPath '" + path.Replace("'", "''") + "').Status\"", 6000);
                if (ps != null && ps.IndexOf("Valid", StringComparison.OrdinalIgnoreCase) >= 0) return true;
                if (log != null) log("VC++ 运行库数字签名状态：" + (ps ?? "").Trim());
                return false;
            }
            catch { return false; }
        }

        private static void DownloadToFile(string url, string dest, int timeoutMs)
        {
            string part = dest + ".part";
            try { if (File.Exists(part)) File.Delete(part); } catch { }
            HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
            req.UserAgent = "VoiceTrace-Setup/" + Program.AppVersion;
            req.Timeout = 30000;
            req.ReadWriteTimeout = 45000;
            req.AllowAutoRedirect = true;
            using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
            using (Stream rs = resp.GetResponseStream())
            using (FileStream fs = new FileStream(part, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                byte[] buf = new byte[65536];
                int n;
                while ((n = rs.Read(buf, 0, buf.Length)) > 0) fs.Write(buf, 0, n);
            }
            if (File.Exists(dest)) File.Delete(dest);
            File.Move(part, dest);
        }

        public static bool TestDirectoryWritable(string targetDir, Action<string> log, out string error)
        {
            error = "";
            try
            {
                string full = Path.GetFullPath(targetDir);
                if (full.Length <= 3)
                {
                    error = "不能直接安装到磁盘根目录，请使用子目录（例如 D:\\VoiceTrace）。";
                    return false;
                }
                if (full.Length > 150 && log != null)
                    log("提示：安装路径较长（" + full.Length + " 个字符），部分 Windows 组件对长路径兼容性一般，建议使用 D:\\VoiceTrace 这类短路径。");
                Directory.CreateDirectory(full);
                Directory.CreateDirectory(Path.Combine(full, "data"));
                Directory.CreateDirectory(Path.Combine(full, "data", ".tmp"));
                Directory.CreateDirectory(Path.Combine(full, "data", ".pip-cache"));
                string probe = Path.Combine(full, "data", ".tmp", ".vt_write_test_" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".tmp");
                File.WriteAllText(probe, "ok", new UTF8Encoding(false));
                if (!File.Exists(probe)) throw new Exception("写入测试文件失败");
                File.Delete(probe);
                return true;
            }
            catch (UnauthorizedAccessException)
            {
                error = "没有权限写入安装目录：" + targetDir + "。请更换为 D:\\VoiceTrace（或你有写入权限的磁盘目录），或以管理员身份运行安装器。";
                return false;
            }
            catch (Exception ex)
            {
                error = "安装目录不可写或无法创建：" + targetDir + "（" + ex.Message + "）。请更换目录（例如 D:\\VoiceTrace）或检查磁盘状态。";
                return false;
            }
        }

        public static int StopTargetProcesses(string targetDir, Action<string> log)
        {
            int killed = 0;
            try
            {
                string targetFull = Path.GetFullPath(targetDir);
                if (!targetFull.EndsWith(Path.DirectorySeparatorChar.ToString())) targetFull += Path.DirectorySeparatorChar;
                int myPid = Process.GetCurrentProcess().Id;
                List<int> pids = new List<int>();
                List<string> names = new List<string>();
                using (ManagementObjectSearcher searcher = new ManagementObjectSearcher("SELECT ProcessId, Name, ExecutablePath, CommandLine FROM Win32_Process"))
                {
                    foreach (ManagementObject mo in searcher.Get())
                    {
                        try
                        {
                            int pid = Convert.ToInt32(mo["ProcessId"], CultureInfo.InvariantCulture);
                            if (pid == myPid || pid <= 4) continue;
                            string name = Convert.ToString(mo["Name"] ?? "");
                            string exe = Convert.ToString(mo["ExecutablePath"] ?? "");
                            string cmd = Convert.ToString(mo["CommandLine"] ?? "");
                            bool match = false;
                            if (exe.Length > 0 && exe.StartsWith(targetFull, StringComparison.OrdinalIgnoreCase)) match = true;
                            else if (cmd.IndexOf(targetFull, StringComparison.OrdinalIgnoreCase) >= 0 &&
                                     (name.IndexOf("python", StringComparison.OrdinalIgnoreCase) >= 0 || name.IndexOf("voice", StringComparison.OrdinalIgnoreCase) >= 0))
                                match = true;
                            if (!match) continue;
                            // 不误杀安装器自身或同目录新安装的临时进程
                            if (exe.StartsWith(targetFull, StringComparison.OrdinalIgnoreCase) && name.Equals("声鉴VoiceTrace.exe", StringComparison.OrdinalIgnoreCase))
                            { }
                            // 只清理声鉴客户端/服务相关进程；避免误杀用户放在安装目录下的无关工具
                            bool likelyOurs = exe.StartsWith(targetFull, StringComparison.OrdinalIgnoreCase)
                                && (name.IndexOf("声鉴", StringComparison.Ordinal) >= 0 || name.IndexOf("python", StringComparison.OrdinalIgnoreCase) >= 0);
                            bool uvicorn = cmd.IndexOf("uvicorn", StringComparison.OrdinalIgnoreCase) >= 0 && cmd.IndexOf("app:app", StringComparison.OrdinalIgnoreCase) >= 0;
                            if (!likelyOurs && !uvicorn) continue;
                            if (!pids.Contains(pid))
                            {
                                pids.Add(pid);
                                names.Add(name + " (PID " + pid + ")");
                            }
                        }
                        catch { }
                    }
                }
                foreach (int pid in pids)
                {
                    try
                    {
                        ProcessStartInfo psi = new ProcessStartInfo("taskkill.exe", "/PID " + pid + " /T /F");
                        psi.UseShellExecute = false;
                        psi.CreateNoWindow = true;
                        psi.RedirectStandardOutput = true;
                        psi.RedirectStandardError = true;
                        using (Process p = Process.Start(psi))
                        {
                            try { p.WaitForExit(3000); } catch { }
                        }
                        killed++;
                    }
                    catch { }
                }
                if (killed > 0)
                {
                    if (log != null) log("已自动关闭安装目录内正在运行的旧版/启动器进程：" + String.Join("、", names.ToArray()));
                    System.Threading.Thread.Sleep(600);
                }
            }
            catch (Exception ex)
            {
                if (log != null) log("检查已有进程时出现提示：" + ex.Message);
            }
            return killed;
        }

        public static void CheckPortAndNetwork(string targetDir, Action<string> log, out bool networkOk, out string summary)
        {
            networkOk = false;
            List<string> parts = new List<string>();
            try
            {
                IPGlobalProperties ip = IPGlobalProperties.GetIPGlobalProperties();
                IPEndPoint[] eps = ip.GetActiveTcpListeners();
                bool portBusy = false;
                foreach (IPEndPoint ep in eps) { if (ep.Port == 8765) { portBusy = true; break; } }
                if (portBusy && log != null) log("提示：本机端口 8765 正在被占用（可能是旧声鉴或开发服务）；若启动后浏览器未打开，请检查启动器日志。");
            }
            catch { }

            string[,] hosts = new string[,]
            {
                { "Gitee 发布源", "gitee.com" },
                { "GitHub 发布源", "github.com" },
                { "清华 PyPI 镜像", "pypi.tuna.tsinghua.edu.cn" },
                { "阿里云 PyPI 镜像", "mirrors.aliyun.com" },
                { "HuggingFace 镜像", "hf-mirror.com" }
            };
            int okCount = 0;
            for (int i = 0; i < hosts.GetLength(0); i++)
            {
                bool ok = TcpCheck(hosts[i, 1], 443, 1100);
                if (ok) okCount++;
                parts.Add(hosts[i, 0] + (ok ? " ✓" : " ×"));
            }
            networkOk = okCount > 0;
            summary = String.Join(" · ", parts.ToArray());
            if (log != null)
            {
                log("网络连通性：" + summary);
                if (!networkOk) log("警告：未探测到可访问的下载源（Gitee / GitHub / PyPI / HuggingFace 镜像均超时）；如果本机已有缓存或已有安装可继续，否则后续下载可能失败。");
            }
        }

        private static bool TcpCheck(string host, int port, int timeoutMs)
        {
            try
            {
                using (TcpClient c = new TcpClient())
                {
                    IAsyncResult ar = c.BeginConnect(host, port, null, null);
                    bool done = ar.AsyncWaitHandle.WaitOne(timeoutMs, false);
                    if (!done) return false;
                    c.EndConnect(ar);
                    return true;
                }
            }
            catch { return false; }
        }

        // 返回完整环境体检结果；致命问题写入 Fatal=true 由调用者抛出
        public static EnvironmentReport Preflight(string targetDir, Action<string> log, Action<string> progress)
        {
            EnvironmentReport r = new EnvironmentReport();
            r.IsAdmin = IsAdministrator();
            if (progress != null) progress("检查 Windows 版本与 64 位环境…");
            string osErr;
            bool osWarn;
            r.OsName = GetOsDescription(out osErr, out osWarn);
            if (osErr.Length > 0)
            {
                r.Fatal = true; r.FatalMessage = osErr;
                return r;
            }
            if (log != null)
            {
                log("操作系统：" + r.OsName + (osWarn ? "（建议升级到 Windows 10 1903+ / Windows 11）" : ""));
                if (osWarn) r.Warnings.Add("Windows 版本较旧，建议升级到 Windows 10 1903+ 或 Windows 11");
                log("当前权限：" + (r.IsAdmin ? "管理员" : "标准用户（安装目录建议放在 D:\\VoiceTrace 等用户可写目录）"));
            }

            if (progress != null) progress("检查 Windows PowerShell 与 .NET 环境…");
            string psErr;
            r.PowerShellVersion = GetPowerShellVersion(out psErr);
            if (psErr.Length > 0)
            {
                r.Fatal = true; r.FatalMessage = psErr;
                return r;
            }
            r.DotNetText = GetDotNetText();
            if (log != null)
            {
                log("PowerShell：" + r.PowerShellVersion + "  ·  " + r.DotNetText);
            }

            if (progress != null) progress("检查安装目录可写权限…");
            string dirErr;
            r.TargetWritable = TestDirectoryWritable(targetDir, log, out dirErr);
            if (!r.TargetWritable)
            {
                r.Fatal = true; r.FatalMessage = dirErr;
                return r;
            }
            if (log != null) log("安装目录可写检查通过：" + targetDir + "（临时文件与 pip 缓存将放在安装盘 data 目录，避免占满 C 盘）");

            if (progress != null) progress("检查并关闭旧版占用进程…");
            r.OldProcessesStopped = StopTargetProcesses(targetDir, log);

            if (progress != null) progress("检查并补齐 VC++ 系统运行库…");
            string vcDetail;
            r.VcRuntimeOk = EnsureVcRuntime(log, progress, out vcDetail);

            if (progress != null) progress("检测下载源网络连通性…");
            string netSummary;
            CheckPortAndNetwork(targetDir, log, out r.NetworkOk, out netSummary);
            r.NetworkSummary = netSummary;

            if (progress != null) progress("整理环境体检结果…");
            r.Summary = "系统环境就绪：" + r.OsName + " · PowerShell " + r.PowerShellVersion + " · " + (r.VcRuntimeOk ? "VC++ 运行库正常" : "VC++ 运行库需关注") + " · 目录可写 · " + (r.NetworkOk ? "网络可访问" : "网络未探测到源");
            if (log != null) log(r.Summary);
            return r;
        }

        // ---------------- v1.38 磁盘空间与安全清理 ----------------

        public static long GetFreeBytes(string targetDir)
        {
            try
            {
                string root = Path.GetPathRoot(Path.GetFullPath(targetDir));
                if (String.IsNullOrEmpty(root)) return -1;
                DriveInfo di = new DriveInfo(root);
                if (!di.IsReady) return -1;
                return di.AvailableFreeSpace;
            }
            catch { return -1; }
        }

        private static long DeletePathForSpace(string path, Action<string> log)
        {
            try
            {
                if (File.Exists(path))
                {
                    long len = new FileInfo(path).Length;
                    try { File.SetAttributes(path, FileAttributes.Normal); } catch { }
                    File.Delete(path);
                    return len;
                }
                if (Directory.Exists(path))
                {
                    long bytes = 0;
                    try
                    {
                        foreach (string f in Directory.GetFiles(path, "*", SearchOption.AllDirectories))
                        {
                            try { bytes += new FileInfo(f).Length; } catch { }
                        }
                    }
                    catch { }
                    try { Directory.Delete(path, true); } catch { }
                    return bytes;
                }
            }
            catch { }
            return 0;
        }

        /// <summary>只清理可安全重建/重下的缓存与临时文件，不碰已下载模型、.venv、源码和当前版本安装包。</summary>
        public static long CleanupForDiskSpace(string targetDir, Action<string> log)
        {
            long removed = 0;
            try
            {
                string data = Path.Combine(targetDir, "data");
                // 临时目录（安装器/uv/pip 的临时文件，可重建）
                try
                {
                    string tmp = Path.Combine(data, ".tmp");
                    if (Directory.Exists(tmp))
                    {
                        foreach (string f in Directory.GetFiles(tmp)) removed += DeletePathForSpace(f, log);
                        foreach (string d in Directory.GetDirectories(tmp)) removed += DeletePathForSpace(d, log);
                    }
                }
                catch { }
                removed += DeletePathForSpace(Path.Combine(data, ".uv-cache"), log);
                removed += DeletePathForSpace(Path.Combine(data, ".pip-cache"), log);

                // 旧版本安装包缓存与断点残留（当前版本保留，便于续传）
                try
                {
                    string cacheDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoiceTraceSetup", "cache");
                    if (Directory.Exists(cacheDir))
                    {
                        string curTag = "v" + Program.AppVersion;
                        foreach (string f in Directory.GetFiles(cacheDir))
                        {
                            string name = Path.GetFileName(f);
                            if (name.StartsWith("vc_redist", StringComparison.OrdinalIgnoreCase)) continue;
                            bool stale = name.IndexOf("VoiceTrace-", StringComparison.OrdinalIgnoreCase) >= 0 && name.IndexOf(curTag, StringComparison.OrdinalIgnoreCase) < 0;
                            if (name.EndsWith(".tmp", StringComparison.OrdinalIgnoreCase) || name.EndsWith(".assembling", StringComparison.OrdinalIgnoreCase)) stale = true;
                            if (stale) removed += DeletePathForSpace(f, log);
                        }
                        foreach (string d in Directory.GetDirectories(cacheDir))
                        {
                            string name = Path.GetFileName(d);
                            if (name.StartsWith("VoiceTrace-", StringComparison.OrdinalIgnoreCase) && name.IndexOf(curTag, StringComparison.OrdinalIgnoreCase) < 0)
                                removed += DeletePathForSpace(d, log);
                        }
                    }
                }
                catch { }
            }
            catch { }
            if (removed > 0 && log != null)
                log("已安全清理缓存/临时文件约 " + (removed / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MB");
            return removed;
        }

        public static void EnsureDiskSpace(string targetDir, double requiredGb, string stage, Action<string> log, Action<string> progress)
        {
            if (String.Equals(Environment.GetEnvironmentVariable("VOICETRACE_SKIP_SPACE_CHECK"), "1", StringComparison.Ordinal))
            {
                if (log != null) log("已按测试环境变量 VOICETRACE_SKIP_SPACE_CHECK=1 跳过磁盘空间预检");
                return;
            }
            long required = (long)(requiredGb * 1024.0 * 1024.0 * 1024.0);
            long free = GetFreeBytes(targetDir);
            if (free < 0 || free >= required) return;
            if (log != null) log(stage + "：磁盘可用空间 " + (free / 1073741824.0).ToString("0.0", CultureInfo.InvariantCulture) + " GB，低于建议的 " + requiredGb.ToString("0.#", CultureInfo.InvariantCulture) + " GB，正在自动清理可安全删除的缓存…");
            if (progress != null) progress("磁盘空间偏低，正在自动清理缓存与临时文件…");
            CleanupForDiskSpace(targetDir, log);
            free = GetFreeBytes(targetDir);
            if (free < 0 || free >= required) return;
            string msg = "磁盘空间不足：" + stage + "需要至少约 " + requiredGb.ToString("0.#", CultureInfo.InvariantCulture) + " GB 可用空间，当前仅剩 "
                + (free / 1073741824.0).ToString("0.0", CultureInfo.InvariantCulture) + " GB。请清理磁盘或更换到空间充足的目录后重新运行，已下载内容会自动保留并续传。";
            if (log != null) log("!! " + msg);
            throw new Exception(msg);
        }

        // ---------------- 安装后自检辅助 ----------------

        // v1.38：不仅检查 3.12，还必须确认是 64 位且自带 venv / ensurepip（32 位 Python 无法安装 PyTorch）
        private static bool IsPython312(string exe)
        {
            if (String.IsNullOrEmpty(exe) || !File.Exists(exe)) return false;
            string probe = "-c \"import sys, struct, venv, ensurepip; assert sys.version_info[:2] == (3, 12) and struct.calcsize('P') == 8; print('VT_PY312_OK')\"";
            string outp = HardwareDetector.RunCapture(exe, probe, 8000);
            return outp != null && outp.IndexOf("VT_PY312_OK", StringComparison.Ordinal) >= 0;
        }

        public static string FindPython312Exe()
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            string[] known = new string[]
            {
                Path.Combine(local, @"Programs\Python\Python312\python.exe"),
                Path.Combine(pf, @"Python312\python.exe")
            };
            foreach (string p in known) if (IsPython312(p)) return p;

            // 注册表安装路径（有些 Python 安装没有加入 PATH）
            foreach (RegistryHive hive in new RegistryHive[] { RegistryHive.CurrentUser, RegistryHive.LocalMachine })
            {
                foreach (RegistryView view in new RegistryView[] { RegistryView.Registry64, RegistryView.Registry32 })
                {
                    try
                    {
                        using (RegistryKey bs = RegistryKey.OpenBaseKey(hive, view))
                        using (RegistryKey k = bs.OpenSubKey(@"SOFTWARE\Python\PythonCore\3.12\InstallPath"))
                        {
                            if (k == null) continue;
                            string dir = Convert.ToString(k.GetValue("ExecutablePath") ?? k.GetValue("") ?? "");
                            if (dir.Length == 0) continue;
                            string p = Directory.Exists(dir) ? Path.Combine(dir, "python.exe") : dir;
                            if (IsPython312(p)) return p;
                        }
                    }
                    catch { }
                }
            }

            try
            {
                string outp = HardwareDetector.RunCapture("py.exe", "-3.12 -c \"import sys;print(sys.executable)\"", 5000);
                foreach (string line in (outp ?? "").Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    string p = line.Trim().Trim('"');
                    if (p.EndsWith("python.exe", StringComparison.OrdinalIgnoreCase) && IsPython312(p)) return p;
                }
            }
            catch { }
            try
            {
                string outp = HardwareDetector.RunCapture("python.exe", "-c \"import sys;print(sys.executable)\"", 5000);
                foreach (string line in (outp ?? "").Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    string p = line.Trim().Trim('"');
                    if (p.EndsWith("python.exe", StringComparison.OrdinalIgnoreCase) && IsPython312(p)) return p;
                }
            }
            catch { }
            return "";
        }

        public static bool VerifyVenvPython(string venvPy, out string detail)
        {
            detail = "";
            if (!File.Exists(venvPy)) { detail = "未找到 " + venvPy; return false; }
            string probe = "-c \"import sys, struct; assert sys.version_info[:2] == (3, 12); assert struct.calcsize('P') == 8; print('VT_VENV_OK:' + sys.prefix)\"";
            string outp = HardwareDetector.RunCapture(venvPy, probe, 10000);
            if (outp == null) outp = "";
            string prefix = "";
            foreach (string line in outp.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
            {
                int pos = line.IndexOf("VT_VENV_OK:", StringComparison.Ordinal);
                if (pos >= 0)
                {
                    prefix = line.Substring(pos + "VT_VENV_OK:".Length).Trim();
                    break;
                }
            }
            if (prefix.Length == 0)
            {
                detail = "虚拟环境损坏、Python 版本/位数异常或已随旧目录移动：" + TrimLog(outp, 200);
                return false;
            }
            string expectedDir = Path.GetDirectoryName(Path.GetDirectoryName(venvPy));
            try
            {
                string got = Path.GetFullPath(prefix).TrimEnd(Path.DirectorySeparatorChar);
                string exp = Path.GetFullPath(expectedDir).TrimEnd(Path.DirectorySeparatorChar);
                if (!String.Equals(got, exp, StringComparison.OrdinalIgnoreCase))
                {
                    detail = "虚拟环境指向的路径不一致：" + got + " ≠ " + exp;
                    return false;
                }
            }
            catch { }
            detail = "Python 3.12（64 位）虚拟环境可用";
            return true;
        }

        public static bool VerifyFfmpeg(string ffmpegExe, out string detail)
        {
            detail = "";
            if (!File.Exists(ffmpegExe)) { detail = "未找到 " + ffmpegExe; return false; }
            string outp = HardwareDetector.RunCapture(ffmpegExe, "-version", 5000);
            string first = "";
            if (!String.IsNullOrEmpty(outp))
            {
                string[] lines = outp.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
                if (lines.Length > 0) first = lines[0].Trim();
            }
            if (first.IndexOf("ffmpeg version", StringComparison.OrdinalIgnoreCase) < 0)
            {
                detail = "FFmpeg 无法正常运行：" + first;
                return false;
            }
            detail = "FFmpeg 已就绪（" + (first.Length > 70 ? first.Substring(0, 70) : first) + "）";
            return true;
        }

        public static bool VerifyVenvImports(string venvPy, string targetDir, out string detail, out bool cudaAvailable, out string gpuNote)
        {
            return VerifyVenvImports(venvPy, targetDir, "full", out detail, out cudaAvailable, out gpuNote);
        }

        // v1.40：极速轻量版使用更小的依赖集（含按需歌曲复核 demucs/scipy），不要求 librosa / torchcrepe / cv2 / mediapipe
        public static bool VerifyVenvImports(string venvPy, string targetDir, string profile, out string detail, out bool cudaAvailable, out string gpuNote)
        {
            detail = "";
            cudaAvailable = false;
            gpuNote = "";
            if (!File.Exists(venvPy)) { detail = "未找到 " + venvPy; return false; }
            bool lite = string.Equals(profile, "lite", StringComparison.OrdinalIgnoreCase);
            string code = lite
                ? "import torch, torchaudio, transformers, huggingface_hub, safetensors, fastapi, uvicorn, soundfile, imageio_ffmpeg, websockets, numpy, requests, demucs, scipy; print('DEPS_OK torch=' + torch.__version__ + ' cuda=' + str(torch.cuda.is_available()))"
                : "import torch, torchvision, torchaudio, transformers, fastapi, uvicorn, librosa, soundfile, demucs, torchcrepe, timm, sentence_transformers, imageio_ffmpeg, cv2, numpy, scipy, PIL; "
                  + "print('DEPS_OK torch=' + torch.__version__ + ' cuda=' + str(torch.cuda.is_available()))";
            string outp = HardwareDetector.RunCapture(venvPy, "-c \"" + code + "\"", 120000);
            if (outp == null) outp = "";
            if (outp.IndexOf("DEPS_OK", StringComparison.Ordinal) >= 0)
            {
                foreach (string line in outp.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    if (line.IndexOf("DEPS_OK", StringComparison.Ordinal) >= 0)
                    {
                        detail = line.Trim();
                        cudaAvailable = detail.IndexOf("cuda=True", StringComparison.OrdinalIgnoreCase) >= 0;
                        break;
                    }
                }
                if (lite) gpuNote = "极速轻量版默认使用 CPU 版 PyTorch（安装体积最小）：实时码表为毫秒级，上传报告首次加载模型约 10–30 秒；可在界面顶部「计算」切换 NVIDIA 显卡加速，上传歌曲/双模型分歧较大时按需追加 Demucs 人声分离 + SOFIA 复核";
                else if (cudaAvailable) gpuNote = "PyTorch CUDA 可用";
                else gpuNote = "PyTorch CUDA 不可用：将以 CPU 方式运行（较慢）；如本机有 NVIDIA 显卡，请检查驱动或在「算力设置」连接远程 GPU 节点";
                return true;
            }
            detail = "Python 依赖自检失败：" + TrimLog(outp, 600);
            return false;
        }

        private static string TrimLog(string s, int max)
        {
            if (String.IsNullOrEmpty(s)) return "";
            s = s.Replace("\r", " ").Replace("\n", " ").Trim();
            if (s.Length <= max) return s;
            return "…" + s.Substring(s.Length - max);
        }
    }

    /// <summary>v1.38：把安装器最终错误翻译为普通用户可执行的下一步建议。</summary>
    internal static class RecoveryAdvice
    {
        private static bool Has(string text, string word)
        {
            return !String.IsNullOrEmpty(text) && text.IndexOf(word, StringComparison.OrdinalIgnoreCase) >= 0;
        }

        public static string ForMessage(string message)
        {
            string m = message ?? "";
            if (Has(m, "磁盘空间不足") || Has(m, "not enough space") || Has(m, "No space left") || Has(m, "ENOSPC") || Has(m, "空间不足"))
                return "请清理安装盘空间（或把安装目录换到空间充足的盘，如 D:\\VoiceTrace）后点击「重试」；已下载内容不会重复下载。";
            if (Has(m, "拒绝访问") || Has(m, "Access denied") || Has(m, "UnauthorizedAccess") || Has(m, "没有权限") || Has(m, "权限"))
                return "请关闭占用程序后重试；若仍失败，改装有写入权限的目录（如 D:\\VoiceTrace），或右键安装器选择「以管理员身份运行」。";
            if (Has(m, "正在使用") || Has(m, "being used") || Has(m, "另一个程序") || Has(m, "被占用") || Has(m, "无法写入"))
                return "请确认已关闭声鉴启动窗口，然后点击「重试」；安装器会自动停止旧版进程并覆盖文件。";
            if (Has(m, "需要 64 位") || Has(m, "需要 Windows 10") || Has(m, "PowerShell") || Has(m, "系统目录") || Has(m, "不能直接安装到磁盘根目录"))
                return "当前系统或目录不满足要求，请按提示升级系统、修复 Windows PowerShell，或更换为 D:\\VoiceTrace 这类普通目录后重试。";
            if (Has(m, "路径过长") || Has(m, "文件名或扩展名太长") || Has(m, "PathTooLong") || Has(m, "MAX_PATH"))
                return "安装目录路径过长；请把软件安装到较短的路径（例如 D:\\VoiceTrace）后重新运行，避免深层子目录超过 Windows 路径长度限制。";
            if (Has(m, "DLL") || Has(m, "vc_redist") || Has(m, "VCRUNTIME") || Has(m, "MSVCP") || Has(m, "运行库"))
                return "请先手动安装 Microsoft Visual C++ 2015–2022 x64 运行库（https://aka.ms/vs/17/release/vc_redist.x64.exe），重启电脑后点击「重试」。";
            if (Has(m, "SHA-256") || Has(m, "不是有效的 ZIP") || Has(m, "结构不完整") || Has(m, "安装包") || Has(m, "解压") || Has(m, "压缩包"))
                return "安装包可能下载不完整或被杀毒软件拦截；点击「重试」会自动清理并重新下载。若反复出现，请检查杀毒软件隔离区。";
            if (Has(m, "下载失败") || Has(m, "所有下载源") || Has(m, "所有镜像") || Has(m, "超时") || Has(m, "Timed out") || Has(m, "SSL") || Has(m, "TLS") || Has(m, "连接") || Has(m, "HTTP "))
                return "网络或下载源暂时不可用；请检查网络、关闭失效的代理/VPN 后点击「重试」，已下载分块会自动续传。";
            if (Has(m, "模型") || Has(m, "缺少文件") || Has(m, "缺失"))
                return "点击「重试」会自动补齐缺失文件并续传未完成的模型下载；请保证安装盘空间和网络正常。";
            if (Has(m, "未找到 Python") || Has(m, "Python 3.12 安装") || Has(m, "自动安装 Python"))
                return "请检查网络、磁盘空间和杀毒软件后点击「重试」；若仍失败，手动安装 64 位 Python 3.12（勾选 Add python.exe to PATH）后重试。";
            if (Has(m, "依赖") || Has(m, "虚拟环境") || Has(m, ".venv") || Has(m, "Python"))
                return "点击「重试」会自动重建损坏的虚拟环境或重新安装依赖；若多次失败请点「日志」查看最后几行，检查网络与杀毒软件拦截。";
            if (Has(m, "FFmpeg") || Has(m, "ffmpeg"))
                return "点击「重试」会自动删除损坏的 FFmpeg 并重新准备；若仍失败请检查杀毒软件是否拦截了 ffmpeg.exe。";
            if (Has(m, "快捷方式"))
                return "快捷方式创建失败不影响软件本身；可点击「立即启动」，或以后直接双击安装目录中的 声鉴VoiceTrace.exe。";
            return "安装器已自动处理并重试过；请点「日志」查看最后几行定位原因，修正后点击「重试」，已完成的内容不会重复下载。";
        }
    }
}