@echo off
REM Pinecrest email flows - double-click to run on data\products.csv,
REM or drag a CSV file onto this icon to run on that file.
cd /d "%~dp0"
where python >nul 2>nul || (echo Python is not installed. See SOP.md step 1. & pause & exit /b 1)
if not exist .env (copy .env.example .env >nul & echo Created .env - open it in Notepad, paste your API key, then run again. & notepad .env & pause & exit /b 1)
python -c "import anthropic, openai, dotenv" 2>nul || (echo Installing requirements, first run only... & python -m pip install -q -r requirements.txt)
if "%~1"=="" (python run.py --open) else (python run.py --input "%~1" --open)
echo.
pause
