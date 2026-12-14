@echo off
cd /d "%~dp0"
title GameTranslateTR - GPU OCR Hizlandirma (DirectML)
echo ======================================================
echo   GameTranslateTR - Ekran Karti (GPU) OCR Hizlandirma
echo   NVIDIA RTX / AMD / Intel (DirectX 12 DirectML)
echo ======================================================
echo.
if not exist ".venv\Scripts\python.exe" goto :no_venv
echo [1/3] Eski CPU onnxruntime kaldiriliyor...
".venv\Scripts\python.exe" -m pip uninstall -y onnxruntime onnxruntime-gpu
echo.
echo [2/3] GPU destekli onnxruntime-directml kuruluyor...
".venv\Scripts\python.exe" -m pip install --upgrade onnxruntime-directml
if errorlevel 1 goto :install_err
echo.
echo [3/3] GPU DirectML kontrol ediliyor...
".venv\Scripts\python.exe" -c "import onnxruntime as ort; p=ort.get_available_providers(); print('Kullanilabilir motorlar:', p); assert 'DmlExecutionProvider' in p, 'DmlExecutionProvider bulunamadi'"
if errorlevel 1 goto :verify_err
echo.
echo [BASARILI] Ekran karti (GPU DirectML) OCR hizlandirmasi aktif!
echo Uygulamada OCR Motoru olarak 'RapidOCR AI' secip kullanabilirsiniz.
echo.
pause
start "" ".venv\Scripts\pythonw.exe" main.py
exit /b 0

:no_venv
echo [HATA] Once kurulum_ve_baslat.bat dosyasini calistirip kurulumu tamamlayin.
pause
exit /b 1

:install_err
echo [HATA] onnxruntime-directml kurulamadi. Eski CPU surumu geri yukleniyor...
".venv\Scripts\python.exe" -m pip install onnxruntime
pause
exit /b 1

:verify_err
echo [UYARI] DirectML GPU algilanamadi, program yine de CPU ile sorunsuz calisir.
pause
exit /b 1
