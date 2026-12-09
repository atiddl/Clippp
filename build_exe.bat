@echo off
REM Run from the project folder on Windows. Output: dist\YTClipper.exe
python -m venv .venv || goto :err
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller || goto :err
pyinstaller --onefile --name YTClipper --collect-all yt_dlp --collect-all faster_whisper --add-data "fonts;fonts" cli.py || goto :err
echo.
echo Built dist\YTClipper.exe  -  now copy ffmpeg.exe and ffprobe.exe next to it.
goto :eof
:err
echo Build failed.
exit /b 1
