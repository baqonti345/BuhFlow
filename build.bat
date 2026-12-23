@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Сборка BuhFlow.exe ...
if not exist .venv ( py -3 -m venv .venv || python -m venv .venv )
call .venv\Scripts\activate.bat
pip install -r requirements.txt pyinstaller

pyinstaller --noconfirm --clean --onedir --name BuhFlow ^
  --icon NONE ^
  --add-data "app\static;app\static" ^
  --add-data "app\skills;app\skills" ^
  --add-data "app\mapping_default.json;app" ^
  --collect-all pypdfium2 ^
  --collect-data docx ^
  --collect-submodules tools ^
  --hidden-import uvicorn.logging --hidden-import uvicorn.loops.auto ^
  --hidden-import uvicorn.protocols.http.auto --hidden-import uvicorn.protocols.websockets.auto ^
  --hidden-import uvicorn.lifespan.on ^
  main.py
if errorlevel 1 ( echo Сборка не удалась & pause & exit /b 1 )

copy /y .env.example dist\BuhFlow\.env.example >nul
if exist .env ( copy /y .env dist\BuhFlow\.env >nul ) else ( copy /y .env.example dist\BuhFlow\.env >nul )
rem exe работает с теми же данными, что и запуск из исходников
>>dist\BuhFlow\.env echo.
>>dist\BuhFlow\.env echo BUH_DATA_DIR=%~dp0data
>>dist\BuhFlow\.env echo BUH_ROOT=%~dp0..

rem Ярлык на рабочем столе
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\BuhFlow.lnk'); $s.TargetPath='%~dp0dist\BuhFlow\BuhFlow.exe'; $s.WorkingDirectory='%~dp0dist\BuhFlow'; $s.Save()"

echo.
echo Готово: dist\BuhFlow\BuhFlow.exe, ярлык BuhFlow на рабочем столе
pause
