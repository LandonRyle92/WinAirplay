@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === WinAirplay: instalacion ===
echo.

echo [1/4] Creando entorno virtual...
if not exist .venv (
  py -3.11 -m venv .venv || python -m venv .venv
)
if not exist .venv\Scripts\python.exe (
  echo ERROR: no pude crear el entorno. Revisa que Python este instalado.
  pause & exit /b 1
)

echo [2/4] Instalando dependencias...
.venv\Scripts\python.exe -m pip install --upgrade pip -q
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 ( echo ERROR instalando dependencias. & pause & exit /b 1 )

echo [3/4] Revisando ffmpeg...
where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo ffmpeg no esta instalado. Instalando con winget...
  winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
  echo Si se instalo, cierra y vuelve a abrir la terminal para que se reconozca.
) else (
  echo ffmpeg OK.
)

echo [4/4] Buscando HomePods en la red...
.venv\Scripts\python.exe homepod_bridge.py scan > scan_resultado.txt 2>&1
type scan_resultado.txt
echo.
echo === Listo. El resultado quedo en scan_resultado.txt ===
pause
