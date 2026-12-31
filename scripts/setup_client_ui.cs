// 声鉴 VoiceTrace 轻量 EXE 客户端安装器 —— WinForms 界面
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.IO;
using System.Linq;
using System.Media;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Timer = System.Windows.Forms.Timer;

namespace VoiceTraceSetup
{
    internal static class UiTheme
    {
        public static readonly Color Bg = Color.FromArgb(7, 11, 17);
        public static readonly Color Panel = Color.FromArgb(12, 22, 34);
        public static readonly Color PanelHover = Color.FromArgb(16, 30, 46);
        public static readonly Color Input = Color.FromArgb(8, 15, 24);
        public static readonly Color Border = Color.FromArgb(28, 47, 66);
        public static readonly Color Text = Color.FromArgb(233, 241, 249);
        public static readonly Color Sub = Color.FromArgb(166, 184, 204);
        public static readonly Color Muted = Color.FromArgb(116, 136, 158);
        public static readonly Color Cyan = Color.FromArgb(61, 219, 201);
        public static readonly Color Blue = Color.FromArgb(77, 148, 255);
        public static readonly Color Green = Color.FromArgb(46, 230, 168);
        public static readonly Color Amber = Color.FromArgb(246, 183, 86);
        public static readonly Color Coral = Color.FromArgb(255, 107, 107);

        public static Font Font(float size, FontStyle style)
        {
            try { return new Font("Microsoft YaHei UI", size, style, GraphicsUnit.Point); }
            catch { return new Font("Microsoft YaHei", size, style, GraphicsUnit.Point); }
        }

        public static GraphicsPath RoundedPath(Rectangle r, int radius)
        {
            GraphicsPath p = new GraphicsPath();
            if (r.Width <= 0 || r.Height <= 0) return p;
            int d = Math.Min(radius * 2, Math.Min(r.Width, r.Height));
            if (d <= 1) { p.AddRectangle(r); return p; }
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }
    }

    internal sealed class RoundedPanel : Panel
    {
        public int Radius = 12;

        public RoundedPanel()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            BackColor = UiTheme.Panel;
        }

        protected override void OnResize(EventArgs eventargs)
        {
            base.OnResize(eventargs);
            UpdateRegion();
        }

        private void UpdateRegion()
        {
            if (Width <= 0 || Height <= 0) return;
            try
            {
                using (GraphicsPath p = UiTheme.RoundedPath(new Rectangle(0, 0, Width, Height), Radius))
                {
                    Region old = Region;
                    Region = new Region(p);
                    if (old != null) old.Dispose();
                }
            }
            catch { }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using (GraphicsPath p = UiTheme.RoundedPath(new Rectangle(0, 0, Width - 1, Height - 1), Radius))
            using (Pen pen = new Pen(Color.FromArgb(28, 47, 66), 1f))
                e.Graphics.DrawPath(pen, p);
        }
    }

    internal sealed class ProgressBarEx : Control
    {
        private int _value;
        public int Value
        {
            get { return _value; }
            set
            {
                int v = Math.Max(0, Math.Min(100, value));
                if (v == _value) return;
                _value = v;
                Invalidate();
            }
        }

        public ProgressBarEx()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            Height = 10;
            TabStop = false;
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle r = new Rectangle(0, 0, Math.Max(1, Width - 1), Math.Max(1, Height - 1));
            using (GraphicsPath bg = UiTheme.RoundedPath(r, Height / 2))
            {
                using (SolidBrush b = new SolidBrush(Color.FromArgb(18, 36, 52)))
                    g.FillPath(b, bg);
                if (_value > 0)
                {
                    int w = Math.Max(Height, (int)Math.Round((Width - 1) * (_value / 100.0)));
                    Rectangle fgRect = new Rectangle(0, 0, Math.Min(Width - 1, w), Height - 1);
                    Region oldClip = g.Clip;
                    g.SetClip(bg);
                    using (LinearGradientBrush lb = new LinearGradientBrush(new Rectangle(0, 0, Math.Max(2, Width), Height), Color.FromArgb(61, 219, 201), Color.FromArgb(42, 157, 244), 0f))
                        g.FillRectangle(lb, fgRect);
                    g.Clip = oldClip;
                }
                using (Pen p = new Pen(Color.FromArgb(32, 57, 78), 1f))
                    g.DrawPath(p, bg);
            }
        }
    }

    internal sealed class StepRow : Control
    {
        private static readonly Font TitleFont = UiTheme.Font(9F, FontStyle.Regular);
        private static readonly Font TitleBoldFont = UiTheme.Font(9F, FontStyle.Bold);
        private static readonly Font SmallFont = UiTheme.Font(7.5F, FontStyle.Regular);
        private static readonly Font SmallRightFont = UiTheme.Font(8F, FontStyle.Regular);
        private InstallStep _step;
        public int RowIndex = 1;

        public StepRow()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            BackColor = UiTheme.Panel;
            Height = 28;
        }

        public void Apply(InstallStep step)
        {
            _step = step;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(UiTheme.Panel);
            if (_step == null) return;
            StepStatus st = _step.Status;
            Color titleColor = UiTheme.Sub;
            string right = "等待";
            Color rightColor = UiTheme.Muted;
            if (st == StepStatus.Running)
            {
                using (SolidBrush b = new SolidBrush(Color.FromArgb(14, 34, 49)))
                    g.FillRectangle(b, 0, 0, Width, Height);
                using (SolidBrush b = new SolidBrush(UiTheme.Cyan))
                    g.FillRectangle(b, 0, 3, 3, Height - 7);
                titleColor = Color.White;
                double f = _step.HasExplicitFraction ? _step.Fraction : Math.Min(0.94, 0.04 + 0.90 * (1.0 - Math.Exp(-Math.Max(0, (DateTime.Now - _step.StartedAt).TotalSeconds) / 70.0)));
                right = "进行中 " + (int)Math.Round(f * 100) + "%";
                rightColor = UiTheme.Cyan;
            }
            else if (st == StepStatus.Done)
            {
                titleColor = Color.FromArgb(214, 228, 242);
                right = "完成";
                rightColor = UiTheme.Green;
            }
            else if (st == StepStatus.Skipped)
            {
                titleColor = Color.FromArgb(122, 142, 163);
                right = "跳过";
                rightColor = UiTheme.Muted;
            }
            else if (st == StepStatus.Error)
            {
                using (SolidBrush b = new SolidBrush(Color.FromArgb(42, 20, 27)))
                    g.FillRectangle(b, 0, 0, Width, Height);
                titleColor = Color.FromArgb(255, 205, 210);
                right = "失败";
                rightColor = UiTheme.Coral;
            }

            g.SmoothingMode = SmoothingMode.AntiAlias;
            int cx = 15, cy = Height / 2, r = 7;
            Rectangle circle = new Rectangle(cx - r, cy - r, r * 2, r * 2);
            if (st == StepStatus.Pending)
            {
                using (Pen p = new Pen(Color.FromArgb(62, 86, 108), 1.4f)) g.DrawEllipse(p, circle);
                using (Font nf = UiTheme.Font(7F, FontStyle.Regular))
                    TextRenderer.DrawText(g, RowIndex.ToString(), nf, circle, Color.FromArgb(120, 140, 160),
                        TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
            }
            else if (st == StepStatus.Running)
            {
                using (Pen p = new Pen(UiTheme.Cyan, 1.8f)) g.DrawEllipse(p, circle);
                using (SolidBrush b = new SolidBrush(UiTheme.Cyan))
                    g.FillEllipse(b, cx - 3, cy - 3, 6, 6);
            }
            else if (st == StepStatus.Done)
            {
                using (SolidBrush b = new SolidBrush(Color.FromArgb(26, 86, 72)))
                    g.FillEllipse(b, circle);
                using (Pen p = new Pen(UiTheme.Green, 1.7f))
                {
                    p.StartCap = LineCap.Round; p.EndCap = LineCap.Round;
                    g.DrawLines(p, new Point[] { new Point(cx - 3, cy), new Point(cx - 1, cy + 2), new Point(cx + 4, cy - 3) });
                }
            }
            else if (st == StepStatus.Skipped)
            {
                using (Pen p = new Pen(Color.FromArgb(92, 112, 132), 1.4f)) g.DrawEllipse(p, circle);
                using (Pen p = new Pen(Color.FromArgb(120, 140, 160), 1.6f)) g.DrawLine(p, cx - 3, cy, cx + 3, cy);
            }
            else
            {
                using (SolidBrush b = new SolidBrush(Color.FromArgb(96, 36, 42)))
                    g.FillEllipse(b, circle);
                using (Pen p = new Pen(UiTheme.Coral, 1.7f))
                {
                    g.DrawLine(p, cx - 3, cy - 3, cx + 3, cy + 3);
                    g.DrawLine(p, cx + 3, cy - 3, cx - 3, cy + 3);
                }
            }

            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            Rectangle titleRect = new Rectangle(32, 2, Math.Max(60, Width - 32 - 82), 15);
            TextRenderer.DrawText(g, _step.Title, st == StepStatus.Running ? TitleBoldFont : TitleFont, titleRect, titleColor,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);

            string sub = String.IsNullOrEmpty(_step.Detail) ? _step.Hint : _step.Detail;
            if (!String.IsNullOrEmpty(_step.Hint) && String.IsNullOrEmpty(_step.Detail) && st != StepStatus.Pending) sub = _step.Hint;
            if (st == StepStatus.Pending) sub = _step.Hint;
            Rectangle subRect = new Rectangle(32, 16, Math.Max(60, Width - 32 - 82), 13);
            Color subColor = st == StepStatus.Error ? Color.FromArgb(238, 150, 158) : (st == StepStatus.Running ? Color.FromArgb(154, 190, 208) : UiTheme.Muted);
            TextRenderer.DrawText(g, sub ?? "", SmallFont, subRect, subColor,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);

            Rectangle rightRect = new Rectangle(Width - 80, 0, 74, Height);
            TextRenderer.DrawText(g, right, SmallRightFont, rightRect, rightColor,
                TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
        }
    }

    internal sealed class LogForm : Form
    {
        private readonly Func<string> _getter;
        private readonly TextBox _txt;
        private readonly Timer _timer;
        private string _last = null;

        public LogForm(Func<string> getter, Icon icon)
        {
            _getter = getter;
            Text = "声鉴 VoiceTrace · 安装日志";
            ClientSize = new Size(880, 540);
            StartPosition = FormStartPosition.CenterParent;
            BackColor = UiTheme.Bg;
            ForeColor = UiTheme.Text;
            Font = UiTheme.Font(9F, FontStyle.Regular);
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96F, 96F);
            try { if (icon != null) Icon = icon; } catch { }

            Label title = new Label();
            title.Text = "安装详细日志（实时刷新，可用于排查下载或依赖问题）";
            title.Font = UiTheme.Font(9F, FontStyle.Regular);
            title.ForeColor = UiTheme.Sub;
            title.Bounds = new Rectangle(14, 10, 820, 22);

            _txt = new TextBox();
            _txt.Multiline = true;
            _txt.ReadOnly = true;
            _txt.ScrollBars = ScrollBars.Both;
            _txt.WordWrap = false;
            _txt.BackColor = Color.FromArgb(5, 10, 16);
            _txt.ForeColor = Color.FromArgb(200, 216, 230);
            _txt.BorderStyle = BorderStyle.FixedSingle;
            _txt.Font = new Font("Consolas", 9F, FontStyle.Regular, GraphicsUnit.Point);
            _txt.Bounds = new Rectangle(14, 38, 852, 448);

            Button btnCopy = new Button();
            btnCopy.Text = "复制全部日志";
            btnCopy.Bounds = new Rectangle(14, 496, 124, 32);
            btnCopy.FlatStyle = FlatStyle.Flat;
            btnCopy.FlatAppearance.BorderSize = 1;
            btnCopy.FlatAppearance.BorderColor = UiTheme.Border;
            btnCopy.BackColor = UiTheme.Panel;
            btnCopy.ForeColor = UiTheme.Sub;
            btnCopy.Cursor = Cursors.Hand;
            btnCopy.Click += delegate
            {
                try { Clipboard.SetText(_txt.Text ?? ""); } catch { }
            };

            Button btnClose = new Button();
            btnClose.Text = "关闭";
            btnClose.Bounds = new Rectangle(778, 496, 88, 32);
            btnClose.FlatStyle = FlatStyle.Flat;
            btnClose.FlatAppearance.BorderSize = 0;
            btnClose.BackColor = UiTheme.Cyan;
            btnClose.ForeColor = Color.FromArgb(3, 30, 34);
            btnClose.Font = UiTheme.Font(9F, FontStyle.Bold);
            btnClose.Cursor = Cursors.Hand;
            btnClose.Click += delegate { Close(); };

            Controls.Add(title);
            Controls.Add(_txt);
            Controls.Add(btnCopy);
            Controls.Add(btnClose);

            _timer = new Timer();
            _timer.Interval = 450;
            _timer.Tick += delegate { RefreshText(); };
            Shown += delegate { RefreshText(); _timer.Start(); };
            FormClosed += delegate { _timer.Stop(); };
        }

        private void RefreshText()
        {
            try
            {
                string text = _getter != null ? _getter() : "";
                if (text == _last) return;
                _last = text;
                _txt.Text = text ?? "";
                _txt.SelectionStart = _txt.TextLength;
                _txt.ScrollToCaret();
            }
            catch { }
        }
    }

    internal sealed class SetupForm : Form
    {
        private readonly SetupOptions _opt;
        private readonly string _installerExe;
        private HardwareInfo _hw;
        private InstallerEngine _engine;
        private int _previewCount;
        private Thread _worker;
        private Timer _uiTimer;
        private Timer _autoStartTimer;
        private Timer _autoExitTimer;
        private LogForm _logForm;
        private bool _detectionDone;
        private bool _applyingPlan;
        private bool _installing;
        private bool _finished;
        private bool _autoStarted;
        private bool _dirOk;
        private string _lastTarget = "";
        private bool _launched;
        private Icon _appIcon;

        private Label _lblHwStatus;
        private Label[] _hwValues = new Label[4];
        private TextBox _txtDir;
        private Button _btnBrowse;
        private Label _lblDirNote;
        private ComboBox _cmbProfile;
        private Label _lblPlanDesc;
        private Label _lblPlanEst;
        private CheckBox _chkShortcut;
        private CheckBox _chkLaunch;
        private Panel _stepsHost;
        private ProgressBarEx _bar;
        private Label _lblPct;
        private Label _lblClipSub;
        private Label _lblBottom;
        private Button _btnLog;
        private Button _btnCancel;
        private Button _btnPrimary;
        private readonly List<StepRow> _rows = new List<StepRow>();
        private NotifyIcon _tray;

        public int ExitCode = 0;

        public SetupForm(SetupOptions opt, string installerExe)
        {
            _opt = opt;
            _installerExe = installerExe;
            Text = "声鉴 VoiceTrace 安装客户端 v" + Program.AppVersion;
            ClientSize = new Size(960, 684);
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            BackColor = UiTheme.Bg;
            ForeColor = UiTheme.Text;
            Font = UiTheme.Font(9F, FontStyle.Regular);
            AutoScaleMode = AutoScaleMode.Dpi;
            AutoScaleDimensions = new SizeF(96F, 96F);
            try
            {
                _appIcon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                if (_appIcon != null) Icon = _appIcon;
            }
            catch { }

            BuildUi();
            BuildTray();

            _uiTimer = new Timer();
            _uiTimer.Interval = 150;
            _uiTimer.Tick += delegate { OnUiTick(); };

            _autoStartTimer = new Timer();
            _autoStartTimer.Interval = 450;
            _autoStartTimer.Tick += delegate { _autoStartTimer.Stop(); if (!_installing) StartInstall(); };

            _autoExitTimer = new Timer();
            _autoExitTimer.Interval = 2400;
            _autoExitTimer.Tick += delegate { _autoExitTimer.Stop(); Close(); };

            Shown += delegate { BeginDetection(); };
            FormClosing += OnFormClosing;
        }

        private void BuildTray()
        {
            try
            {
                _tray = new NotifyIcon();
                _tray.Icon = _appIcon != null ? _appIcon : SystemIcons.Application;
                _tray.Text = "声鉴 VoiceTrace 安装客户端";
                _tray.Visible = true;
                _tray.DoubleClick += delegate
                {
                    Ui(delegate
                    {
                        try { Show(); if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal; Activate(); } catch { }
                    });
                };
            }
            catch { _tray = null; }
        }

        private static string ClipNotifyText(string s, int max)
        {
            if (String.IsNullOrEmpty(s)) return "";
            s = s.Replace("\r", " ").Replace("\n", " ").Trim();
            if (s.Length <= max) return s;
            return s.Substring(0, max - 1) + "…";
        }

        private void Notify(string title, string text, ToolTipIcon icon, bool sound)
        {
            try
            {
                if (_tray != null)
                {
                    _tray.BalloonTipTitle = ClipNotifyText(title, 60);
                    _tray.BalloonTipText = ClipNotifyText(text, 240);
                    _tray.BalloonTipIcon = icon;
                    _tray.ShowBalloonTip(7000);
                }
                if (sound)
                {
                    if (icon == ToolTipIcon.Error) SystemSounds.Hand.Play();
                    else if (icon == ToolTipIcon.Warning) SystemSounds.Exclamation.Play();
                    else SystemSounds.Asterisk.Play();
                }
            }
            catch { }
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

        // ---------------- 界面构建 ----------------

        private void BuildUi()
        {
            Panel header = new Panel();
            header.Bounds = new Rectangle(0, 0, 960, 84);
            header.Paint += delegate(object s, PaintEventArgs e)
            {
                Graphics g = e.Graphics;
                Rectangle r = new Rectangle(0, 0, 960, 84);
                using (LinearGradientBrush bg = new LinearGradientBrush(new Rectangle(0, 0, 961, 84), Color.FromArgb(12, 36, 48), Color.FromArgb(7, 11, 17), 0f))
                    g.FillRectangle(bg, r);
                using (LinearGradientBrush glow = new LinearGradientBrush(new Rectangle(0, 0, 420, 84), Color.FromArgb(52, 61, 219, 201), Color.FromArgb(0, 61, 219, 201), 0f))
                    g.FillRectangle(glow, new Rectangle(0, 0, 420, 84));
                using (Pen p = new Pen(Color.FromArgb(32, 74, 96), 1f))
                    g.DrawLine(p, 0, 83, 960, 83);
            };
            Controls.Add(header);

            PictureBox logo = new PictureBox();
            logo.Bounds = new Rectangle(20, 17, 50, 50);
            logo.BackColor = Color.Transparent;
            logo.SizeMode = PictureBoxSizeMode.CenterImage;
            try
            {
                if (_appIcon != null)
                {
                    using (Icon sized = new Icon(_appIcon, 48, 48))
                        logo.Image = sized.ToBitmap();
                }
            }
            catch { }
            header.Controls.Add(logo);

            Label title = new Label();
            title.Text = "声鉴 VoiceTrace";
            title.Font = UiTheme.Font(20F, FontStyle.Bold);
            title.ForeColor = Color.White;
            title.BackColor = Color.Transparent;
            title.Bounds = new Rectangle(82, 13, 300, 38);
            header.Controls.Add(title);

            Label sub = new Label();
            sub.Text = "AI 假唱 · 修音 · 画面 AI 取证  |  轻量客户端 · 自动检测硬件 · 安装后同一 exe 即启动入口";
            sub.Font = UiTheme.Font(9F, FontStyle.Regular);
            sub.ForeColor = UiTheme.Cyan;
            sub.BackColor = Color.Transparent;
            sub.Bounds = new Rectangle(84, 50, 600, 22);
            header.Controls.Add(sub);

            Label ver = new Label();
            ver.Text = "v" + Program.AppVersion + "  ·  Windows 10/11 64 位";
            ver.Font = UiTheme.Font(8.5F, FontStyle.Regular);
            ver.ForeColor = UiTheme.Sub;
            ver.BackColor = Color.Transparent;
            ver.TextAlign = ContentAlignment.MiddleRight;
            ver.Bounds = new Rectangle(690, 28, 250, 24);
            header.Controls.Add(ver);

            // 本机配置卡片
            RoundedPanel cardHw = new RoundedPanel();
            cardHw.Bounds = new Rectangle(20, 96, 438, 178);
            Controls.Add(cardHw);
            cardHw.Controls.Add(MakeCardTitle("本机配置", 14, 10, 180));
            _lblHwStatus = new Label();
            _lblHwStatus.Text = "正在检测硬件…";
            _lblHwStatus.Font = UiTheme.Font(8.3F, FontStyle.Regular);
            _lblHwStatus.ForeColor = UiTheme.Cyan;
            _lblHwStatus.BackColor = Color.Transparent;
            _lblHwStatus.TextAlign = ContentAlignment.MiddleRight;
            _lblHwStatus.Bounds = new Rectangle(250, 11, 172, 20);
            cardHw.Controls.Add(_lblHwStatus);

            string[] names = new string[] { "处理器", "内存", "显卡", "磁盘" };
            string[] defaults = new string[] { "检测中…", "检测中…", "检测中…", "检测中…" };
            for (int i = 0; i < 4; i++)
            {
                int y = 38 + i * 31;
                Label ln = new Label();
                ln.Text = names[i];
                ln.Font = UiTheme.Font(8.5F, FontStyle.Regular);
                ln.ForeColor = UiTheme.Muted;
                ln.BackColor = Color.Transparent;
                ln.Bounds = new Rectangle(14, y, 60, 24);
                ln.TextAlign = ContentAlignment.MiddleLeft;
                cardHw.Controls.Add(ln);

                Label lv = new Label();
                lv.Text = defaults[i];
                lv.Font = UiTheme.Font(8.6F, FontStyle.Regular);
                lv.ForeColor = UiTheme.Text;
                lv.BackColor = Color.Transparent;
                lv.Bounds = new Rectangle(76, y, 348, 24);
                lv.TextAlign = ContentAlignment.MiddleLeft;
                lv.AutoEllipsis = true;
                cardHw.Controls.Add(lv);
                _hwValues[i] = lv;
            }

            // 安装位置卡片
            RoundedPanel cardDir = new RoundedPanel();
            cardDir.Bounds = new Rectangle(20, 284, 438, 98);
            Controls.Add(cardDir);
            cardDir.Controls.Add(MakeCardTitle("安装位置", 14, 8, 180));
            Label dirTip = new Label();
            dirTip.Text = "可自定义文件夹";
            dirTip.Font = UiTheme.Font(8F, FontStyle.Regular);
            dirTip.ForeColor = UiTheme.Muted;
            dirTip.BackColor = Color.Transparent;
            dirTip.TextAlign = ContentAlignment.MiddleRight;
            dirTip.Bounds = new Rectangle(300, 9, 122, 20);
            cardDir.Controls.Add(dirTip);

            _txtDir = new TextBox();
            _txtDir.Bounds = new Rectangle(14, 33, 322, 27);
            _txtDir.BorderStyle = BorderStyle.FixedSingle;
            _txtDir.BackColor = UiTheme.Input;
            _txtDir.ForeColor = UiTheme.Text;
            _txtDir.Font = UiTheme.Font(9.5F, FontStyle.Regular);
            _txtDir.TextChanged += delegate
            {
                if (_applyingPlan) return;
                UpdateFolderState();
                if (!_installing && !_finished) RebuildPreviewSteps();
            };
            cardDir.Controls.Add(_txtDir);

            _btnBrowse = MakeGhostButton("浏览…", 342, 32, 82, 28);
            _btnBrowse.Click += delegate { BrowseFolder(); };
            cardDir.Controls.Add(_btnBrowse);

            _lblDirNote = new Label();
            _lblDirNote.Text = "正在检查磁盘空间…";
            _lblDirNote.Font = UiTheme.Font(8F, FontStyle.Regular);
            _lblDirNote.ForeColor = UiTheme.Sub;
            _lblDirNote.BackColor = Color.Transparent;
            _lblDirNote.Bounds = new Rectangle(14, 66, 410, 20);
            _lblDirNote.AutoEllipsis = true;
            cardDir.Controls.Add(_lblDirNote);

            // 安装方案卡片
            RoundedPanel cardPlan = new RoundedPanel();
            cardPlan.Bounds = new Rectangle(20, 392, 438, 128);
            Controls.Add(cardPlan);
            cardPlan.Controls.Add(MakeCardTitle("安装方案（已按本机配置自动推荐）", 14, 8, 400));

            _cmbProfile = new ComboBox();
            _cmbProfile.Bounds = new Rectangle(14, 33, 410, 26);
            _cmbProfile.DropDownStyle = ComboBoxStyle.DropDownList;
            _cmbProfile.FlatStyle = FlatStyle.Flat;
            _cmbProfile.BackColor = UiTheme.Input;
            _cmbProfile.ForeColor = UiTheme.Text;
            _cmbProfile.Font = UiTheme.Font(9F, FontStyle.Regular);
            _cmbProfile.Items.Add("完整本地版（全部能力，推荐 12 GB+ 显存）");
            _cmbProfile.Items.Add("本地音频优先版（跳过画面 AI 模型，推荐 8 GB+ 显存或远程算力）");
            _cmbProfile.Items.Add("极速轻量版（仅实时声音码表 + 音频文件报告，约 8 GB，CPU 可用）");
            _cmbProfile.SelectedIndexChanged += delegate
            {
                if (_applyingPlan) return;
                UpdatePlanText();
                UpdateFolderState();
                if (!_installing && !_finished) RebuildPreviewSteps();
            };
            cardPlan.Controls.Add(_cmbProfile);

            _lblPlanDesc = new Label();
            _lblPlanDesc.Font = UiTheme.Font(8.1F, FontStyle.Regular);
            _lblPlanDesc.ForeColor = UiTheme.Sub;
            _lblPlanDesc.BackColor = Color.Transparent;
            _lblPlanDesc.Bounds = new Rectangle(14, 62, 410, 36);
            cardPlan.Controls.Add(_lblPlanDesc);

            _lblPlanEst = new Label();
            _lblPlanEst.Font = UiTheme.Font(8F, FontStyle.Regular);
            _lblPlanEst.ForeColor = UiTheme.Muted;
            _lblPlanEst.BackColor = Color.Transparent;
            _lblPlanEst.Bounds = new Rectangle(14, 101, 410, 18);
            cardPlan.Controls.Add(_lblPlanEst);

            _chkShortcut = new CheckBox();
            _chkShortcut.Text = "创建桌面快捷方式（以后双击「声鉴 VoiceTrace」图标启动）";
            _chkShortcut.Font = UiTheme.Font(8.6F, FontStyle.Regular);
            _chkShortcut.ForeColor = UiTheme.Sub;
            _chkShortcut.BackColor = Color.Transparent;
            _chkShortcut.AutoSize = true;
            _chkShortcut.Checked = true;
            _chkShortcut.Location = new Point(24, 532);
            _chkShortcut.CheckedChanged += delegate { if (!_installing && !_finished) RebuildPreviewSteps(); };
            Controls.Add(_chkShortcut);

            _chkLaunch = new CheckBox();
            _chkLaunch.Text = "安装完成后立即启动软件";
            _chkLaunch.Font = UiTheme.Font(8.6F, FontStyle.Regular);
            _chkLaunch.ForeColor = UiTheme.Sub;
            _chkLaunch.BackColor = Color.Transparent;
            _chkLaunch.AutoSize = true;
            _chkLaunch.Checked = true;
            _chkLaunch.Location = new Point(24, 556);
            _chkLaunch.CheckedChanged += delegate { if (!_installing && !_finished) RebuildPreviewSteps(); };
            Controls.Add(_chkLaunch);

            // 部署清单卡片
            RoundedPanel cardSteps = new RoundedPanel();
            cardSteps.Bounds = new Rectangle(472, 96, 468, 514);
            Controls.Add(cardSteps);
            cardSteps.Controls.Add(MakeCardTitle("部署清单", 16, 10, 180));

            Label subAuto = new Label();
            subAuto.Text = "自动逐项执行 · 支持断点续传";
            subAuto.Font = UiTheme.Font(8F, FontStyle.Regular);
            subAuto.ForeColor = UiTheme.Muted;
            subAuto.BackColor = Color.Transparent;
            subAuto.TextAlign = ContentAlignment.MiddleRight;
            subAuto.Bounds = new Rectangle(230, 12, 218, 20);
            cardSteps.Controls.Add(subAuto);

            _lblPct = new Label();
            _lblPct.Text = "0%";
            _lblPct.Font = UiTheme.Font(13F, FontStyle.Bold);
            _lblPct.ForeColor = UiTheme.Cyan;
            _lblPct.BackColor = Color.Transparent;
            _lblPct.TextAlign = ContentAlignment.MiddleRight;
            _lblPct.Bounds = new Rectangle(376, 6, 76, 28);
            cardSteps.Controls.Add(_lblPct);

            _bar = new ProgressBarEx();
            _bar.Bounds = new Rectangle(16, 40, 436, 10);
            cardSteps.Controls.Add(_bar);

            _lblClipSub = new Label();
            _lblClipSub.Text = "正在检测本机配置…";
            _lblClipSub.Font = UiTheme.Font(8F, FontStyle.Regular);
            _lblClipSub.ForeColor = UiTheme.Sub;
            _lblClipSub.BackColor = Color.Transparent;
            _lblClipSub.Bounds = new Rectangle(16, 55, 436, 18);
            _lblClipSub.AutoEllipsis = true;
            cardSteps.Controls.Add(_lblClipSub);

            _stepsHost = new Panel();
            _stepsHost.Bounds = new Rectangle(14, 74, 444, 430);
            _stepsHost.BackColor = UiTheme.Panel;
            _stepsHost.AutoScroll = true;
            cardSteps.Controls.Add(_stepsHost);

            // 底部状态与按钮
            _lblBottom = new Label();
            _lblBottom.Text = "正在检测本机配置，请稍候…";
            _lblBottom.Font = UiTheme.Font(8.8F, FontStyle.Regular);
            _lblBottom.ForeColor = UiTheme.Sub;
            _lblBottom.BackColor = Color.Transparent;
            _lblBottom.Bounds = new Rectangle(22, 630, 590, 38);
            _lblBottom.AutoEllipsis = true;
            Controls.Add(_lblBottom);

            _btnLog = MakeGhostButton("日志", 630, 632, 76, 34);
            _btnLog.Click += delegate { OpenLog(); };
            Controls.Add(_btnLog);

            _btnCancel = MakeGhostButton("退出", 714, 632, 88, 34);
            _btnCancel.Click += delegate { OnCancelButton(); };
            Controls.Add(_btnCancel);

            _btnPrimary = MakePrimaryButton("开始安装", 810, 630, 130, 38);
            _btnPrimary.Enabled = false;
            _btnPrimary.Click += delegate { OnPrimaryButton(); };
            Controls.Add(_btnPrimary);
        }

        private Label MakeCardTitle(string text, int x, int y, int w)
        {
            Label l = new Label();
            l.Text = text;
            l.Font = UiTheme.Font(10F, FontStyle.Bold);
            l.ForeColor = UiTheme.Text;
            l.BackColor = Color.Transparent;
            l.Bounds = new Rectangle(x, y, w, 24);
            l.TextAlign = ContentAlignment.MiddleLeft;
            return l;
        }

        private Button MakeGhostButton(string text, int x, int y, int w, int h)
        {
            Button b = new Button();
            b.Text = text;
            b.Bounds = new Rectangle(x, y, w, h);
            b.FlatStyle = FlatStyle.Flat;
            b.FlatAppearance.BorderSize = 1;
            b.FlatAppearance.BorderColor = UiTheme.Border;
            b.FlatAppearance.MouseOverBackColor = UiTheme.PanelHover;
            b.BackColor = Color.FromArgb(14, 25, 38);
            b.ForeColor = UiTheme.Sub;
            b.Font = UiTheme.Font(9F, FontStyle.Regular);
            b.UseVisualStyleBackColor = false;
            b.Cursor = Cursors.Hand;
            return b;
        }

        private Button MakePrimaryButton(string text, int x, int y, int w, int h)
        {
            Button b = new Button();
            b.Text = text;
            b.Bounds = new Rectangle(x, y, w, h);
            b.FlatStyle = FlatStyle.Flat;
            b.FlatAppearance.BorderSize = 0;
            b.BackColor = UiTheme.Cyan;
            b.ForeColor = Color.FromArgb(3, 30, 34);
            b.Font = UiTheme.Font(10F, FontStyle.Bold);
            b.UseVisualStyleBackColor = false;
            b.Cursor = Cursors.Hand;
            b.MouseEnter += delegate { if (b.Enabled) b.BackColor = Color.FromArgb(90, 235, 218); };
            b.MouseLeave += delegate { if (b.Enabled) b.BackColor = UiTheme.Cyan; };
            return b;
        }

        // ---------------- 检测与方案 ----------------

        private void BeginDetection()
        {
            Thread t = new Thread(delegate()
            {
                HardwareInfo hw;
                try { hw = HardwareDetector.Detect(); }
                catch (Exception ex)
                {
                    hw = new HardwareInfo();
                    hw.Reason = "硬件检测失败：" + ex.Message;
                    hw.RecommendedDir = @"D:\VoiceTrace";
                    hw.RecommendedProfile = "lite";
                    hw.RequiredFreeGb = 8;
                    hw.Drives = new List<DriveItem>();
                    hw.CpuName = "未知处理器";
                }
                Ui(delegate { ApplyHardware(hw); });
            });
            t.IsBackground = true;
            t.Start();
        }

        private void ApplyHardware(HardwareInfo hw)
        {
            _hw = hw;
            _detectionDone = true;
            _lblHwStatus.Text = "检测完成";
            _lblHwStatus.ForeColor = UiTheme.Green;

            string cpu = String.IsNullOrEmpty(hw.CpuName) ? "未知处理器" : hw.CpuName;
            if (hw.Cores > 0) cpu += " · " + hw.Cores + " 核 " + hw.Threads + " 线程";
            _hwValues[0].Text = cpu;
            _hwValues[1].Text = hw.RamGb > 0 ? hw.RamGb.ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " GB" : "未知";
            if (hw.HasNvidia)
            {
                string g = String.IsNullOrEmpty(hw.GpuName) ? "NVIDIA 显卡" : hw.GpuName;
                if (hw.VramMb > 0) g += " · " + (hw.VramMb / 1024.0).ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " GB 显存";
                if (hw.GpuDriver.Length > 0) g += " · 驱动 " + hw.GpuDriver;
                _hwValues[2].Text = g;
                _hwValues[2].ForeColor = UiTheme.Green;
            }
            else
            {
                string g = "未检测到 NVIDIA 显卡";
                if (!String.IsNullOrEmpty(hw.GpuFallback)) g += "（" + hw.GpuFallback + "）";
                _hwValues[2].Text = g;
                _hwValues[2].ForeColor = UiTheme.Amber;
            }
            _hwValues[3].Text = hw.DrivesText();

            _applyingPlan = true;
            if (!String.IsNullOrEmpty(_opt.InstallDir)) _txtDir.Text = _opt.InstallDir;
            else _txtDir.Text = hw.RecommendedDir;
            string prof = String.IsNullOrEmpty(_opt.Profile) ? hw.RecommendedProfile : _opt.Profile;
            _cmbProfile.SelectedIndex = (prof == "full") ? 0 : (prof == "lite" ? 2 : 1);
            _applyingPlan = false;

            UpdatePlanText();
            UpdateFolderState();
            RebuildPreviewSteps();
            _btnPrimary.Enabled = _dirOk;
            if (!String.IsNullOrEmpty(hw.Reason))
                _lblBottom.Text = hw.Reason;

            if (_opt.AutoInstall && !_autoStarted)
            {
                _autoStarted = true;
                _autoStartTimer.Start();
            }
        }

        private string GetSelectedProfile()
        {
            if (_cmbProfile.SelectedIndex == 0) return "full";
            if (_cmbProfile.SelectedIndex == 2) return "lite";
            return "audio";
        }

        private void UpdatePlanText()
        {
            string profile = GetSelectedProfile();
            if (profile == "full")
            {
                _lblPlanDesc.Text = "完整本地版：安装全部语音、歌唱、修音、同曲鉴定与画面 AI 模型，支持视频全功能；建议 NVIDIA 12 GB+ 显存，磁盘至少 22 GB。";
                _lblPlanEst.Text = "预计下载 11–13 GB · 首次安装约 10–40 分钟（取决于网速）· 中断后自动续传";
                _chkShortcut.Text = "创建桌面快捷方式（以后双击「声鉴 VoiceTrace」图标启动）";
            }
            else if (profile == "audio")
            {
                _lblPlanDesc.Text = "本地音频优先版：保留语音 / 歌唱 / 修音 / 同曲鉴定与全部音频取证模型，跳过画面 AI 模型；无 NVIDIA 显卡时可用「算力设置」连接远程 GPU 节点。";
                _lblPlanEst.Text = "预计下载 10–12 GB · 首次安装约 10–35 分钟（取决于网速）· 中断后自动续传";
                _chkShortcut.Text = "创建桌面快捷方式（以后双击「声鉴 VoiceTrace」图标启动）";
            }
            else
            {
                _lblPlanDesc.Text = "极速轻量版：只保留实时声音码表（麦克风 / 虚拟跳线）与上传音视频报告，安装快、占用小；双旗舰 + 按需歌曲复核模型（SOFIA / AST-AudioSet / Demucs）约 3.8 GB，软件与依赖约 1 GB，CPU 即可运行。";
                _lblPlanEst.Text = "预计下载约 4.2 GB · 首次安装约 3–10 分钟（取决于网速）· 中断后自动续传";
                _chkShortcut.Text = "创建桌面快捷方式（以后双击「声鉴 VoiceTrace 极速版」图标启动）";
            }
        }

        private string GetTargetDir()
        {
            return _txtDir.Text == null ? "" : _txtDir.Text.Trim().Trim('"');
        }

        private bool IsExistingTarget(string fullPath)
        {
            try
            {
                if (_hw != null && !String.IsNullOrEmpty(_hw.ExistingDir) &&
                    String.Equals(Path.GetFullPath(fullPath), Path.GetFullPath(_hw.ExistingDir), StringComparison.OrdinalIgnoreCase))
                    return true;
                return File.Exists(Path.Combine(fullPath, "app.py")) && File.Exists(Path.Combine(fullPath, "VERSION"));
            }
            catch { return false; }
        }

        private void UpdateFolderState()
        {
            string raw = GetTargetDir();
            _dirOk = false;
            string note = "";
            Color col = UiTheme.Sub;
            if (raw.Length == 0)
            {
                note = "请填写安装目录";
                col = UiTheme.Coral;
            }
            else
            {
                string full = "";
                try { full = Path.GetFullPath(raw); }
                catch (Exception ex)
                {
                    note = "路径无效：" + ex.Message;
                    col = UiTheme.Amber;
                }
                if (full.Length > 0)
                {
                    if (full.Length <= 3)
                    {
                        note = "请勿直接安装到磁盘根目录，建议 D:\\VoiceTrace";
                        col = UiTheme.Coral;
                    }
                    else
                    {
                        bool existing = IsExistingTarget(full);
                        string selProfile = GetSelectedProfile();
                        double need = existing ? 3.0 : (selProfile == "full" ? 22.0 : (selProfile == "audio" ? 18.0 : 8.0));
                        DriveItem d = _hw != null ? _hw.FindDrive(full) : null;
                        string winDir = "";
                        try { winDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows); } catch { }
                        bool inWindows = winDir.Length > 0 && full.StartsWith(winDir + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);
                        if (inWindows)
                        {
                            note = "不能安装到 Windows 系统目录，请更换文件夹";
                            col = UiTheme.Coral;
                        }
                        else if (d == null)
                        {
                            _dirOk = true;
                            note = "自定义路径（未匹配到本地固定磁盘，请确认可写入）";
                            col = UiTheme.Amber;
                        }
                        else if (d.FreeGb >= need)
                        {
                            _dirOk = true;
                            note = "磁盘 " + d.Root.TrimEnd('\\') + " 可用 " + d.FreeGb.ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " GB · 需要至少 " + need.ToString("0") + " GB";
                            if (existing)
                            {
                                string existingProf = "";
                                try
                                {
                                    string infoFile = Path.Combine(full, @"data\install_info.txt");
                                    if (File.Exists(infoFile))
                                    {
                                        foreach (string line in File.ReadAllLines(infoFile))
                                            if (line.StartsWith("profile=", StringComparison.OrdinalIgnoreCase)) existingProf = line.Substring(8).Trim().ToLowerInvariant();
                                    }
                                }
                                catch { }
                                if (selProfile == "lite" && existingProf != "lite")
                                {
                                    note = "该目录已有其他版本；装极速版会切换此目录的启动模式，建议改用同盘的 VoiceTraceLite 目录";
                                    col = UiTheme.Amber;
                                }
                                else
                                {
                                    note += "（检测到已有安装，将自动补齐/修复）";
                                }
                            }
                            if (full.IndexOf("Program Files", StringComparison.OrdinalIgnoreCase) >= 0)
                            {
                                note += " · 系统程序目录可能需要管理员权限";
                                col = UiTheme.Amber;
                            }
                            else if (col != UiTheme.Amber) col = existing ? UiTheme.Cyan : UiTheme.Green;
                        }
                        else
                        {
                            _dirOk = false;
                            note = "可用空间不足：仅剩 " + d.FreeGb.ToString("0.0", System.Globalization.CultureInfo.InvariantCulture) + " GB，需要至少 " + need.ToString("0") + " GB，请更换目录或清理磁盘";
                            col = UiTheme.Coral;
                        }
                    }
                }
            }
            _lblDirNote.Text = note;
            _lblDirNote.ForeColor = col;
            if (!_installing && !_finished) _btnPrimary.Enabled = _detectionDone && _dirOk;
        }

        private void RebuildPreviewSteps()
        {
            if (_installing || !_detectionDone) return;
            try
            {
                SetupOptions ro = BuildRuntimeOptions();
                string target = GetTargetDir();
                string full;
                try { full = Path.GetFullPath(target); }
                catch { full = Path.Combine(Path.GetTempPath(), "VoiceTrace"); }
                if (full.Length <= 3) full = Path.Combine(Path.GetTempPath(), "VoiceTrace");
                InstallerEngine preview = new InstallerEngine(ro, _installerExe, full, GetSelectedProfile());
                List<InstallStep> steps = preview.GetStepsSnapshot();
                RenderSteps(steps);
                _bar.Value = 0;
                _lblPct.Text = "0%";
                _previewCount = steps.Count;
                _lblClipSub.Text = "等待开始安装 · 共 " + steps.Count + " 项自动部署";
            }
            catch (Exception ex)
            {
                _lblClipSub.Text = "预览部署清单失败：" + ex.Message;
            }
        }

        private void RenderSteps(List<InstallStep> steps)
        {
            _stepsHost.SuspendLayout();
            _stepsHost.Controls.Clear();
            _rows.Clear();
            int y = 0;
            for (int i = 0; i < steps.Count; i++)
            {
                InstallStep s = steps[i];
                StepRow row = new StepRow();
                row.RowIndex = i + 1;
                row.Bounds = new Rectangle(0, y, 424, 28);
                row.Apply(s);
                _rows.Add(row);
                _stepsHost.Controls.Add(row);
                y += 28;
            }
            _stepsHost.ResumeLayout();
        }

        private SetupOptions BuildRuntimeOptions()
        {
            SetupOptions o = new SetupOptions();
            o.ForceInstaller = true;
            o.AutoInstall = _opt.AutoInstall;
            o.AutoExit = _opt.AutoExit;
            o.NoShortcut = _opt.NoShortcut || !_chkShortcut.Checked;
            o.NoLaunch = _opt.NoLaunch || !_chkLaunch.Checked;
            o.NoBrowser = _opt.NoBrowser;
            o.InstallDir = GetTargetDir();
            o.Source = _opt.Source;
            o.Profile = GetSelectedProfile();
            o.MaxPhase = _opt.MaxPhase;
            o.ReportPath = _opt.ReportPath;
            o.LogFile = _opt.LogFile;
            return o;
        }

        // ---------------- 安装流程 ----------------

        private void StartInstall()
        {
            if (_installing) return;
            if (!_detectionDone)
            {
                _lblBottom.Text = "正在检测硬件配置，请稍候…";
                return;
            }
            UpdateFolderState();
            string target = GetTargetDir();
            if (!_dirOk)
            {
                if (!_opt.AutoExit)
                    MessageBox.Show(this, _lblDirNote.Text + "\n\n请选择空间充足的磁盘目录（例如 D:\\VoiceTrace）。", "声鉴 VoiceTrace", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                else
                {
                    ExitCode = 2;
                    WriteInstallReport(false, false, _lblDirNote.Text);
                    Close();
                }
                return;
            }
            string full;
            try { full = Path.GetFullPath(target); }
            catch (Exception ex)
            {
                MessageBox.Show(this, "安装路径无效：" + ex.Message, "声鉴 VoiceTrace", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            bool existing = IsExistingTarget(full);
            if (!existing && Directory.Exists(full))
            {
                try
                {
                    if (Directory.GetFileSystemEntries(full).Length > 0)
                    {
                        if (_opt.AutoExit) { }
                        else if (MessageBox.Show(this, "目标目录不是空的，且不是已有声鉴安装：\n" + full + "\n\n仍要继续安装吗？", "声鉴 VoiceTrace", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes)
                            return;
                    }
                }
                catch { }
            }

            SetupOptions ro = BuildRuntimeOptions();
            ro.InstallDir = full;
            ro.Profile = GetSelectedProfile();
            _lastTarget = full;
            _installing = true;
            _finished = false;
            _launched = false;
            ExitCode = 0;

            _btnPrimary.Enabled = false;
            _btnPrimary.Text = "正在安装…";
            _btnCancel.Text = "取消安装";
            _btnCancel.Enabled = true;
            _btnLog.Enabled = true;
            _txtDir.Enabled = false;
            _btnBrowse.Enabled = false;
            _cmbProfile.Enabled = false;
            _chkShortcut.Enabled = false;
            _chkLaunch.Enabled = false;
            _lblBottom.ForeColor = UiTheme.Sub;
            _lblBottom.Text = "正在准备安装到 " + full + " …";
            _lblClipSub.Text = "开始检查部署清单…";

            try
            {
                if (!String.IsNullOrEmpty(ro.LogFile))
                {
                    try { File.WriteAllText(ro.LogFile, "VoiceTrace Setup log - v" + Program.AppVersion + Environment.NewLine, new UTF8Encoding(false)); } catch { }
                }
            }
            catch { }

            _engine = new InstallerEngine(ro, _installerExe, full, ro.Profile);
            _engine.OnFinished = delegate(bool ok, bool cancelled, string err)
            {
                Ui(delegate { OnInstallFinished(ok, cancelled, err); });
            };
            RenderSteps(_engine.GetStepsSnapshot());
            _bar.Value = 0;
            _lblPct.Text = "0%";
            _uiTimer.Start();
            _worker = new Thread(delegate() { _engine.Run(); });
            _worker.IsBackground = true;
            _worker.Start();
        }

        private void OnUiTick()
        {
            if (!_installing || _engine == null) return;
            List<InstallStep> steps = _engine.GetStepsSnapshot();
            if (steps.Count == _rows.Count)
            {
                for (int i = 0; i < steps.Count; i++) _rows[i].Apply(steps[i]);
            }
            int pct = _engine.GetOverallPercent();
            _bar.Value = pct;
            _lblPct.Text = pct + "%";
            InstallStep running = null;
            for (int i = 0; i < steps.Count; i++)
            {
                if (steps[i].Status == StepStatus.Running) { running = steps[i]; break; }
            }
            if (running != null)
            {
                double sec = Math.Max(0, (DateTime.Now - running.StartedAt).TotalSeconds);
                string elapsed = ((int)(sec / 60)).ToString("00") + ":" + ((int)sec % 60).ToString("00");
                _lblClipSub.Text = "进行中：" + running.Title + "（已用时 " + elapsed + "）";
                string d = String.IsNullOrEmpty(running.Detail) ? "" : " — " + running.Detail;
                _lblBottom.Text = running.Title + d;
                _lblBottom.ForeColor = UiTheme.Sub;
            }
        }

        private void OnInstallFinished(bool ok, bool cancelled, string err)
        {
            _uiTimer.Stop();
            if (_engine != null)
            {
                List<InstallStep> steps = _engine.GetStepsSnapshot();
                if (steps.Count == _rows.Count)
                {
                    for (int i = 0; i < steps.Count; i++) _rows[i].Apply(steps[i]);
                }
                int pct = _engine.GetOverallPercent();
                _bar.Value = pct;
                _lblPct.Text = pct + "%";
                _launched = _engine.Launched;
            }
            _installing = false;
            _finished = true;
            _txtDir.Enabled = true;
            _btnBrowse.Enabled = true;
            _cmbProfile.Enabled = true;
            _chkShortcut.Enabled = true;
            _chkLaunch.Enabled = true;
            _btnLog.Enabled = true;
            _btnCancel.Enabled = true;

            if (ok)
            {
                ExitCode = 0;
                if (!String.IsNullOrEmpty(_opt.MaxPhase))
                {
                    _bar.Value = 100;
                    _lblPct.Text = "100%";
                    _lblClipSub.Text = "测试模式：已在阶段 [" + _opt.MaxPhase + "] 完成";
                    _lblBottom.Text = "测试模式：已在阶段 [" + _opt.MaxPhase + "] 后停止（安装结果成功）";
                }
                else
                {
                    _lblClipSub.Text = "全部部署完成 · 已安装 " + _previewOrCurrentCount() + " 项";
                    string launchText = _launched ? "已自动启动声鉴 VoiceTrace。" : "点击「立即启动」打开声鉴 VoiceTrace。";
                    _lblBottom.Text = "安装完成！" + launchText + "  安装目录：" + _lastTarget;
                }
                _lblBottom.ForeColor = UiTheme.Green;
                _btnCancel.Text = "退出";
                if (_launched || _opt.NoLaunch)
                {
                    _btnPrimary.Text = "完成";
                    _btnPrimary.Enabled = true;
                }
                else
                {
                    _btnPrimary.Text = "立即启动";
                    _btnPrimary.Enabled = true;
                }
            }
            else if (cancelled)
            {
                ExitCode = 3;
                _lblBottom.ForeColor = UiTheme.Amber;
                _lblBottom.Text = "安装已取消。已下载的安装包与解压文件会保留，点击「继续安装」可接着完成。";
                _lblClipSub.Text = "已取消";
                _btnCancel.Text = "退出";
                _btnPrimary.Text = "继续安装";
                _btnPrimary.Enabled = true;
            }
            else
            {
                ExitCode = 2;
                string advice = _engine != null ? (_engine.ErrorAdvice ?? "") : "";
                _lblBottom.ForeColor = UiTheme.Coral;
                _lblBottom.Text = "安装未完成（已自动修复重试）：" + (err ?? "未知错误") + (advice.Length > 0 ? " 建议：" + advice : "");
                _lblClipSub.Text = "已自动重试/修复仍未成功 · 查看日志后点击「重试」可续装";
                _btnCancel.Text = "退出";
                _btnPrimary.Text = "重试";
                _btnPrimary.Enabled = true;
            }
            WriteInstallReport(ok, cancelled, err);
            if (ok)
            {
                if (String.IsNullOrEmpty(_opt.MaxPhase))
                    Notify("声鉴 VoiceTrace 安装完成", "运行环境、Python 依赖、FFmpeg 与全部所选模型均已安装并通过校验，已准备好启动" + (_launched ? "（已自动启动）。" : "。"), ToolTipIcon.Info, true);
            }
            else if (!cancelled)
            {
                string advice = _engine != null ? (_engine.ErrorAdvice ?? "") : "";
                Notify("声鉴 VoiceTrace 安装未完成", "已自动修复重试仍未成功：" + (err ?? "未知错误") + (advice.Length > 0 ? " 建议：" + advice : "") + " 可在查看日志后点击「重试」继续，已完成内容不会重复下载。", ToolTipIcon.Error, true);
            }
            if (_opt.AutoExit)
            {
                _autoExitTimer.Start();
            }
        }

        private int _previewOrCurrentCount()
        {
            return _engine != null ? _engine.GetStepsSnapshot().Count : _previewCount;
        }

        private void OnPrimaryButton()
        {
            if (_installing) return;
            if (!_finished)
            {
                StartInstall();
                return;
            }
            if (ExitCode == 2 || ExitCode == 3)
            {
                StartInstall();
                return;
            }
            if (ExitCode == 0 && !_launched && !_opt.NoLaunch)
            {
                try
                {
                    string exe = Path.Combine(_lastTarget, "声鉴VoiceTrace.exe");
                    if (!File.Exists(exe)) throw new Exception("未找到启动器：" + exe);
                    ProcessStartInfo psi = new ProcessStartInfo(exe);
                    psi.WorkingDirectory = _lastTarget;
                    psi.UseShellExecute = true;
                    Process.Start(psi);
                    _launched = true;
                    Close();
                }
                catch (Exception ex)
                {
                    MessageBox.Show(this, "启动失败：" + ex.Message, "声鉴 VoiceTrace", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                }
                return;
            }
            Close();
        }

        private void OnCancelButton()
        {
            if (_installing && _engine != null)
            {
                _btnCancel.Enabled = false;
                _btnCancel.Text = "正在取消…";
                _lblClipSub.Text = "正在停止当前安装步骤…";
                _engine.RequestCancel();
                return;
            }
            Close();
        }

        private void BrowseFolder()
        {
            using (FolderBrowserDialog dlg = new FolderBrowserDialog())
            {
                dlg.Description = "选择声鉴 VoiceTrace 的安装目录（建议放在空间充足的磁盘，如 D:\\VoiceTrace）";
                dlg.ShowNewFolderButton = true;
                try { dlg.SelectedPath = GetTargetDir(); } catch { }
                if (dlg.ShowDialog(this) == DialogResult.OK)
                    _txtDir.Text = dlg.SelectedPath;
            }
        }

        private void OpenLog()
        {
            try
            {
                if (_logForm != null && !_logForm.IsDisposed)
                {
                    _logForm.Activate();
                    return;
                }
                _logForm = new LogForm(delegate { return _engine != null ? _engine.GetLogText() : "等待安装开始…"; }, _appIcon);
                _logForm.Show(this);
            }
            catch { }
        }

        private void WriteInstallReport(bool ok, bool cancelled, string err)
        {
            if (String.IsNullOrEmpty(_opt.ReportPath)) return;
            try
            {
                StringBuilder sb = new StringBuilder();
                sb.AppendLine("result=" + (ok ? "ok" : (cancelled ? "cancelled" : "failed")));
                sb.AppendLine("exit_code=" + ExitCode);
                sb.AppendLine("version=" + Program.AppVersion);
                sb.AppendLine("target=" + _lastTarget);
                sb.AppendLine("profile=" + (_engine != null ? _engine.Profile : GetSelectedProfile()));
                sb.AppendLine("launched=" + (_launched ? "true" : "false"));
                sb.AppendLine("error=" + ((err ?? "").Replace("\r", " ").Replace("\n", " ")));
                if (_engine != null) sb.AppendLine("error.advice=" + ((_engine.ErrorAdvice ?? "").Replace("\r", " ").Replace("\n", " ")));
                if (_engine != null)
                {
                    List<InstallStep> steps = _engine.GetStepsSnapshot();
                    foreach (InstallStep s in steps)
                    {
                        sb.AppendLine("step." + s.Id + "=" + s.Status.ToString().ToLowerInvariant() + "|" + s.Title + "|" + (s.Detail ?? "").Replace("\r", " ").Replace("\n", " "));
                    }
                }
                File.WriteAllText(_opt.ReportPath, sb.ToString(), new UTF8Encoding(false));
            }
            catch { }
        }

        private void OnFormClosing(object sender, FormClosingEventArgs e)
        {
            if (_installing && _engine != null)
            {
                if (!_opt.AutoExit)
                {
                    DialogResult r = MessageBox.Show(this, "安装正在进行，确定要取消并退出吗？\n已下载的安装包与解压文件会保留，下次可继续安装。",
                        "声鉴 VoiceTrace", MessageBoxButtons.YesNo, MessageBoxIcon.Warning);
                    if (r != DialogResult.Yes) { e.Cancel = true; return; }
                }
                try { _engine.RequestCancel(); } catch { }
            }
            try { _uiTimer.Stop(); } catch { }
            try { _autoStartTimer.Stop(); } catch { }
            try { _autoExitTimer.Stop(); } catch { }
            try { if (_tray != null) { _tray.Visible = false; _tray.Dispose(); _tray = null; } } catch { }
            if (_logForm != null && !_logForm.IsDisposed)
            {
                try { _logForm.Close(); } catch { }
            }
        }
    }
}

namespace VoiceTraceSetup
{
    // 给界面步骤行提供序号（不用于序列化）
    internal static class InstallStepUiExtensions
    {
    }
}