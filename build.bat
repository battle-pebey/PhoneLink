@echo off
echo Installing requirements...
py -m pip install -r requirements.txt pyinstaller || goto :err
echo Building PhoneLink.exe...
py -m PyInstaller --onefile --windowed --name PhoneLink --icon icon.ico --add-data "web;web" --collect-all vgamepad --collect-all qrcode --hidden-import mss --hidden-import mss.windows app.py || goto :err
echo.
echo Done: dist\PhoneLink.exe
pause
exit /b 0
:err
echo Build failed. Make sure Python 3.12 is installed with "Add to PATH" ticked.
pause
