@echo off
chcp 65001 >nul
cd /d "%~dp0"
title ИИ-бухгалтер

if not exist .venv (
  echo Первый запуск: устанавливаю зависимости, это займёт пару минут...
  py -3 -m venv .venv || python -m venv .venv
  call .venv\Scripts\activate.bat
  python -m pip install --upgrade pip >nul
  pip install -r requirements.txt
) else (
  call .venv\Scripts\activate.bat
)
if not exist .env copy .env.example .env >nul
python main.py
pause
