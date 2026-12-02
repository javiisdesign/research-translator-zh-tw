"""啟動.bat 第 3 步：一個一個安裝工具需要的套件，顯示是哪個套件、做什麼用，以及進度條。"""
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 套件名稱 → 中文說明（requirements.txt 裡沒列在這裡的，也會照樣安裝）
WHAT = {
    "pymupdf": "PyMuPDF：讀取論文 PDF、排出中文版 PDF（檔案最大，約 20 MB）",
    "flask": "Flask：在你的電腦上提供工具的操作畫面",
    "httpx": "httpx：下載論文連結、連線到 ChatGPT／Gemini",
    "anthropic": "anthropic：連線到 Claude（API 金鑰方式，會連同幾個相關套件一起裝）",
}
ORDER = ["pymupdf", "flask", "httpx", "anthropic"]
BAR = 24


def requirements() -> list[str]:
    reqs = []
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#")[0].strip()
        if line:
            reqs.append(line)
    name = lambda r: re.split(r"[<>=!~\[; ]", r, maxsplit=1)[0].lower()
    reqs.sort(key=lambda r: ORDER.index(name(r)) if name(r) in ORDER else len(ORDER))
    return [(name(r), r) for r in reqs]


def bar(done: float, total: int) -> str:
    n = int(BAR * done / total)
    return "█" * n + "░" * (BAR - n)


def main() -> int:
    reqs = requirements()
    total = len(reqs)
    print("        需要的套件：")
    for i, (n, _) in enumerate(reqs, 1):
        print(f"          {i}. {WHAT.get(n, n)}")
    print()
    for i, (n, spec) in enumerate(reqs):
        label = WHAT.get(n, n).split("：")[0]
        proc = subprocess.Popen(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", spec],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        out: list[str] = []
        t = threading.Thread(target=lambda: out.extend(proc.stdout), daemon=True)
        t.start()
        start = time.time()
        spin = "|/-\\"
        k = 0
        while proc.poll() is None:
            sec = int(time.time() - start)
            # 每個套件裝的時候，進度條在這一格裡慢慢往前，讓人知道沒有當掉
            part = min(0.9, sec / 40)
            msg = f"\r        [{bar(i + part, total)}] {i + 1}/{total} 安裝 {label} {spin[k % 4]} {sec} 秒   "
            sys.stdout.write(msg)
            sys.stdout.flush()
            k += 1
            time.sleep(0.25)
        t.join(timeout=2)
        sec = int(time.time() - start)
        if proc.returncode != 0:
            print(f"\r        [{bar(i, total)}] {i + 1}/{total} {label} 安裝失敗          ")
            print("".join(out[-15:]))
            return 1
        print(f"\r        [{bar(i + 1, total)}] {i + 1}/{total} {label} 完成（{sec} 秒）          ")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
