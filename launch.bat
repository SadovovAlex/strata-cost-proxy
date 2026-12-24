@echo off
echo Configs in c:\Users\Admin2\AppData\Local\Strata\install\

:: 1. Запускаем Strata немедленно в отдельном окне и не ждем её завершения
start "Strata Server" cmd /k "call "c:\Strata\control\bin\strata.cmd" serve --profile "C:\Users\Admin2\AppData\Local\Strata\install\strata-swift-iq2_xs.json" --host 0.0.0.0 --port 47831 --offline"

:: 2. Пока Strata грузится в соседнем окне, здесь идет отсчет 60 секунд
echo Waiting 60 seconds for Strata to initialize...
timeout /t 60 /nobreak

:: 3. Запускаем Python-прокси в отдельном окне
start "Strata Proxy" cmd /k "python strata_proxy.py"

:: 4. Ждем 2 секунды и открываем вкладки в Chrome
timeout /t 2 /nobreak >nul
start chrome http://127.0.0.1:47832
start chrome http://127.0.0.1:47831
