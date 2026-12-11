@echo off
chcp 65001 >nul
title L4Director Dev Server
echo ======================================
echo   L4Director - Clean Launch
echo ======================================
echo.

rem 清除宿主注入的 ELECTRON_RUN_AS_NODE，否则 electron 会以 Node 模式运行、前端打不开
set ELECTRON_RUN_AS_NODE=

rem 统一走编排脚本：清残留 -> 起后端 -> 起 Vite -> 起 Electron，三色日志台
cd /d "%~dp0"
node scripts\dev.mjs
pause
