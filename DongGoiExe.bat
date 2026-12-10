@echo off
cd /d "%~dp0"
echo === Dong goi GhiAm2Text.exe ===
.venv\Scripts\python.exe -m pip install pyinstaller customtkinter==5.2.2 pystray pillow
if errorlevel 1 goto err
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --windowed --name GhiAm2Text --icon ghiam2text.ico --add-data "ghiam2text.ico;." --collect-all faster_whisper --collect-all ctranslate2 --collect-all onnxruntime --collect-all av --collect-all customtkinter --collect-all pystray --distpath dist --workpath build ghiam2text.py
if errorlevel 1 goto err
echo.
echo XONG: dist\GhiAm2Text\GhiAm2Text.exe
pause
exit /b 0
:err
echo CO LOI khi dong goi.
pause
exit /b 1
