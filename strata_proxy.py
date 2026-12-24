import asyncio
import csv
import json
import os
import subprocess
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse

# ================= НАСТРОЙКИ =================
STRATA_URL = "http://127.0.0.1:47831"  # Адрес сервера Strata
PROXY_PORT = 47832                     # Порт прокси и веб-дашборда (0.0.0.0)

# Тариф на электроэнергию (руб. за 1 кВт·ч)
ELECTRICITY_RATE_PER_KWH = 9.50
# Резервная мощность (Вт), если не NVIDIA или nvidia-smi недоступен
FALLBACK_WATTS = 220.0

# Условная стоимость токенов (руб. за 1 000 000 токенов)
TOKEN_PRICE_IN_1M = 50.0
TOKEN_PRICE_OUT_1M = 150.0

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "strata_usage_log.csv")
# =============================================


def make_empty_stats():
    return {
        "requests": 0,
        "in_tokens": 0,
        "out_tokens": 0,
        "kwh": 0.0,
        "power_cost": 0.0,
        "token_cost": 0.0,
    }


state = {
    "active_requests": 0,
    "all_time": make_empty_stats(),  # История + текущий запуск
    "session": make_empty_stats(),   # Только текущий запуск
    "by_day": {},
    "by_ip": {},
    "recent": deque(maxlen=25),
}


def update_day_stat(date_str: str, in_tok: int, out_tok: int, kwh: float, p_cost: float, t_cost: float):
    if not date_str:
        return
    day_stat = state["by_day"].setdefault(
        date_str, {"requests": 0, "tokens": 0, "kwh": 0.0, "power_cost": 0.0, "token_cost": 0.0}
    )
    day_stat["requests"] += 1
    day_stat["tokens"] += in_tok + out_tok
    day_stat["kwh"] += kwh
    day_stat["power_cost"] += p_cost
    day_stat["token_cost"] += t_cost


def load_history():
    """Подгружает накопленную статистику из CSV-файла при старте."""
    if not os.path.isfile(LOG_FILE):
        return
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f, delimiter=";")
            for row in reader:
                state["all_time"]["requests"] += 1
                ip = row.get("IP_клиента", "unknown")
                sec = float(row.get("Длительность_сек", 0) or 0)
                watts = float(row.get("Средняя_мощность_Вт", 0) or 0)
                kwh = float(row.get("Расход_кВтч", 0) or 0)
                in_tok = int(row.get("Вх_токены", 0) or 0)
                out_tok = int(row.get("Исх_токены", 0) or 0)
                p_cost = float(row.get("Цена_света_руб", 0) or 0)
                t_cost = float(row.get("Цена_токенов_руб", 0) or 0)

                state["all_time"]["in_tokens"] += in_tok
                state["all_time"]["out_tokens"] += out_tok
                state["all_time"]["kwh"] += kwh
                state["all_time"]["power_cost"] += p_cost
                state["all_time"]["token_cost"] += t_cost

                raw_time = row.get("Время", "").strip()
                if " " in raw_time:
                    date_part, short_time = raw_time.split(" ", 1)
                    update_day_stat(date_part, in_tok, out_tok, kwh, p_cost, t_cost)
                else:
                    short_time = raw_time

                ip_stat = state["by_ip"].setdefault(
                    ip, {"requests": 0, "tokens": 0, "power_cost": 0.0, "token_cost": 0.0}
                )
                ip_stat["requests"] += 1
                ip_stat["tokens"] += in_tok + out_tok
                ip_stat["power_cost"] += p_cost
                ip_stat["token_cost"] += t_cost

                state["recent"].appendleft({
                    "id": state["all_time"]["requests"],
                    "time": short_time,
                    "ip": ip,
                    "sec": round(sec, 2),
                    "watts": round(watts, 1),
                    "in_tok": in_tok,
                    "out_tok": out_tok,
                    "power_cost": round(p_cost, 4),
                    "token_cost": round(t_cost, 4),
                })
    except Exception as e:
        print(f"Не удалось загрузить историю из {LOG_FILE}: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_history()
    yield


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_gpu_watts() -> float:
    """Читает текущее энергопотребление GPU NVIDIA через nvidia-smi."""
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=power.draw", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        ).decode("utf-8").strip()
        watts = sum(float(x) for x in out.splitlines() if x.strip() and "[N/A]" not in x)
        return watts if watts > 0 else FALLBACK_WATTS
    except Exception:
        return FALLBACK_WATTS


async def monitor_power(stop_event: asyncio.Event, samples: list):
    """Фоновый замер мощности каждые 0.25 сек во время генерации."""
    while not stop_event.is_set():
        samples.append(get_gpu_watts())
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=0.25)
        except asyncio.TimeoutError:
            pass


def format_tokens_console(n: int) -> str:
    """Форматирует токены для вывода в консоль."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    return str(n)


def record_stats(client_ip: str, elapsed_sec: float, avg_watts: float, in_tok: int, out_tok: int):
    kwh = (avg_watts / 1000.0) * (elapsed_sec / 3600.0)
    power_cost = kwh * ELECTRICITY_RATE_PER_KWH
    token_cost = (in_tok / 1_000_000 * TOKEN_PRICE_IN_1M) + (out_tok / 1_000_000 * TOKEN_PRICE_OUT_1M)
    now = datetime.now()
    now_str = now.strftime("%H:%M:%S")
    date_str = now.strftime("%Y-%m-%d")

    for bucket in (state["all_time"], state["session"]):
        bucket["requests"] += 1
        bucket["in_tokens"] += in_tok
        bucket["out_tokens"] += out_tok
        bucket["kwh"] += kwh
        bucket["power_cost"] += power_cost
        bucket["token_cost"] += token_cost

    update_day_stat(date_str, in_tok, out_tok, kwh, power_cost, token_cost)

    ip_stat = state["by_ip"].setdefault(
        client_ip, {"requests": 0, "tokens": 0, "power_cost": 0.0, "token_cost": 0.0}
    )
    ip_stat["requests"] += 1
    ip_stat["tokens"] += in_tok + out_tok
    ip_stat["power_cost"] += power_cost
    ip_stat["token_cost"] += token_cost

    req_id = state["all_time"]["requests"]
    state["recent"].appendleft({
        "id": req_id,
        "time": now_str,
        "ip": client_ip,
        "sec": round(elapsed_sec, 2),
        "watts": round(avg_watts, 1),
        "in_tok": in_tok,
        "out_tok": out_tok,
        "power_cost": round(power_cost, 4),
        "token_cost": round(token_cost, 4),
    })

    print(
        f"[{now_str} | {client_ip}] #{req_id} | {elapsed_sec:.2f}с | "
        f"{avg_watts:.1f} Вт | {format_tokens_console(in_tok)}+{format_tokens_console(out_tok)} ток. | "
        f"Свет: {power_cost:.2f} ₽ | Токены: {token_cost:.2f} ₽"
    )

    file_exists = os.path.isfile(LOG_FILE)
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter=";")
        if not file_exists:
            writer.writerow([
                "Время", "IP_клиента", "Длительность_сек", "Средняя_мощность_Вт",
                "Расход_кВтч", "Вх_токены", "Исх_токены", "Цена_света_руб", "Цена_токенов_руб"
            ])
        writer.writerow([
            now.strftime("%Y-%m-%d %H:%M:%S"), client_ip,
            round(elapsed_sec, 2), round(avg_watts, 1), round(kwh, 6),
            in_tok, out_tok, round(power_cost, 4), round(token_cost, 4)
        ])


def get_last_7_days_stats() -> list:
    """Возвращает список статистики по дням за последние 7 дней (включая сегодняшний)."""
    weekdays = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    today = datetime.now().date()
    result = []
    for i in range(7):
        day = today - timedelta(days=i)
        key = day.strftime("%Y-%m-%d")
        st = state["by_day"].get(key, {"requests": 0, "tokens": 0, "kwh": 0.0, "power_cost": 0.0, "token_cost": 0.0})
        if i == 0:
            label = f"{day.strftime('%d.%m.%Y')} (Сегодня, {weekdays[day.weekday()]})"
        elif i == 1:
            label = f"{day.strftime('%d.%m.%Y')} (Вчера, {weekdays[day.weekday()]})"
        else:
            label = f"{day.strftime('%d.%m.%Y')} ({weekdays[day.weekday()]})"
        result.append({
            "date": key,
            "label": label,
            "requests": st["requests"],
            "tokens": st["tokens"],
            "kwh": st["kwh"],
            "power_cost": st["power_cost"],
            "token_cost": st["token_cost"],
        })
    return result


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Strata LLM — Мониторинг и Стоимость</title>
<style>
  :root { --bg: #0f172a; --card: #1e293b; --text: #f8fafc; --muted: #94a3b8; --accent: #38bdf8; --green: #4ade80; --amber: #fbbf24; }
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: system-ui, -apple-system, sans-serif; }
  body { background: var(--bg); color: var(--text); padding: 24px; max-width: 1200px; margin: 0 auto; }
  header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 24px; flex-wrap: wrap; gap: 12px; }
  h1 { font-size: 1.4rem; font-weight: 700; }
  .badge { padding: 6px 12px; border-radius: 999px; font-size: 0.85rem; font-weight: 600; background: #1e293b; border: 1px solid #334155; }
  .badge.active { background: rgba(74, 222, 128, 0.15); color: var(--green); border-color: var(--green); }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; margin-bottom: 20px; }
  .card { background: var(--card); padding: 18px; border-radius: 12px; border: 1px solid #334155; }
  .card .label { color: var(--muted); font-size: 0.85rem; margin-bottom: 6px; }
  .card .val { font-size: 1.65rem; font-weight: 700; }
  .card .sub { color: var(--muted); font-size: 0.8rem; margin-top: 4px; }
  h2 { font-size: 1.05rem; margin: 20px 0 12px; color: var(--muted); }
  .table-wrap { background: var(--card); border-radius: 12px; border: 1px solid #334155; overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 0.9rem; }
  th, td { padding: 12px 14px; text-align: left; border-bottom: 1px solid #334155; }
  th { color: var(--muted); font-weight: 600; background: rgba(15, 23, 42, 0.4); }
  tr:last-child td { border-bottom: none; }
  .num { text-align: right; font-variant-numeric: tabular-nums; }
  .green { color: var(--green); }
  .amber { color: var(--amber); }
  .blue { color: var(--accent); }
  .muted-row td { color: var(--muted); }
</style>
</head>
<body>
  <header>
    <h1>Strata LLM — Счётчик потребления</h1>
    <div>
      <span id="gpu-badge" class="badge">GPU: -- Вт</span>
      <span id="status-badge" class="badge">Ожидание</span>
    </div>
  </header>

  <h2>Текущий запуск (с момента старта скрипта)</h2>
  <div class="grid">
    <div class="card">
      <div class="label">Свет (текущий запуск)</div>
      <div class="val green" id="ses-power-cost">0.00 ₽</div>
      <div class="sub" id="ses-kwh-val">Расход: 0.00000 кВт·ч</div>
    </div>
    <div class="card">
      <div class="label">Токены в рублях (текущий)</div>
      <div class="val amber" id="ses-token-cost">0.00 ₽</div>
      <div class="sub" id="ses-req-count">Запросов: 0</div>
    </div>
    <div class="card">
      <div class="label">Токенов за запуск</div>
      <div class="val blue" id="ses-total-tokens">0</div>
      <div class="sub" id="ses-io-tokens">0 вх / 0 исх</div>
    </div>
    <div class="card">
      <div class="label">Мощность GPU сейчас</div>
      <div class="val" id="live-watts">0 Вт</div>
      <div class="sub">Обновление каждую 1 сек</div>
    </div>
  </div>

  <h2>За всё время (прошлые запуски + текущий)</h2>
  <div class="grid">
    <div class="card">
      <div class="label">Свет (всего)</div>
      <div class="val green" id="all-power-cost">0.00 ₽</div>
      <div class="sub" id="all-kwh-val">Расход: 0.00000 кВт·ч</div>
    </div>
    <div class="card">
      <div class="label">Токены в рублях (всего)</div>
      <div class="val amber" id="all-token-cost">0.00 ₽</div>
      <div class="sub" id="all-req-count">Запросов: 0</div>
    </div>
    <div class="card">
      <div class="label">Всего токенов</div>
      <div class="val blue" id="all-total-tokens">0</div>
      <div class="sub" id="all-io-tokens">0 вх / 0 исх</div>
    </div>
    <div class="card">
      <div class="label">Только прошлые запуски</div>
      <div class="val" id="prev-power-cost">0.00 ₽</div>
      <div class="sub" id="prev-token-cost">Токены: 0.00 ₽ · Запр: 0</div>
    </div>
  </div>

  <h2>Расходы по дням за неделю</h2>
  <div class="table-wrap">
    <table>
      <thead>
        <tr><th>Дата</th><th class="num">Запросов</th><th class="num">Токенов</th><th class="num">Расход (кВт·ч)</th><th class="num">Свет (₽)</th><th class="num">Токены (₽)</th></tr>
      </thead>
      <tbody id="week-table"><tr><td colspan="6" style="color:#94a3b8">Загрузка данных...</td></tr></tbody>
    </table>
  </div>

  <h2>Расходы по устройствам в сети (IP за всё время)</h2>
  <div class="table-wrap">
    <table>
      <thead>
        <tr><th>IP-адрес ПК</th><th class="num">Запросов</th><th class="num">Токенов</th><th class="num">Свет (₽)</th><th class="num">Токены (₽)</th></tr>
      </thead>
      <tbody id="ip-table"><tr><td colspan="5" style="color:#94a3b8">Пока нет данных</td></tr></tbody>
    </table>
  </div>

  <h2>Последние запросы (в реальном времени)</h2>
  <div class="table-wrap">
    <table>
      <thead>
        <tr><th>#</th><th>Время</th><th>IP клиента</th><th class="num">Время</th><th class="num">GPU (Вт)</th><th class="num">Токены (вх/исх)</th><th class="num">Свет (₽)</th><th class="num">Токены (₽)</th></tr>
      </thead>
      <tbody id="recent-table"><tr><td colspan="8" style="color:#94a3b8">Ожидание первого запроса...</td></tr></tbody>
    </table>
  </div>

<script>
function fmtTokens(n) {
  if (n >= 1000000) {
    return (n / 1000000).toFixed(2) + 'M';
  }
  return n.toLocaleString('ru-RU');
}

function fmtRub(val) {
  return val.toFixed(2) + ' ₽';
}

async function updateStats() {
  try {
    const res = await fetch('/api/stats');
    const d = await res.json();
    const s = d.session;
    const a = d.all_time;

    document.getElementById('live-watts').textContent = d.live_watts.toFixed(1) + ' Вт';
    document.getElementById('gpu-badge').textContent = 'GPU: ' + d.live_watts.toFixed(0) + ' Вт';

    const st = document.getElementById('status-badge');
    if (d.active_requests > 0) {
      st.textContent = 'Генерация (' + d.active_requests + ')...';
      st.classList.add('active');
    } else {
      st.textContent = 'Готов к работе';
      st.classList.remove('active');
    }

    // Текущий запуск
    document.getElementById('ses-power-cost').textContent = fmtRub(s.power_cost);
    document.getElementById('ses-kwh-val').textContent = 'Расход: ' + s.kwh.toFixed(5) + ' кВт·ч';
    document.getElementById('ses-token-cost').textContent = fmtRub(s.token_cost);
    document.getElementById('ses-req-count').textContent = 'Запросов: ' + s.requests;
    document.getElementById('ses-total-tokens').textContent = fmtTokens(s.in_tokens + s.out_tokens);
    document.getElementById('ses-io-tokens').textContent = fmtTokens(s.in_tokens) + ' вх / ' + fmtTokens(s.out_tokens) + ' исх';

    // За всё время
    document.getElementById('all-power-cost').textContent = fmtRub(a.power_cost);
    document.getElementById('all-kwh-val').textContent = 'Расход: ' + a.kwh.toFixed(5) + ' кВт·ч';
    document.getElementById('all-token-cost').textContent = fmtRub(a.token_cost);
    document.getElementById('all-req-count').textContent = 'Запросов: ' + a.requests;
    document.getElementById('all-total-tokens').textContent = fmtTokens(a.in_tokens + a.out_tokens);
    document.getElementById('all-io-tokens').textContent = fmtTokens(a.in_tokens) + ' вх / ' + fmtTokens(a.out_tokens) + ' исх';

    // Только прошлые запуски (разница между общим и текущим)
    const prevPower = Math.max(0, a.power_cost - s.power_cost);
    const prevToken = Math.max(0, a.token_cost - s.token_cost);
    const prevReq = Math.max(0, a.requests - s.requests);
    document.getElementById('prev-power-cost').textContent = fmtRub(prevPower);
    document.getElementById('prev-token-cost').textContent = `Токены: ${fmtRub(prevToken)} · Запр: ${prevReq}`;

    // Расходы по дням за неделю
    if (d.last_7_days && d.last_7_days.length > 0) {
      document.getElementById('week-table').innerHTML = d.last_7_days.map(day => `
        <tr class="${day.requests === 0 ? 'muted-row' : ''}">
          <td><b>${day.label}</b></td>
          <td class="num">${day.requests}</td>
          <td class="num">${fmtTokens(day.tokens)}</td>
          <td class="num">${day.kwh.toFixed(5)}</td>
          <td class="num ${day.requests > 0 ? 'green' : ''}">${fmtRub(day.power_cost)}</td>
          <td class="num ${day.requests > 0 ? 'amber' : ''}">${fmtRub(day.token_cost)}</td>
        </tr>`).join('');
    }

    const ipEntries = Object.entries(d.by_ip);
    if (ipEntries.length > 0) {
      document.getElementById('ip-table').innerHTML = ipEntries.map(([ip, st]) => `
        <tr>
          <td><b>${ip}</b></td>
          <td class="num">${st.requests}</td>
          <td class="num">${fmtTokens(st.tokens)}</td>
          <td class="num green">${fmtRub(st.power_cost)}</td>
          <td class="num amber">${fmtRub(st.token_cost)}</td>
        </tr>`).join('');
    }

    if (d.recent.length > 0) {
      document.getElementById('recent-table').innerHTML = d.recent.map(r => `
        <tr>
          <td>#${r.id}</td>
          <td>${r.time}</td>
          <td>${r.ip}</td>
          <td class="num">${r.sec} с</td>
          <td class="num">${r.watts} Вт</td>
          <td class="num">${fmtTokens(r.in_tok)} / ${fmtTokens(r.out_tok)}</td>
          <td class="num green">${fmtRub(r.power_cost)}</td>
          <td class="num amber">${fmtRub(r.token_cost)}</td>
        </tr>`).join('');
    }
  } catch (e) {}
}
updateStats();
setInterval(updateStats, 1000);
</script>
</body>
</html>"""


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    return DASHBOARD_HTML


@app.get("/api/stats")
async def get_stats():
    return {
        "live_watts": get_gpu_watts(),
        "active_requests": state["active_requests"],
        "session": state["session"],
        "all_time": state["all_time"],
        "last_7_days": get_last_7_days_stats(),
        "by_ip": state["by_ip"],
        "recent": list(state["recent"]),
    }


@app.api_route("/{path:path}", methods=["GET", "POST", "OPTIONS"])
async def proxy(request: Request, path: str):
    target_url = f"{STRATA_URL}/{path}"
    headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "content-length")}
    raw_body = await request.body()
    client_ip = request.client.host if request.client else "unknown"

    if path.endswith(("chat/completions", "completions")) and request.method == "POST":
        body_json = json.loads(raw_body)
        is_stream = body_json.get("stream", False)

        if is_stream:
            body_json.setdefault("stream_options", {})["include_usage"] = True
            raw_body = json.dumps(body_json).encode("utf-8")

        samples = [get_gpu_watts()]
        stop_event = asyncio.Event()
        monitor_task = asyncio.create_task(monitor_power(stop_event, samples))
        start_time = time.perf_counter()
        state["active_requests"] += 1

        if not is_stream:
            try:
                async with httpx.AsyncClient(timeout=None) as client:
                    resp = await client.post(target_url, content=raw_body, headers=headers)
            finally:
                state["active_requests"] -= 1
                stop_event.set()
                await monitor_task

            elapsed = time.perf_counter() - start_time
            data = resp.json()
            usage = data.get("usage", {})
            record_stats(
                client_ip,
                elapsed,
                sum(samples) / len(samples),
                usage.get("prompt_tokens", 0),
                usage.get("completion_tokens", 0),
            )
            return JSONResponse(content=data, status_code=resp.status_code)

        async def stream_generator():
            in_tok, out_tok = 0, 0
            try:
                async with httpx.AsyncClient(timeout=None) as client:
                    async with client.stream("POST", target_url, content=raw_body, headers=headers) as resp:
                        async for line in resp.aiter_lines():
                            if line.startswith("data: ") and line != "data: [DONE]":
                                try:
                                    chunk = json.loads(line[6:])
                                    if chunk.get("usage"):
                                        in_tok = chunk["usage"].get("prompt_tokens", in_tok)
                                        out_tok = chunk["usage"].get("completion_tokens", out_tok)
                                except json.JSONDecodeError:
                                    pass
                            yield (line + "\n").encode("utf-8")
            finally:
                state["active_requests"] -= 1
                stop_event.set()
                await monitor_task
                elapsed = time.perf_counter() - start_time
                record_stats(client_ip, elapsed, sum(samples) / len(samples), in_tok, out_tok)

        return StreamingResponse(stream_generator(), media_type="text/event-stream")

    async with httpx.AsyncClient(timeout=None) as client:
        resp = await client.request(request.method, target_url, content=raw_body, headers=headers)
        return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type"))


if __name__ == "__main__":
    print(f"Прокси и веб-дашборд запущены на http://0.0.0.0:{PROXY_PORT} -> Strata ({STRATA_URL})")
    uvicorn.run(app, host="0.0.0.0", port=PROXY_PORT, log_level="warning")
