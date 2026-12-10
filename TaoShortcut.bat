@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0TaoShortcut.ps1"
echo.
echo Xong. Tren Desktop co icon "Ghi Am - Text". Chuot phai vao icon, chon "Pin to taskbar" (hoac Show more options ^> Pin to taskbar).
pause
