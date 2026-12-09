@echo off
REM Run from the project folder. Output: dist\YTClipper.exe
pyinstaller --onefile --noconsole --name YTClipper ^
  --collect-all yt_dlp --collect-all faster_whisper ^
  --add-data "fonts;fonts" ^
  gui.py || goto :err
echo.
echo Done. dist\YTClipper.exe is ready.
echo Copy ffmpeg.exe and ffprobe.exe next to it before sharing.
goto :eof
:err
echo Build failed.
exit /b 1
