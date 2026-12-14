@echo off
cd /d "%~dp0"
title GameTranslateTR - Tek Tikla Tam Kurulum (Python 3.12 + GPU OCR)
echo ====================================================================
echo   GameTranslateTR - Tek Tikla Otomatik Kurulum Sihirbazi
echo   [1] Python 3.12.10 (Add to PATH)  [2] Program  [3] GPU OCR
echo ====================================================================
echo.

set "PY312_EXE="
set "PY312_USE_LAUNCHER=0"

echo [1/5] Python 3.12 kontrol ediliyor...
call :find_python312
if defined PY312_EXE goto :python_ready
if "%PY312_USE_LAUNCHER%"=="1" goto :python_ready

echo Python 3.12 bulunamadi. Resmi python-3.12.10-amd64.exe indiriliyor...
set "PY_URL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
set "PY_SETUP=%TEMP%\python-3.12.10-amd64.exe"
if exist "%PY_SETUP%" del /f /q "%PY_SETUP%" >nul 2>&1

curl.exe -L --fail --progress-bar "%PY_URL%" -o "%PY_SETUP%"
if exist "%PY_SETUP%" goto :run_py_setup

echo curl basarisiz oldu, PowerShell ile indiriliyor...
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '%PY_URL%' -OutFile '%PY_SETUP%'"
if not exist "%PY_SETUP%" goto :err_py_download

:run_py_setup
echo.
echo Python 3.12.10 kuruluyor (Add Python to PATH otomatik isaretli)...
echo Lutfen kurulum cubugu bitene kadar bekleyin...
"%PY_SETUP%" /passive InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_launcher=1 Include_test=0
set "PY_EXIT=%ERRORLEVEL%"
del /f /q "%PY_SETUP%" >nul 2>&1
if not "%PY_EXIT%"=="0" goto :err_py_install

call :find_python312
if defined PY312_EXE goto :python_ready
if "%PY312_USE_LAUNCHER%"=="1" goto :python_ready
goto :err_py_install

:python_ready
if defined PY312_EXE echo [OK] Python 3.12 hazir: %PY312_EXE%
if "%PY312_USE_LAUNCHER%"=="1" echo [OK] Python 3.12 hazir: py -3.12
echo.

echo [2/5] Sanal ortam (.venv) hazirlaniyor...
if not exist ".venv\Scripts\python.exe" goto :create_venv
".venv\Scripts\python.exe" -c "import sys; assert sys.version_info[:2]==(3,12)" >nul 2>&1
if errorlevel 1 goto :rebuild_venv
echo [OK] Mevcut .venv saglam.
goto :install_deps

:rebuild_venv
echo Eski veya bozuk .venv temizlenip Python 3.12 ile yeniden kuruluyor...
rmdir /s /q ".venv"

:create_venv
if "%PY312_USE_LAUNCHER%"=="1" goto :create_venv_py
"%PY312_EXE%" -m venv .venv
if errorlevel 1 goto :err_venv
goto :install_deps

:create_venv_py
py -3.12 -m venv .venv
if errorlevel 1 goto :err_venv

:install_deps
echo.
echo [3/5] GameTranslateTR kutuphaneleri kuruluyor (1-2 dakika surebilir)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :err_deps

echo Windows yerel OCR (Ingilizce + Japonca/Asya dilleri) destek paketleri kuruluyor...
".venv\Scripts\python.exe" -m pip install winrt-runtime winrt-Windows.Foundation winrt-Windows.Foundation.Collections winrt-Windows.Globalization winrt-Windows.Graphics.Imaging winrt-Windows.Media.Ocr winrt-Windows.Storage.Streams >nul 2>&1

echo.
echo [4/5] Ekran karti (GPU DirectML) OCR hizlandirmasi kuruluyor...
".venv\Scripts\python.exe" -m pip uninstall -y onnxruntime onnxruntime-gpu >nul 2>&1
".venv\Scripts\python.exe" -m pip install --upgrade onnxruntime-directml
if errorlevel 1 goto :fallback_cpu_ort
".venv\Scripts\python.exe" -c "import onnxruntime as o; assert 'DmlExecutionProvider' in o.get_available_providers()" >nul 2>&1
if errorlevel 1 goto :fallback_cpu_ort
echo [OK] GPU DirectML OCR hizlandirmasi aktif!
goto :create_shortcut

:fallback_cpu_ort
echo [BILGI] Bu cihazda DirectML GPU desteklenmiyor, CPU OCR yukleniyor...
".venv\Scripts\python.exe" -m pip install --upgrade onnxruntime

:create_shortcut
echo.
echo [5/5] Masaustu kisayolu olusturuluyor...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\GameTranslateTR.lnk'); $s.TargetPath = '%~dp0baslat.bat'; $s.WorkingDirectory = '%~dp0'; $s.Description = 'GameTranslateTR - Gercek Zamanli Oyun Cevirmeni'; $s.Save()" >nul 2>&1
echo.
echo ====================================================================
echo   KURULUM TAMAMLANDI! GameTranslateTR baslatiliyor...
echo   Sonraki acilislarda masaustundeki GameTranslateTR kisayolunu veya
echo   baslat.bat dosyasini kullanabilirsiniz.
echo ====================================================================
echo.
start "" ".venv\Scripts\pythonw.exe" main.py
timeout /t 4 >nul
exit /b 0

:find_python312
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" goto :fp_local
if exist "C:\Program Files\Python312\python.exe" goto :fp_prog
py -3.12 -c "import sys; assert sys.version_info[:2]==(3,12)" >nul 2>&1
if not errorlevel 1 goto :fp_launcher
python -c "import sys; assert sys.version_info[:2]==(3,12)" >nul 2>&1
if not errorlevel 1 goto :fp_path
exit /b 1

:fp_local
set "PY312_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
exit /b 0

:fp_prog
set "PY312_EXE=C:\Program Files\Python312\python.exe"
exit /b 0

:fp_launcher
set "PY312_USE_LAUNCHER=1"
exit /b 0

:fp_path
set "PY312_EXE=python"
exit /b 0

:err_py_download
echo [HATA] Python 3.12.10 indirilemedi. Internet baglantinizi kontrol edin.
pause
exit /b 1

:err_py_install
echo [HATA] Python 3.12.10 kurulumu tamamlanamadi.
echo Manuel indirmek icin: https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe
pause
exit /b 1

:err_venv
echo [HATA] Sanal ortam (.venv) olusturulamadi.
pause
exit /b 1

:err_deps
echo [HATA] Python paketleri kurulamadi. Internet baglantinizi kontrol edip tekrar deneyin.
pause
exit /b 1
