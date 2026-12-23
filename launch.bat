@echo off
echo Configs in %LOCALAPPDATA%\Strata\install\

:: 1. Launch Strata in a separate window
start "Strata Server" cmd /k ""c:\Strata\control\bin\strata.cmd" serve --profile "%LOCALAPPDATA%\Strata\install\strata-swift-iq2_xs.json" --host 0.0.0.0 --port 47831 --offline"

:: 2. Launch the Python proxy in a separate window (make sure this .bat sits next to strata_proxy.py)
start "Strata Proxy" cmd /k "python strata_proxy.py"

:: 3. Wait 2 seconds for the proxy to come up, then open the dashboard in Chrome
timeout /t 2 /nobreak >nul
start chrome http://127.0.0.1:47832
start chrome http://127.0.0.1:47831
