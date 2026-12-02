#!/bin/bash
# 論文翻譯整理工具：Mac 第一次安裝（在 Finder 裡雙擊執行）
cd "$(dirname "$0")" || exit 1
HERE="$(pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:$PATH"
printf '\033]0;論文翻譯整理工具\007'

pause_exit() {
  echo
  read -n 1 -s -r -p "  看完後按任意鍵關閉這個視窗… (Press any key to close)"
  echo
  exit "$1"
}

echo
echo " ============================================================"
echo "  論文翻譯整理工具  Paper Translator（Mac 版）"
echo " ============================================================"
echo "  正在啟動，請稍候… (Starting...)"
echo "  程式位置：$HERE"
echo

# [1/4] 找 Python 3.11 以上（不用系統內建的 /usr/bin/python3：版本太舊，沒裝開發工具時還會跳出安裝視窗）
find_py() {
  hash -r
  PY=""
  for c in python3.13 python3.12 python3.11 python3.14 python3; do
    p="$(command -v "$c" 2>/dev/null)" || continue
    [ "$p" = "/usr/bin/python3" ] && continue
    if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$p"; return
    fi
  done
}
find_py
if [ -z "$PY" ]; then
  # 沒有的話：下載 python.org 官方的 Python 3.13 安裝程式並打開
  echo "  [1/4] 這台 Mac 還沒有 Python 3.11 以上，正在下載 Python 3.13 官方安裝程式…"
  echo "        (Python not found. Downloading the official Python 3.13 installer...)"
  PKG=""
  for v in $(curl -fsSL https://www.python.org/ftp/python/ | grep -o '3\.13\.[0-9]*/' | tr -d / | sort -u -t. -k3 -rn); do
    u="https://www.python.org/ftp/python/$v/python-$v-macos11.pkg"
    if curl -fsIL "$u" >/dev/null 2>&1; then
      PKG="$(mktemp -d)/python-$v-macos11.pkg"
      curl -fL --progress-bar -o "$PKG" "$u" || PKG=""
      break
    fi
  done
  if [ -n "$PKG" ]; then
    open "$PKG"
    echo
    echo "  已經打開 Python 安裝程式：請依畫面按「繼續」「同意」「安裝」，並輸入這台 Mac 的密碼。"
    echo "  安裝完成後（出現「安裝成功」），回到這個視窗按任意鍵繼續。"
    read -n 1 -s -r
    echo
    find_py
  fi
fi
if [ -z "$PY" ]; then
  echo "  [錯誤] 沒辦法自動安裝 Python。(Could not install Python automatically.)"
  echo "   請到 https://www.python.org/downloads/macos/ 下載「macOS 64-bit universal2 installer」安裝，"
  echo "   裝好後再雙擊一次這個檔案。瀏覽器會自動打開下載頁面。"
  open "https://www.python.org/downloads/macos/"
  pause_exit 1
fi
echo "  [1/4] 檢查 Python 版本 (Checking Python)"
"$PY" --version

# [2/4] 建立執行環境
if [ ! -x ".venv/bin/python" ]; then
  echo
  echo "  [2/4] 第一次使用：正在建立程式需要的執行環境，大約 1 到 3 分鐘，請不要關閉這個視窗。"
  echo "        (First run: creating environment, this takes 1-3 minutes...)"
  if ! "$PY" -m venv .venv; then
    echo "  [錯誤] 無法建立執行環境，需要 Python 3.11 以上版本。"
    pause_exit 1
  fi
fi

# [3/4] 安裝套件
echo
echo "  [3/4] 檢查並安裝需要的套件，第一次會比較久（約 1 到 5 分鐘），請耐心等候… (Installing packages...)"
if ! ./.venv/bin/python tools/install_packages.py; then
  echo
  echo "  [錯誤] 套件安裝失敗，請確認網路連線正常後，再雙擊一次這個檔案。"
  pause_exit 1
fi

# [4/4] 用 Mac 內建的 osacompile 做一個「開啟論文翻譯工具」小程式：
# 它會從自己所在的資料夾找程式，所以整個資料夾搬家後也能直接開啟。
echo
echo "  [4/4] 建立「開啟論文翻譯工具」 (Creating the launcher...)"
APP="開啟論文翻譯工具.app"
rm -rf "$APP"
if osacompile -o "$APP" \
  -e 'set here to POSIX path of ((path to me as text) & "::")' \
  -e 'do shell script "cd " & quoted form of here & " && nohup ./.venv/bin/python app.py --log >/dev/null 2>&1 &"' >/dev/null 2>&1; then
  # 換成「譯」字圖示
  T="$(mktemp -d)"; S="$T/icon.iconset"; mkdir -p "$S"
  for z in 16 32 128 256 512; do
    sips -z $z $z static/icon-512.png --out "$S/icon_${z}x${z}.png" >/dev/null 2>&1
    sips -z $((z*2)) $((z*2)) static/icon-512.png --out "$S/icon_${z}x${z}@2x.png" >/dev/null 2>&1
  done
  iconutil -c icns "$S" -o "$APP/Contents/Resources/applet.icns" >/dev/null 2>&1
  rm -rf "$T"; touch "$APP"
  LAUNCHER="$APP"
else
  # 少數情況做不出小程式時，改成一個雙擊就能開啟的指令檔
  LAUNCHER="開啟論文翻譯工具.command"
  printf '#!/bin/bash\ncd "$(dirname "$0")" && nohup ./.venv/bin/python app.py --log >/dev/null 2>&1 &\nsleep 1\n' > "$LAUNCHER"
  chmod +x "$LAUNCHER"
fi

# 不在這裡直接啟動工具，改成打開資料夾並選取「開啟論文翻譯工具」，請使用者雙擊它
open -R "$HERE/$LAUNCHER"
echo
echo " ============================================================"
echo "  準備完成！(Setup complete.)"
echo
echo "  請到剛剛打開的 Finder 視窗，雙擊已經選取的："
echo
echo "       「開啟論文翻譯工具」（藍底「譯」字的圖示）"
echo
echo "  工具會用你的預設瀏覽器打開。以後也是雙擊它開啟，"
echo "  不用再執行「啟動.command」，也不會再出現這個終端機視窗。"
echo "  整個資料夾搬到別的地方之後，也一樣雙擊它就能開啟。"
echo "  可以把它拖到 Dock 上，以後從 Dock 開啟更方便。"
echo " ============================================================"
pause_exit 0
