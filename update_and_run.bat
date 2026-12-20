@echo off
rem ==========================================================================
rem  Trip planner: one click to get the latest code from GitHub and run it.
rem    Double-click: asks which branch (Enter keeps the current one).
rem    Or from a terminal:  update_and_run.bat r5r-engine
rem  It never throws away your own edits: if you changed files, it stops and says so.
rem ==========================================================================
setlocal EnableExtensions

rem Run from a temporary copy, so "git pull" can safely update this very file.
if /i not "%~1"=="__fromtemp" (
    copy /y "%~f0" "%TEMP%\trip_planner_update_and_run.bat" >nul
    "%TEMP%\trip_planner_update_and_run.bat" __fromtemp "%~dp0" %1
)

rem ---- settings ------------------------------------------------------------
rem Anaconda environment to run the app in (the one you use in Anaconda Prompt)
set "CONDA_ENV=tripplanner"
set "PORT=8050"

set "SCRIPT_DIR=%~2"
set "BRANCH=%~3"
title Trip planner

rem ---- find the repo -----------------------------------------------------
set "REPO="
if exist "%SCRIPT_DIR%.git" set "REPO=%SCRIPT_DIR%"
if not defined REPO if exist "%USERPROFILE%\trip-planner-v3\.git" set "REPO=%USERPROFILE%\trip-planner-v3\"
if not defined REPO goto :no_repo
cd /d "%REPO%"
echo Repo: %CD%

rem ---- find Git ----------------------------------------------------------
where git >nul 2>nul && goto :git_ok
if exist "%ProgramFiles%\Git\cmd\git.exe" set "PATH=%ProgramFiles%\Git\cmd;%PATH%"
if exist "%LOCALAPPDATA%\Programs\Git\cmd\git.exe" set "PATH=%LOCALAPPDATA%\Programs\Git\cmd;%PATH%"
where git >nul 2>nul || goto :no_git
:git_ok

rem ---- stop if there are local edits (never overwrite them) ----------------
set "CHANGES=0"
for /f %%c in ('git status --porcelain --untracked-files^=no ^| find /c /v ""') do set "CHANGES=%%c"
if not "%CHANGES%"=="0" goto :local_edits

rem ---- get the latest from GitHub ----------------------------------------
echo.
echo Getting the latest code from GitHub...
git fetch --all --prune
if errorlevel 1 goto :fail
for /f "delims=" %%b in ('git rev-parse --abbrev-ref HEAD') do set "CUR=%%b"
:ask_branch
if defined BRANCH goto :have_branch
echo.
echo Branches on GitHub:
git branch -r --format="   %%(refname:lstrip=2)" | findstr /v /c:"HEAD"
echo.
set /p "BRANCH=Branch to run, name only, e.g. r5r-engine (press Enter for %CUR%): "
if not defined BRANCH set "BRANCH=%CUR%"
:have_branch
git rev-parse --verify --quiet "origin/%BRANCH%" >nul 2>nul && goto :branch_ok
git rev-parse --verify --quiet "%BRANCH%" >nul 2>nul && goto :branch_ok
echo.
echo There's no branch called "%BRANCH%". Type one of the names listed above, e.g. nc-wide.
echo Durham or all of North Carolina is the next question, not this one.
set "BRANCH="
goto :ask_branch
:branch_ok
git checkout "%BRANCH%"
if errorlevel 1 goto :fail
git pull --ff-only
if errorlevel 1 goto :fail
echo.
echo Now on branch %BRANCH%:
git log -1 --format="   %%h  %%s  (%%cr)"

rem ---- Python: your Anaconda environment (like opening Anaconda Prompt) ------
set "CONDA_ROOT="
for %%d in ("%USERPROFILE%\anaconda3" "%USERPROFILE%\miniconda3" "%LOCALAPPDATA%\anaconda3" "%ProgramData%\anaconda3" "%ProgramData%\miniconda3") do if not defined CONDA_ROOT if exist "%%~d\Scripts\activate.bat" set "CONDA_ROOT=%%~d"
if not defined CONDA_ROOT goto :try_venv
if not exist "%CONDA_ROOT%\envs\%CONDA_ENV%\python.exe" goto :try_venv
call "%CONDA_ROOT%\Scripts\activate.bat" %CONDA_ENV%
if errorlevel 1 goto :no_python
echo Python: Anaconda environment %CONDA_ENV%
goto :python_ok
:try_venv
rem fallback: a .venv in the repo, only if it really has the app's packages
if not exist ".venv\Lib\site-packages\dash" goto :no_python
call ".venv\Scripts\activate.bat"
echo Python: .venv
:python_ok

rem ---- install packages only when something is missing or requirements.txt changed
set "REQHASH="
for /f "delims=" %%h in ('certutil -hashfile requirements.txt SHA256 ^| findstr /v ":"') do if not defined REQHASH set "REQHASH=%%h"
if not defined REQHASH set "REQHASH=unknown"
set "OLDHASH="
if exist ".requirements.installed" set /p OLDHASH=<".requirements.installed"
python -c "import importlib.util as u, sys; sys.exit(any(u.find_spec(m) is None for m in ['dash', 'dash_leaflet', 'geopandas', 'jpype', 'rasterio', 'shapely']))" || goto :install_packages
if "%REQHASH%"=="%OLDHASH%" goto :packages_ok
:install_packages
echo.
echo Checking Python packages, this can take a few minutes the first time...
python -m pip install -r requirements.txt
if errorlevel 1 goto :fail
> ".requirements.installed" echo %REQHASH%
:packages_ok

rem ---- which area: Durham (the usual) or all of North Carolina ---------------
set "REGION=durham"
if not exist "scripts\fetch_nc.py" goto :region_ok
echo.
set "AREA="
set /p "AREA=Area: press Enter for Durham, or type nc for all of North Carolina (needs 16 GB of RAM): "
if /i not "%AREA%"=="nc" goto :region_ok
echo.
echo Getting the North Carolina road map and bus schedules. The first time is a ~430 MB download
echo (10 to 30 minutes); after that it only downloads what changed.
python scripts\fetch_nc.py --map --schedules
if errorlevel 1 goto :fail
set "REGION=nc"
set "R5_MAX_MEMORY=6G"
rem the Durham access map page is built on the server; skip it here so your PC stays free
set "HEATMAP=0"
echo The first statewide start builds the street network: about 3 to 5 minutes.
:region_ok

rem ---- open the browser once the app answers, then run it -----------------
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 300;$i++){try{(New-Object Net.Sockets.TcpClient('127.0.0.1',%PORT%)).Close();Start-Process 'http://127.0.0.1:%PORT%';break}catch{Start-Sleep -Seconds 2}}"
echo.
echo Starting the trip planner on http://127.0.0.1:%PORT%
echo The browser opens by itself when it's ready. The first start after a data change takes about a minute.
echo Keep this window open while you use the app. Close it, or press Ctrl+C, to stop.
echo.
python app\app.py
echo.
echo The app stopped.
pause
exit /b 0

:no_repo
echo Could not find the trip planner repo. Put this file in the repo folder, or clone it to %USERPROFILE%\trip-planner-v3
pause
exit /b 1
:no_git
echo Git was not found. Install Git for Windows from https://git-scm.com/download/win and run this again.
pause
exit /b 1
:local_edits
echo.
echo You have edited files in this folder, so nothing was updated:
git status --short --untracked-files=no
echo.
echo Keep them:   git stash        (puts them aside; "git stash pop" brings them back)
echo Drop them:   git checkout -- .
echo Then run this again.
pause
exit /b 1
:no_python
echo Could not find the Anaconda environment %CONDA_ENV%.
echo Open this file in Notepad and change CONDA_ENV near the top to your environment's name
echo (Anaconda Prompt: conda env list shows the names).
pause
exit /b 1
:fail
echo.
echo Something went wrong above. Nothing was deleted; scroll up for the message.
pause
exit /b 1
