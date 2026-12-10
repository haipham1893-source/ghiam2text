@echo off
cd /d "%~dp0"
echo === Cai dat Ghi Am - Text ===
set PY=
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY (python --version >nul 2>&1 && set "PY=python")
if not defined PY goto nopy
echo Dang dung Python:
%PY% --version
echo Dang tao moi truong rieng trong thu muc nay...
%PY% -m venv .venv
if errorlevel 1 goto err
echo Dang tai thu vien (faster-whisper, openpyxl), mat vai phut...
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install faster-whisper openpyxl
if errorlevel 1 goto err
echo.
echo CAI DAT XONG. Bam dup Chay.bat de chay phan mem.
pause
exit /b 0

:nopy
echo May chua co Python. Dang thu cai Python 3.12 cho rieng tai khoan nay, khong can quyen admin...
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
echo.
echo Neu cai Python thanh cong: DONG cua so nay, roi bam dup CaiDat.bat lan nua.
echo Neu loi: tai Python 3.12 tai python.org, khi cai chon "Add python.exe to PATH".
pause
exit /b 1

:err
echo.
echo CO LOI khi cai dat. Sep chup man hinh cua so nay gui em.
pause
exit /b 1
