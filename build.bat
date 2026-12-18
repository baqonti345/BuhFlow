@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Сборка BuhFlow.exe ...
if not exist .venv ( py -3 -m venv .venv || python -m venv .venv )
call .venv\Scripts\activate.bat
pip install -r requirements.txt pyinstaller

pyinstaller --noconfirm --clean --onedir --name BuhFlow ^
  --add-data "app\static;app\static" ^
  --add-data "app\mapping_default.json;app" ^
  --add-data "app\hr_samples;app\hr_samples" ^
  --collect-all pypdfium2 ^
  --hidden-import uvicorn.logging --hidden-import uvicorn.loops.auto ^
  --hidden-import uvicorn.protocols.http.auto --hidden-import uvicorn.protocols.websockets.auto ^
  --hidden-import uvicorn.lifespan.on ^
  main.py

copy /y .env.example dist\BuhFlow\.env.example >nul
if exist .env copy /y .env dist\BuhFlow\.env >nul
echo.
echo Готово: папка dist\BuhFlow, запуск — BuhFlow.exe
pause
