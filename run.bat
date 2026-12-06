@echo off
chcp 65001 >nul
set "PY=E:\ai\mahjong_backup_20261205_2143\.venv\python.exe"
if not exist "%PY%" set "PY=D:\Anaconda\envs\gbfr\python.exe"
if not exist "%PY%" set "PY=python"

netstat -ano | findstr ":8765" >nul
if errorlevel 1 (
  start "MahjongAna Server" /D "%~dp0" "%PY%" "server.py" --port 8765
  timeout /t 2 /nobreak >nul
) else (
  echo 服务已在运行，直接打开网页。
)
start "" "http://127.0.0.1:8765/"
echo 已打开 http://127.0.0.1:8765/ ；关闭服务请关闭「MahjongAna Server」窗口。
pause
