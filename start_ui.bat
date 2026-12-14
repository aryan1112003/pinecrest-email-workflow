@echo off
REM Pinecrest email flows - double-click to open the web app in your browser.
REM Keep the black window open while you use the app; close it to stop.
cd /d "%~dp0"
where python >nul 2>nul || (echo Python is not installed. See SOP.md step 1. & pause & exit /b 1)
if not exist .env (copy .env.example .env >nul & echo Created .env - open it in Notepad, paste your API key, then run again. & notepad .env & pause & exit /b 1)
python -c "import anthropic, openai, dotenv" 2>nul || (echo Installing requirements, first run only... & python -m pip install -q -r requirements.txt)
python app.py
pause
