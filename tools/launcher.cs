// 「開啟論文翻譯工具.exe」的原始碼。
// 第一次執行 啟動.bat 時，用 Windows 內建的編譯器（csc.exe）產生，並嵌入「譯」字圖示。
// 它每次都從自己所在的資料夾找程式，所以整個資料夾搬到別處也能直接開啟。
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

static class Launcher
{
    [STAThread]
    static void Main()
    {
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        string pyw = Path.Combine(dir, ".venv\\Scripts\\pythonw.exe");
        string app = Path.Combine(dir, "app.py");
        string setup = Path.Combine(dir, "啟動.bat");
        try
        {
            if (File.Exists(pyw) && File.Exists(app))
            {
                // 不顯示任何視窗，在背景啟動工具；工具會自己打開瀏覽器
                var psi = new ProcessStartInfo(pyw, "\"" + app + "\"");
                psi.WorkingDirectory = dir;
                psi.UseShellExecute = false;
                Process.Start(psi);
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
}
