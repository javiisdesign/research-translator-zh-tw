// 「開啟論文翻譯工具.exe」的原始碼。
// 第一次執行 啟動.bat 時，用 Windows 內建的編譯器（csc.exe）產生，並嵌入「譯」字圖示。
// 它每次都從自己所在的資料夾找程式，所以整個資料夾搬到別處也能直接開啟。
//
// 工具剛開機時要載入很多套件，可能要等 5 到 30 秒才會打開瀏覽器。
// 為了不讓人以為「點了沒反應」，點下去馬上顯示「正在啟動」的小視窗，
// 等工具準備好、瀏覽器打開後才自動關掉；啟動失敗時會說明原因並提供記錄檔。
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

static class Launcher
{
    public const string Url = "http://127.0.0.1:5173";

    [DllImport("user32.dll")]
    static extern bool SetProcessDPIAware();

    [STAThread]
    static void Main()
    {
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        string pyw = Path.Combine(dir, ".venv\\Scripts\\pythonw.exe");
        string app = Path.Combine(dir, "app.py");
        string setup = Path.Combine(dir, "啟動.bat");
        try
        {
            // 工具已經開著：直接打開瀏覽器，不用再等
            double up = Uptime();
            if (up > 15)
            {
                Process.Start(Url);
                return;
            }
            if (File.Exists(pyw) && File.Exists(app))
            {
                Process proc = null;
                if (up < 0)
                {
                    // 不顯示黑色視窗，在背景啟動工具；工具準備好後會自己打開瀏覽器
                    var psi = new ProcessStartInfo(pyw, "\"" + app + "\"");
                    psi.WorkingDirectory = dir;
                    psi.UseShellExecute = false;
                    proc = Process.Start(psi);
                }
                // up 在 0 到 15 之間：剛剛已經點過一次、正在啟動，只顯示等待視窗，不再多開一份
                try { SetProcessDPIAware(); } catch { }
                Application.EnableVisualStyles();
                Application.Run(new Splash(proc, dir));
            }
            else if (File.Exists(setup))
            {
                // 執行環境不見了（例如 .venv 被刪掉）：重新跑一次安裝
                var psi = new ProcessStartInfo(setup);
                psi.WorkingDirectory = dir;
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            else
            {
                MessageBox.Show("找不到工具的程式檔案，請重新下載論文翻譯整理工具。", "論文翻譯整理工具");
            }
        }
        catch (Exception e)
        {
            MessageBox.Show("無法開啟工具：" + e.Message + "\n\n請改為雙擊「啟動.bat」。", "論文翻譯整理工具");
        }
    }

    /// 工具已經開了幾秒；連不到（還沒開或還在啟動）回傳 -1
    public static double Uptime()
    {
        try
        {
            var req = (HttpWebRequest)WebRequest.Create(Url + "/api/uptime");
            req.Timeout = 1500;
            req.Proxy = null;
            using (var res = req.GetResponse())
            using (var sr = new StreamReader(res.GetResponseStream()))
            {
                var m = Regex.Match(sr.ReadToEnd(), "\"uptime\"\\s*:\\s*([0-9.eE+-]+)");
                double v;
                if (m.Success && double.TryParse(m.Groups[1].Value, System.Globalization.NumberStyles.Float,
                                                 System.Globalization.CultureInfo.InvariantCulture, out v))
                    return v;
                return 0;
            }
        }
        catch
        {
            return -1;
        }
    }
}

class Splash : Form
{
    readonly Process proc;
    readonly string dir;
    readonly Label status;
    readonly Label hint;
    readonly Stopwatch clock = Stopwatch.StartNew();
    volatile bool finished;

    public Splash(Process proc, string dir)
    {
        this.proc = proc;
        this.dir = dir;
        float k;
        using (var g = CreateGraphics()) k = g.DpiX / 96f;
        Func<int, int> S = v => (int)Math.Round(v * k);

        Text = "論文翻譯整理工具";
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.None;
        ClientSize = new Size(S(400), S(150));
        BackColor = Color.White;
        Font = new Font("Microsoft JhengHei UI", 10f);

        var logo = new Label();
        logo.Text = "譯";
        logo.TextAlign = ContentAlignment.MiddleCenter;
        logo.Font = new Font("Microsoft JhengHei UI", 15f, FontStyle.Bold);
        logo.ForeColor = Color.White;
        logo.BackColor = Color.FromArgb(52, 98, 214);
        logo.SetBounds(S(22), S(22), S(40), S(40));
        Controls.Add(logo);

        var title = new Label();
        title.Text = "論文翻譯整理工具";
        title.Font = new Font("Microsoft JhengHei UI", 11.5f, FontStyle.Bold);
        title.AutoSize = true;
        title.Location = new Point(S(76), S(20));
        Controls.Add(title);

        status = new Label();
        status.Text = "正在啟動，請稍候…";
        status.AutoSize = true;
        status.Location = new Point(S(77), S(46));
        status.ForeColor = Color.FromArgb(70, 70, 70);
        Controls.Add(status);

        var bar = new ProgressBar();
        bar.Style = ProgressBarStyle.Marquee;
        bar.MarqueeAnimationSpeed = 30;
        bar.SetBounds(S(22), S(80), S(356), S(8));
        Controls.Add(bar);

        hint = new Label();
        hint.Text = "準備好後會自動用瀏覽器打開，這個視窗也會自己關掉。";
        hint.AutoSize = false;
        hint.SetBounds(S(22), S(98), S(356), S(44));
        hint.ForeColor = Color.FromArgb(120, 120, 120);
        hint.Font = new Font("Microsoft JhengHei UI", 9f);
        Controls.Add(hint);

        Shown += delegate { new Thread(Watch) { IsBackground = true }.Start(); };
    }

    void Ui(Action a)
    {
        if (IsDisposed) return;
        try { BeginInvoke(a); } catch { }
    }

    void Watch()
    {
        while (!finished)
        {
            double up = Launcher.Uptime();
            long s = clock.ElapsedMilliseconds / 1000;
            if (up >= 0)
            {
                // 工具已經準備好；它會自己打開瀏覽器，稍等一下讓瀏覽器跳出來再關掉這個視窗
                Ui(delegate { status.Text = "已啟動，正在打開瀏覽器…"; });
                Thread.Sleep(2500);
                Ui(delegate { Close(); });
                return;
            }
            // 工具自己結束了：代號 0 代表另一份正在開（會由那一份打開瀏覽器），其他代號代表出錯
            if (proc != null && proc.HasExited && proc.ExitCode != 0)
            {
                Fail("工具啟動時發生錯誤，沒有成功開啟。");
                return;
            }
            if (s > 240)
            {
                Fail("等了 4 分鐘，工具還是沒有回應。");
                return;
            }
            string msg = s < 20 ? "正在啟動，請稍候…（" + s + " 秒）"
                       : s < 60 ? "正在載入翻譯需要的元件…（" + s + " 秒）"
                       : "比平常久一些，請再稍候…（" + s + " 秒）";
            string tip = s < 20 ? "準備好後會自動用瀏覽器打開，這個視窗也會自己關掉。"
                       : "電腦剛開機，或防毒軟體正在檢查檔案時，第一次開啟會比較慢，不用重複點開。";
            Ui(delegate { status.Text = msg; hint.Text = tip; });
            Thread.Sleep(700);
        }
    }

    void Fail(string why)
    {
        finished = true;
        string log = Path.Combine(dir, "data\\app.log");
        string tail = "";
        try
        {
            var lines = File.ReadAllLines(log);
            int from = Math.Max(0, lines.Length - 8);
            tail = "\n\n記錄檔最後幾行：\n" + string.Join("\n", lines, from, lines.Length - from);
        }
        catch { }
        Ui(delegate
        {
            Hide();
            var r = MessageBox.Show(why + "\n\n可以試試：關掉瀏覽器裡的工具分頁，等 10 秒後再開一次；" +
                                    "還是不行的話，雙擊資料夾裡的「啟動.bat」重新安裝執行環境。" + tail +
                                    "\n\n要打開完整的記錄檔嗎？", "論文翻譯整理工具",
                                    MessageBoxButtons.YesNo, MessageBoxIcon.Warning);
            if (r == DialogResult.Yes && File.Exists(log))
            {
                try { Process.Start("notepad.exe", "\"" + log + "\""); } catch { }
            }
            Close();
        });
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        finished = true;  // 使用者自己關掉等待視窗：工具繼續在背景啟動，好了一樣會打開瀏覽器
        base.OnFormClosing(e);
    }
}
