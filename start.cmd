@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Не найден Python 3.11+. Установите Python с python.org и повторите запуск.
  pause
  exit /b 1
)
if exist ".local\state.json" (
  python scripts\node.py start
) else (
  python scripts\node.py install --auto
)
if errorlevel 1 (
  echo Установка или запуск не удались. Проверьте сообщение выше и Docker Desktop.
  pause
  exit /b 1
)
python scripts\node.py trust
echo.
echo Готово. Открываю локальный Геоконтекст: https://geo-alpha.localhost:9443
start "" "https://geo-alpha.localhost:9443"
pause
