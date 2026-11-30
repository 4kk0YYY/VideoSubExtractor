@echo off
cd /d "%~dp0"
REM rapidocr depends on opencv-python; keep only the headless build to avoid bundling OpenCV twice.
".venv\Scripts\python.exe" -m pip uninstall -y -q opencv-python
".venv\Scripts\pyinstaller.exe" --noconfirm --clean --onefile --windowed ^
  --name VideoSubExtractor --icon icon.ico ^
  --collect-data rapidocr_onnxruntime --collect-all tkinterdnd2 ^
  --exclude-module matplotlib --exclude-module PyQt5 --exclude-module torch ^
  app.py
echo.
echo Output: dist\VideoSubExtractor.exe
pause
