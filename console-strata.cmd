echo Configs in c:\Users\Admin2\AppData\Local\Strata\install\


@echo off
call "c:\Strata\control\bin\strata.cmd" serve --profile "C:\Users\Admin2\AppData\Local\Strata\install\strata-swift-iq2_xs.json" --host 0.0.0.0 --port 47831 --offline


pause
