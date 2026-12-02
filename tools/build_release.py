"""開發用：打包 Windows 版、Mac 版兩個下載檔，放在 dist/。

用法：python tools/build_release.py
檔名：research-translator-zh-tw_v<版本>_windows.zip、..._mac.zip（版本取自 app.py 的 VERSION）
只打包 git 管理的檔案，所以 data/、.venv/、版本紀錄.md 不會被包進去。
"""
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "research-translator-zh-tw"
ONLY_WIN = {"啟動.bat", "tools/launcher.cs"}
ONLY_MAC = {"啟動.command"}
SKIP = {".gitattributes", "tools/build_release.py"}  # 給開發用的，一般使用者不需要
SKIP_DIRS = ("docs/",)  # GitHub 頁面用的圖片，不放進下載檔


def main() -> int:
    version = re.search(r'^VERSION = "([^"]+)"', (ROOT / "app.py").read_text(encoding="utf-8"), re.M).group(1)
    files = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files"], cwd=ROOT, capture_output=True,
                           text=True, encoding="utf-8", check=True).stdout.splitlines()
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if dirty:
        print("提醒：有還沒存成版本（commit）的修改，打包的是資料夾裡目前的檔案。")
    # README 上方「下載」按鈕的連結，換成這一版的檔名
    readme = ROOT / "README.md"
    text = readme.read_text(encoding="utf-8")
    new = re.sub(r"releases/download/v[\d.]+/" + NAME + r"_v[\d.]+_", f"releases/download/v{version}/{NAME}_v{version}_", text)
    if new != text:
        readme.write_text(new, encoding="utf-8", newline="\n")
        print(f"README 的下載按鈕已改成 v{version}，記得存成版本（commit）。")
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    for osname, skip in (("windows", ONLY_MAC), ("mac", ONLY_WIN)):
        zp = out / f"{NAME}_v{version}_{osname}.zip"
        with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
            for f in files:
                if f in skip or f in SKIP or f.startswith(SKIP_DIRS):
                    continue
                info = zipfile.ZipInfo.from_file(ROOT / f, f)
                # Mac 解壓縮後，.command 要有「可執行」權限才能雙擊
                mode = 0o755 if f.endswith(".command") else 0o644
                info.external_attr = (0o100000 | mode) << 16
                info.create_system = 3  # 標示為 Unix 格式，Mac 才會套用上面的權限
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, (ROOT / f).read_bytes())
        with zipfile.ZipFile(zp) as z:
            names = z.namelist()
            bad = [n for n in names if z.read(n) != (ROOT / n).read_bytes()]
        print(f"{zp.name}：{len(names)} 個檔案，{zp.stat().st_size // 1024} KB" + (f"，內容不一致：{bad}" if bad else ""))
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
