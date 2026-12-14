@echo off
title GameTranslateTR - Kurulum ve Baslatma
cd /d "%~dp0"

echo ============================================================
echo   GameTranslateTR - Gercek Zamanli Tam Ekran Oyun Cevirmeni
echo ============================================================
echo.

set "PY_CMD="

py -3.12 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3.12"
if not "%PY_CMD%"=="" goto :found_python

py -3 --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=py -3"
if not "%PY_CMD%"=="" goto :found_python

python --version >nul 2>&1
if not errorlevel 1 set "PY_CMD=python"
if not "%PY_CMD%"=="" goto :found_python

for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
    if exist "%%D\python.exe" set "PY_CMD=%%D\python.exe"
)
if not "%PY_CMD%"=="" goto :found_python

goto :no_python

:found_python
echo Bulunan Python:
if exist "%PY_CMD%" (
    "%PY_CMD%" --version
) else (
    %PY_CMD% --version
)
echo.

if not exist ".venv\Scripts\python.exe" goto :create_venv
".venv\Scripts\python.exe" --version >nul 2>&1
if not errorlevel 1 goto :install_pkgs

echo [UYARI] Mevcut .venv eski/silinmis bir Python surumune bagli; temizlenip yeniden olusturuluyor...
rmdir /s /q ".venv"

:create_venv
echo [1/4] Sanal ortam (.venv) olusturuluyor...
if exist "%PY_CMD%" (
    "%PY_CMD%" -m venv .venv
) else (
    %PY_CMD% -m venv .venv
)
if errorlevel 1 goto :venv_error

:install_pkgs
echo [2/4] Temel kutuphaneler ve AI OCR motoru yukleniyor (ilk seferde 1-2 dk surebilir)...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :pip_error

echo.
echo [3/4] Opsiyonel Windows hizlandiricilari deneniyor (dxcam + Windows OCR)...
".venv\Scripts\python.exe" -m pip install dxcam >nul 2>&1
".venv\Scripts\python.exe" -m pip install winrt-runtime winrt-Windows.Globalization winrt-Windows.Graphics.Imaging winrt-Windows.Media.Ocr winrt-Windows.Storage.Streams >nul 2>&1

echo.
echo [4/4] GameTranslateTR baslatiliyor...
echo.
".venv\Scripts\python.exe" main.py
if errorlevel 1 goto :run_error
goto :eof

:no_python
echo [HATA] Python bulunamadi veya calistirilamadi!
echo Cozum: Python kurulumunu tekrar acip Modify -^> Add Python to environment variables secin.
echo.
pause
exit /b 1

:venv_error
echo [HATA] Sanal ortam (.venv) olusturulamadi.
echo.
pause
exit /b 1

:pip_error
echo.
echo [HATA] Paketler yuklenirken sorun olustu. Yukaridaki hata mesajini okuyun.
echo Not: Python 3.13/3.14/3.15 kurduysaniz bazi AI paketleri henuz uyumlu olmayabilir; Python 3.12 onerilir.
echo.
pause
exit /b 1

:run_error
echo.
echo [HATA] Program calisirken bir hata ile kapandi. Yukaridaki hatayi inceleyin.
echo.
pause
exit /b 1
