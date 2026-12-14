@echo off
chcp 65001 >nul
title Carousel Bot
cd /d "%~dp0"

echo.
echo ================================================
echo            Telegram Carousel Bot
echo ================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [X] Python is NOT installed.
    echo     Download it from: https://python.org/downloads
    echo     IMPORTANT: check "Add Python to PATH" during install.
    echo.
    pause
    exit /b 1
)

if not exist ".env" (
    echo [X] .env file not found.
    echo.
    echo     Create a file named  .env  next to this file
    echo     and put this line inside it:
    echo.
    echo         BOT_TOKEN=123456:ABCDEF....
    echo.
    pause
    exit /b 1
)

findstr /B /C:"BOT_TOKEN=" .env >nul
if errorlevel 1 (
    echo [X] BOT_TOKEN is missing inside .env
    echo     Open .env and add:  BOT_TOKEN=your_token_here
    echo.
    pause
    exit /b 1
)

echo [1/3] Installing requirements...
python -m pip install --quiet --disable-pip-version-check -r requirements.txt

echo [2/3] Starting bot...
echo.
echo     Keep this window OPEN. Closing it stops the bot.
echo.

:loop
python bot.py
echo.
echo [!] Bot stopped. Restarting in 10 seconds... (press Ctrl+C to quit)
timeout /t 10 >nul
goto loop
