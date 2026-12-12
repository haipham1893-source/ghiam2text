@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Dong goi GhiAm2Text.exe (vo chay + ma phan mem trong app\) ===
.venv\Scripts\python.exe -m pip install pyinstaller customtkinter==5.2.2 pystray pillow playwright keyring
if errorlevel 1 goto err
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --windowed --name GhiAm2Text --icon ghiam2text.ico ^
  --add-data "ghiam2text.ico;." ^
  --add-data "ghiam2text.py;app_goc" --add-data "tu_dong.py;app_goc" --add-data "tu_dong_gui.py;app_goc" --add-data "robot_ucall.py;app_goc" --add-data "giao_dien.py;app_goc" ^
  --collect-all faster_whisper --collect-all ctranslate2 --collect-all onnxruntime --collect-all av ^
  --collect-all customtkinter --collect-all pystray --collect-all playwright --collect-all keyring ^
  --distpath dist --workpath build launcher.py
if errorlevel 1 goto err
echo.
echo XONG: dist\GhiAm2Text\GhiAm2Text.exe  (ma phan mem: dist\GhiAm2Text\app\ se tu tao khi mo lan dau)
pause
exit /b 0
:err
echo CO LOI khi dong goi.
pause
exit /b 1
