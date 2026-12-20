using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace GlassHost
{
    internal static class Program
    {
        [STAThread]
        private static int Main(string[] args)
        {
            string url = "";
            string title = "App";
            int width = 760;
            int height = 340;
            int minWidth = 680;
            int minHeight = 280;
            string iconPath = "";
            string userData = "";
            int parentPid = 0;

            for (int i = 0; i < args.Length; i++)
            {
                string key = args[i];
                string val = (i + 1 < args.Length) ? args[i + 1] : "";
                if (key == "--url" && i + 1 < args.Length) { url = val; i++; }
                else if (key == "--title" && i + 1 < args.Length) { title = val; i++; }
                else if (key == "--width" && i + 1 < args.Length) { int.TryParse(val, out width); i++; }
                else if (key == "--height" && i + 1 < args.Length) { int.TryParse(val, out height); i++; }
                else if (key == "--min-width" && i + 1 < args.Length) { int.TryParse(val, out minWidth); i++; }
                else if (key == "--min-height" && i + 1 < args.Length) { int.TryParse(val, out minHeight); i++; }
                else if (key == "--icon" && i + 1 < args.Length) { iconPath = val; i++; }
                else if (key == "--userdata" && i + 1 < args.Length) { userData = val; i++; }
                else if (key == "--parent-pid" && i + 1 < args.Length) { int.TryParse(val, out parentPid); i++; }
            }

            if (string.IsNullOrEmpty(url))
                return 2;

            Win32.EnablePerMonitorDpi();
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            var form = new HostForm(url, title, width, height, minWidth, minHeight, iconPath, userData, parentPid);
            Application.Run(form);
            return form.ExitCode;
        }
    }

    internal sealed class HostForm : Form
    {
        private readonly string _url;
        private readonly string _userData;
        private readonly int _parentPid;
        private int _minLogicalW;
        private int _minLogicalH;
        private readonly WebView2 _web;
        private Timer _watchdog;
        private bool _closing;

        public int ExitCode { get; private set; }

        public HostForm(string url, string title, int width, int height,
                        int minWidth, int minHeight, string iconPath,
                        string userData, int parentPid)
        {
            _url = url;
            _minLogicalW = Math.Max(320, minWidth);
            _minLogicalH = Math.Max(180, minHeight);
            _parentPid = parentPid;
            _userData = string.IsNullOrEmpty(userData)
                ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                               "GlassHost", "WebView2")
                : userData;

            Text = title;
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            TopMost = false;
            ShowInTaskbar = true;
            MaximizeBox = false;
            MinimizeBox = true;
            BackColor = Color.Black;
            AutoScaleMode = AutoScaleMode.None;

            if (!string.IsNullOrEmpty(iconPath) && File.Exists(iconPath))
            {
                try { Icon = new Icon(iconPath); } catch { }
            }

            Size = new Size(Px(width), Px(height));
            MinimumSize = new Size(Px(_minLogicalW), Px(_minLogicalH));

            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            Left = wa.Left + Math.Max(0, (wa.Width - Width) / 2);
            Top = wa.Top + Math.Max(0, (wa.Height - Height) / 2);

            _web = new WebView2
            {
                Dock = DockStyle.Fill,
                DefaultBackgroundColor = Color.FromArgb(0, 0, 0, 0)
            };
            Controls.Add(_web);

            HandleCreated += delegate { Win32.ApplyGlassFrame(Handle); };
            Load += OnFormLoad;
            FormClosing += delegate
            {
                _closing = true;
                if (_watchdog != null) { _watchdog.Stop(); _watchdog.Dispose(); _watchdog = null; }
            };

            if (_parentPid > 0)
            {
                _watchdog = new Timer { Interval = 1500 };
                _watchdog.Tick += delegate
                {
                    if (_closing) return;
                    try
                    {
                        using (var p = Process.GetProcessById(_parentPid))
                        {
                            if (p.HasExited) Close();
                        }
                    }
                    catch
                    {
                        Close();
                    }
                };
                _watchdog.Start();
            }
        }

        private int CurrentDpi()
        {
            uint d = 0;
            try { d = IsHandleCreated ? Win32.GetDpiForWindow(Handle) : Win32.GetDpiForSystem(); }
            catch { }
            return (d >= 72 && d <= 480) ? (int)d : 96;
        }

        private int Px(int logical)
        {
            return (int)Math.Round(logical * CurrentDpi() / 96.0);
        }

        private async void OnFormLoad(object sender, EventArgs e)
        {
            Win32.ApplyGlassFrame(Handle);
            try
            {
                Directory.CreateDirectory(_userData);
                var env = await CoreWebView2Environment.CreateAsync(null, _userData);
                await _web.EnsureCoreWebView2Async(env);
            }
            catch
            {
                ExitCode = 42;
                Close();
                return;
            }

            CoreWebView2 core = _web.CoreWebView2;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsZoomControlEnabled = false;
            core.Settings.AreBrowserAcceleratorKeysEnabled = false;
            try { core.Settings.IsSwipeNavigationEnabled = false; } catch { }

            core.WebMessageReceived += OnWebMessage;
            core.NavigationCompleted += delegate { Win32.ApplyGlassFrame(Handle); };
            core.Navigate(_url);
        }

        private void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            string raw;
            try { raw = e.TryGetWebMessageAsString(); }
            catch { return; }
            if (string.IsNullOrEmpty(raw)) return;

            string msgType = MiniJson.GetString(raw, "type");
            if (msgType == "drag")
            {
                Win32.ReleaseCapture();
                Win32.SendMessage(Handle, Win32.WM_NCLBUTTONDOWN, (IntPtr)Win32.HTCAPTION, IntPtr.Zero);
            }
            else if (msgType == "minimize")
            {
                WindowState = FormWindowState.Minimized;
            }
            else if (msgType == "request-close" || msgType == "force-close")
            {
                Close();
            }
            else if (msgType == "copy-text")
            {
                string txt = MiniJson.GetString(raw, "text");
                if (txt != null)
                {
                    try { Clipboard.SetText(txt); } catch { }
                }
            }
            else if (msgType == "resize")
            {
                int w = MiniJson.GetInt(raw, "width", 0);
                int h = MiniJson.GetInt(raw, "height", 0);
                int mw = MiniJson.GetInt(raw, "minWidth", _minLogicalW);
                int mh = MiniJson.GetInt(raw, "minHeight", _minLogicalH);
                _minLogicalW = Math.Max(320, mw);
                _minLogicalH = Math.Max(180, mh);
                MinimumSize = new Size(Px(_minLogicalW), Px(_minLogicalH));

                Rectangle wa = Screen.FromHandle(Handle).WorkingArea;
                int targetW = w > 0 ? Px(w) : Width;
                int targetH = h > 0 ? Px(h) : Height;
                int maxH = Math.Max(Px(_minLogicalH), wa.Height - Px(48));
                int maxW = Math.Max(Px(_minLogicalW), wa.Width - Px(32));
                targetW = Math.Min(Math.Max(targetW, MinimumSize.Width), maxW);
                targetH = Math.Min(Math.Max(targetH, MinimumSize.Height), maxH);

                if (targetW != Width || targetH != Height)
                {
                    int newLeft = Left;
                    int newTop = Top;
                    if (newTop + targetH > wa.Bottom - Px(8))
                        newTop = Math.Max(wa.Top + Px(8), wa.Bottom - targetH - Px(8));
                    if (newLeft + targetW > wa.Right - Px(8))
                        newLeft = Math.Max(wa.Left + Px(8), wa.Right - targetW - Px(8));
                    SetBounds(newLeft, newTop, targetW, targetH);
                }
            }
            else if (msgType == "pick-folder")
            {
                string id = MiniJson.GetString(raw, "id");
                string dlgTitle = MiniJson.GetString(raw, "title");
                string initial = MiniJson.GetString(raw, "initial");
                string picked = PickFolder(dlgTitle, initial);
                string reply = "{\"type\":\"pick-folder-result\",\"id\":" + MiniJson.Quote(id)
                             + ",\"path\":" + MiniJson.Quote(picked ?? "") + "}";
                try { _web.CoreWebView2.PostWebMessageAsString(reply); } catch { }
            }
        }

        private string PickFolder(string title, string initial)
        {
            using (var dlg = new FolderBrowserDialog())
            {
                dlg.Description = string.IsNullOrEmpty(title) ? "选择文件夹" : title;
                dlg.ShowNewFolderButton = true;
                if (!string.IsNullOrEmpty(initial) && Directory.Exists(initial))
                    dlg.SelectedPath = initial;
                return dlg.ShowDialog(this) == DialogResult.OK ? dlg.SelectedPath : "";
            }
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == Win32.WM_DPICHANGED)
            {
                base.WndProc(ref m);
                Win32.ApplyGlassFrame(Handle);
                return;
            }
            base.WndProc(ref m);
        }
    }

    internal static class MiniJson
    {
        public static string Quote(string s)
        {
            if (s == null) return "\"\"";
            var sb = new StringBuilder(s.Length + 2);
            sb.Append('"');
            foreach (char ch in s)
            {
                if (ch == '"') sb.Append("\\\"");
                else if (ch == '\\') sb.Append("\\\\");
                else if (ch == '\r') sb.Append("\\r");
                else if (ch == '\n') sb.Append("\\n");
                else if (ch == '\t') sb.Append("\\t");
                else if (ch < 32) sb.AppendFormat("\\u{0:x4}", (int)ch);
                else sb.Append(ch);
            }
            sb.Append('"');
            return sb.ToString();
        }

        public static string GetString(string json, string key)
        {
            int valStart = FindValueStart(json, key);
            if (valStart < 0 || valStart >= json.Length || json[valStart] != '"')
                return "";
            var sb = new StringBuilder();
            for (int i = valStart + 1; i < json.Length; i++)
            {
                char ch = json[i];
                if (ch == '"') break;
                if (ch == '\\' && i + 1 < json.Length)
                {
                    char n = json[++i];
                    if (n == '"' || n == '\\' || n == '/') sb.Append(n);
                    else if (n == 'n') sb.Append('\n');
                    else if (n == 'r') sb.Append('\r');
                    else if (n == 't') sb.Append('\t');
                    else if (n == 'u' && i + 4 < json.Length)
                    {
                        string hex = json.Substring(i + 1, 4);
                        int code;
                        if (int.TryParse(hex, System.Globalization.NumberStyles.HexNumber, null, out code))
                        {
                            sb.Append((char)code);
                            i += 4;
                        }
                    }
                    else sb.Append(n);
                }
                else
                {
                    sb.Append(ch);
                }
            }
            return sb.ToString();
        }

        public static int GetInt(string json, string key, int fallback)
        {
            int valStart = FindValueStart(json, key);
            if (valStart < 0) return fallback;
            int end = valStart;
            if (end < json.Length && (json[end] == '-' || json[end] == '+')) end++;
            while (end < json.Length && (char.IsDigit(json[end]) || json[end] == '.')) end++;
            if (end <= valStart) return fallback;
            int v;
            return int.TryParse(json.Substring(valStart, end - valStart).Split('.')[0], out v) ? v : fallback;
        }

        private static int FindValueStart(string json, string key)
        {
            string token = "\"" + key + "\"";
            int idx = json.IndexOf(token, StringComparison.Ordinal);
            if (idx < 0) return -1;
            int colon = json.IndexOf(':', idx + token.Length);
            if (colon < 0) return -1;
            int p = colon + 1;
            while (p < json.Length && char.IsWhiteSpace(json[p])) p++;
            return p;
        }
    }

    internal static class Win32
    {
        public const int WM_NCLBUTTONDOWN = 0x00A1;
        public const int HTCAPTION = 0x0002;
        public const int WM_DPICHANGED = 0x02E0;

        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        private const int DWMWCP_ROUND = 2;
        private const int DWMWA_SYSTEMBACKDROP_TYPE = 38;
        private const int DWMSBT_TRANSIENTWINDOW = 3;

        [DllImport("user32.dll")]
        public static extern uint GetDpiForWindow(IntPtr hwnd);

        [DllImport("user32.dll")]
        public static extern uint GetDpiForSystem();

        [DllImport("user32.dll")]
        public static extern bool ReleaseCapture();

        [DllImport("user32.dll")]
        public static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int val, int size);

        [DllImport("dwmapi.dll")]
        private static extern int DwmExtendFrameIntoClientArea(IntPtr hwnd, ref Margins margins);

        [DllImport("user32.dll")]
        private static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);

        [DllImport("shcore.dll")]
        private static extern int SetProcessDpiAwareness(int level);

        public static void EnablePerMonitorDpi()
        {
            try { if (SetProcessDpiAwarenessContext((IntPtr)(-4))) return; } catch { }
            try { SetProcessDpiAwareness(2); } catch { }
        }

        public static void ApplyGlassFrame(IntPtr hwnd)
        {
            try
            {
                int round = DWMWCP_ROUND;
                DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ref round, 4);
            }
            catch { }
            try
            {
                int dark = 1;
                DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ref dark, 4);
            }
            catch { }
            try
            {
                int acrylic = DWMSBT_TRANSIENTWINDOW;
                DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, ref acrylic, 4);
            }
            catch { }
            try
            {
                var m = new Margins { Left = -1, Right = -1, Top = -1, Bottom = -1 };
                DwmExtendFrameIntoClientArea(hwnd, ref m);
            }
            catch { }
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct Margins
        {
            public int Left, Right, Top, Bottom;
        }
    }
}
