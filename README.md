# Strata Cost Proxy

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A lightweight reverse proxy + real-time web dashboard for a [Strata](https://github.com/strata-cpp) LLM server (OpenAI-compatible API). It measures NVIDIA GPU power draw during generation, converts it into electricity cost, counts input/output tokens, and estimates their price — per session, all time, and per client IP.

![Dashboard](docs/dashboard.png)

## Features

- **Proxy** everything on port `47832` to Strata on `47831` — point any OpenAI-compatible client at `http://<host>:47832/v1`
- **Live GPU wattage** sampled every 0.25 s via `nvidia-smi` during each request (fallback value for non-NVIDIA setups)
- **Electricity cost** per request: `Вт × время → кВт·ч × тариф` (rate configurable)
- **Token cost** estimate with configurable ₽ per 1M input/output tokens
- **Streaming and non-streaming** requests supported (`stream_options.include_usage` is auto-injected for streams)
- **Dashboard** (dashboard UI is in Russian): session totals, all-time totals, per-IP breakdown, last 25 requests, refreshed every 1 s
- **Persistence**: every request is appended to `strata_usage_log.csv` and loaded back on startup

## Quick start

```
pip install -r requirements.txt
python strata_proxy.py
```

Open `http://127.0.0.1:47832` for the dashboard. Configs live in `%LOCALAPPDATA%\Strata\install\`.

### Launch example (`launch.bat`)

Make sure the `.bat` sits next to `strata_proxy.py`:

```bat
@echo off
echo Configs in %LOCALAPPDATA%\Strata\install\

:: 1. Launch Strata in a separate window
start "Strata Server" cmd /k ""c:\Strata\control\bin\strata.cmd" serve --profile "%LOCALAPPDATA%\Strata\install\strata-swift-iq2_xs.json" --host 0.0.0.0 --port 47831 --offline"

:: 2. Launch the Python proxy in a separate window
start "Strata Proxy" cmd /k "python strata_proxy.py"

:: 3. Wait 2 seconds for the proxy to come up, then open the dashboard in Chrome
timeout /t 2 /nobreak >nul
start chrome http://127.0.0.1:47832
start chrome http://127.0.0.1:47831
```

## Configuration

All settings are constants at the top of `strata_proxy.py`:

| Constant | Default | Meaning |
|---|---|---|
| `STRATA_URL` | `http://127.0.0.1:47831` | Strata server address |
| `PROXY_PORT` | `47832` | Proxy + dashboard port (bound to `0.0.0.0`) |
| `ELECTRICITY_RATE_PER_KWH` | `9.50` ₽ | Electricity tariff |
| `TOKEN_PRICE_IN_1M` / `TOKEN_PRICE_OUT_1M` | `50` / `150` ₽ | Price per 1M input / output tokens |
| `FALLBACK_WATTS` | `220` W | Power used when `nvidia-smi` is unavailable |

## Privacy notes

- The proxy **logs client IP addresses** and per-request usage into `strata_usage_log.csv` (gitignored). The `/api/stats` endpoint exposes this data to anyone who can reach port `47832` — keep it on a trusted LAN or put it behind auth.
- No API keys, tokens, or secrets are stored anywhere in this project.
- `launch.bat` uses `%LOCALAPPDATA%` so no personal Windows username is committed.

## Regenerating the screenshot

```
pip install selenium
python docs/generate_image.py
```

## License

[MIT](LICENSE)
