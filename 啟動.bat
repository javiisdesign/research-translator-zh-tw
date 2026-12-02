@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "HERE=%~dp0"
title 論文翻譯整理工具 Paper Translator
echo.
echo  ============================================================
echo   論文翻譯整理工具  Paper Translator
echo  ============================================================
echo   正在啟動，請稍候… (Starting...)
echo   程式位置：%CD%
echo.

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython

echo  [1/4] 檢查 Python 版本 (Checking Python)
%PY% --version
if errorlevel 1 goto nopython

if exist ".venv\Scripts\python.exe" goto install
echo.
echo  [2/4] 第一次使用：正在建立程式需要的執行環境，大約 1 到 3 分鐘，請不要關閉這個視窗。
echo        (First run: creating environment, this takes 1-3 minutes...)
%PY% -m venv .venv
if errorlevel 1 goto venvfail

:install
echo.
echo  [3/4] 檢查並安裝需要的套件，第一次會比較久（約 1 到 5 分鐘），請耐心等候… (Installing packages...)
".venv\Scripts\python.exe" tools\install_packages.py
if errorlevel 1 goto pipfail

echo.
echo  [4/4] 建立「開啟論文翻譯工具」 (Creating the launcher...)
rem 環境裝好之後才產生開啟用的小程式：用 Windows 內建的編譯器，嵌入「譯」字圖示。
rem 它會從自己所在的資料夾找程式，所以整個資料夾搬家後也能直接開啟。
set "CSC=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if not exist "%CSC%" set "CSC=%SystemRoot%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
set "LAUNCHER_OK=0"
if exist "%CSC%" "%CSC%" /nologo /target:winexe /codepage:65001 /optimize /win32icon:static\favicon.ico /out:"開啟論文翻譯工具.exe" /r:System.Windows.Forms.dll tools\launcher.cs >nul 2>nul && set "LAUNCHER_OK=1"
if "%LAUNCHER_OK%"=="1" goto launcherdone
rem 這台電腦沒有編譯器時，改建一般捷徑（資料夾搬家後要再執行一次 啟動.bat）
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=$env:HERE; $s=(New-Object -ComObject WScript.Shell).CreateShortcut($d+'開啟論文翻譯工具.lnk'); $s.TargetPath=$d+'.venv\Scripts\pythonw.exe'; $s.Arguments=[char]34+$d+'app.py'+[char]34; $s.WorkingDirectory=$d; $s.IconLocation=$d+'static\favicon.ico,0'; $s.Description='開啟論文翻譯整理工具'; $s.Save()"
:launcherdone
if "%LAUNCHER_OK%"=="1" if exist "開啟論文翻譯工具.lnk" del "開啟論文翻譯工具.lnk"

rem 不在這裡直接啟動工具（第一次啟動容易卡住，也會和使用者自己點開的重複），
rem 改成打開資料夾並選取「開啟論文翻譯工具」，請使用者雙擊它。
set "LAUNCHER=開啟論文翻譯工具.exe"
if not "%LAUNCHER_OK%"=="1" set "LAUNCHER=開啟論文翻譯工具.lnk"
start "" explorer /select,"%HERE%%LAUNCHER%"
echo.
echo  ============================================================
echo   準備完成！(Setup complete.)
echo.
echo   請到剛剛打開的資料夾，雙擊已經選取的：
echo.
echo        「開啟論文翻譯工具」（藍底「譯」字的圖示）
echo.
echo   工具會用你的預設瀏覽器打開。以後也是雙擊它開啟，
echo   不用再執行「啟動.bat」，也不會再出現這個黑色視窗。
echo   整個資料夾搬到別的地方之後，也一樣雙擊它就能開啟。
echo   (Double-click "開啟論文翻譯工具" in the folder to open the tool.)
echo  ============================================================
echo.
echo   看完後按任意鍵關閉這個視窗… (Press any key to close)
pause >nul
exit /b 0

:nopython
echo.
echo  [錯誤] 找不到 Python。(Python was not found.)
echo   請到 https://www.python.org/downloads/ 下載並安裝 Python 3.11 以上版本，
echo   安裝第一個畫面記得勾選「Add python.exe to PATH」，裝好後再雙擊一次這個檔案。
echo   瀏覽器會自動打開下載頁面。
start https://www.python.org/downloads/
pause
exit /b 1

:venvfail
echo.
echo  [錯誤] 無法建立執行環境，需要 Python 3.11 以上版本。
echo   (Could not create the Python environment. Python 3.11 or newer is required.)
pause
exit /b 1

:pipfail
echo.
echo  [錯誤] 套件安裝失敗，請確認網路連線正常後，再雙擊一次這個檔案。
echo   (Could not install packages. Please check your internet connection.)
pause
exit /b 1
