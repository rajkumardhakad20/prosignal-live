import os
import json
import time
import math
import asyncio
from datetime import datetime, timezone, timedelta
import pyotp
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from SmartApi import SmartConnect

app = FastAPI()

# Mobile browser se connect hone ki permission
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Angel One details Render ki settings (Environment Variables) se aayengi
API_KEY = os.getenv("API_KEY")
CLIENT_ID = os.getenv("CLIENT_ID")
MPIN = os.getenv("MPIN")
TOTP_SECRET = os.getenv("TOTP_SECRET")

TOKENS = {
    "NIFTY": {"exchange": "NSE", "symboltoken": "99926000", "tradingsymbol": "Nifty 50"},
    "BANKNIFTY": {"exchange": "NSE", "symboltoken": "99926009", "tradingsymbol": "Nifty Bank"},
    "FINNIFTY": {"exchange": "NSE", "symboltoken": "99926037", "tradingsymbol": "Nifty Fin Service"},
}

LOTS = {"NIFTY": 75, "BANKNIFTY": 30, "FINNIFTY": 65}
STEP = {"NIFTY": 50, "BANKNIFTY": 100, "FINNIFTY": 50}
IST = timezone(timedelta(hours=5, minutes=30))

smartApi = SmartConnect(api_key=API_KEY)
session = None

# -------- 24x7 Cloud Algo State --------
STATE = {
    "running": True,
    "auto_entry": True,
    "auto_exit": True,
    "trailing_sl": True,
    "auto_sq_off": True,
    "timeframe_sec": 300,  # 5-minute candles
    "sl_pct": 15.0,
    "tgt_pct": 30.0,
    "max_daily_loss": 3000.0,
    "max_trades": 5,
    "capital": 100000.0,
    "realized_pnl": 0.0,
    "closed_trades": 0,
    "algo_locked": False,
    "last_day": "",
    "prices": {},
    "open_price": {},
    "orb_high": {},
    "orb_low": {},
    "candles": {"NIFTY": [], "BANKNIFTY": [], "FINNIFTY": []},
    "current_candle": {"NIFTY": None, "BANKNIFTY": None, "FINNIFTY": None},
    "signals": {},
    "positions": [],
    "trade_log": [],
    "feed_log": [],
    "last_update": "",
}


def now_ist():
    return datetime.now(IST)


def log_feed(msg: str):
    ts = now_ist().strftime("%H:%M:%S")
    STATE["feed_log"].insert(0, f"[{ts}] {msg}")
    if len(STATE["feed_log"]) > 30:
        STATE["feed_log"].pop()


def login_angel():
    global session
    totp = pyotp.TOTP(TOTP_SECRET).now()
    session = smartApi.generateSession(CLIENT_ID, MPIN, totp)
    log_feed("Angel One session connected.")
    return session


def estimate_option_price(sym: str, spot: float, strike: int, opt_type: str) -> float:
    step = STEP[sym]
    iv_base = 280.0 if sym == "BANKNIFTY" else 140.0
    dist = abs(spot - strike)
    time_val = max(8.0, iv_base * math.exp(-dist / (step * 4.5)))
    intrinsic = max(0.0, spot - strike) if opt_type == "CE" else max(0.0, strike - spot)
    return round(intrinsic + time_val, 2)


def calc_ema(vals, period):
    if not vals:
        return []
    k = 2.0 / (period + 1)
    res = [vals[0]]
    for i in range(1, len(vals)):
        res.append(vals[i] * k + res[-1] * (1 - k))
    return res


def calc_rsi(vals, period=14):
    if len(vals) < 2:
        return 50.0
    p = min(period, len(vals) - 1)
    gains, losses = 0.0, 0.0
    for i in range(len(vals) - p, len(vals)):
        diff = vals[i] - vals[i - 1]
        if diff > 0:
            gains += diff
        else:
            losses -= diff
    if losses == 0:
        return 100.0
    return 100.0 - (100.0 / (1.0 + (gains / losses)))


def compute_signal(sym: str):
    closed = STATE["candles"][sym]
    cur = STATE["current_candle"][sym]
    series = closed + [cur] if cur else closed
    closes = [c["c"] for c in series]
    ltp = STATE["prices"].get(sym, 0.0)
    if len(closes) < 2:
        return {
            "bullEma": True, "bullMom": True, "bullRsi": True,
            "bullVwap": True, "bullOrb": False, "bullScore": 2,
            "rsi": 50.0, "vwap": ltp, "ltp": ltp
        }
    last_c = series[-1]
    e9 = calc_ema(closes, 9)[-1]
    e21 = calc_ema(closes, 21)[-1]
    rsi = calc_rsi(closes, 14)
    vwap = sum(closes) / len(closes)

    bull_ema = e9 >= e21
    bull_mom = last_c["c"] >= last_c["o"]
    bull_rsi = rsi >= 50.0
    bull_vwap = ltp >= vwap
    bull_orb = ltp >= STATE["orb_high"].get(sym, ltp)
    score = sum([bull_ema, bull_mom, bull_rsi, bull_vwap, bull_orb])

    return {
        "bullEma": bull_ema,
        "bullMom": bull_mom,
        "bullRsi": bull_rsi,
        "bullVwap": bull_vwap,
        "bullOrb": bull_orb,
        "bullScore": score,
        "rsi": round(rsi, 1),
        "vwap": round(vwap, 2),
        "ltp": round(ltp, 2),
    }


def is_market_hours():
    dt = now_ist()
    if dt.weekday() >= 5:  # Sat/Sun band
        return False
    hm = dt.hour * 100 + dt.minute
    return 915 <= hm <= 1530


def is_after_sq_off():
    dt = now_ist()
    return (dt.hour * 100 + dt.minute) >= 1515


def reset_daily_if_new_day():
    today = now_ist().strftime("%Y-%m-%d")
    if STATE["last_day"] != today:
        STATE["last_day"] = today
        STATE["realized_pnl"] = 0.0
        STATE["closed_trades"] = 0
        STATE["algo_locked"] = False
        STATE["open_price"] = {}
        STATE["orb_high"] = {}
        STATE["orb_low"] = {}
        STATE["candles"] = {"NIFTY": [], "BANKNIFTY": [], "FINNIFTY": []}
        STATE["current_candle"] = {"NIFTY": None, "BANKNIFTY": None, "FINNIFTY": None}
        STATE["positions"] = []
        log_feed(f"New trading day initialized: {today}")


def close_position(pos_id: int, reason: str = "MANUAL"):
    for idx, p in enumerate(STATE["positions"]):
        if p["id"] == pos_id:
            spot = STATE["prices"].get(p["sym"], 0.0)
            cur_prem = estimate_option_price(p["sym"], spot, p["strike"], p["type"])
            pnl = round((cur_prem - p["entryPrem"]) * p["qty"], 2)
            STATE["capital"] = round(STATE["capital"] + pnl, 2)
            STATE["realized_pnl"] = round(STATE["realized_pnl"] + pnl, 2)
            STATE["closed_trades"] += 1

            STATE["trade_log"].insert(0, {
                "name": f"{p['sym']} {p['strike']} {p['type']}",
                "entry": p["entryPrem"],
                "exit": cur_prem,
                "pnl": pnl,
                "reason": reason,
                "time": now_ist().strftime("%H:%M:%S"),
            })
            if len(STATE["trade_log"]) > 50:
                STATE["trade_log"].pop()

            log_feed(f"EXIT {p['sym']} {p['strike']} {p['type']} ({reason}) -> Rs {round(pnl)}")
            STATE["positions"].pop(idx)

            if STATE["realized_pnl"] <= -STATE["max_daily_loss"] or STATE["closed_trades"] >= STATE["max_trades"]:
                STATE["algo_locked"] = True
                log_feed("Daily Risk Limit reached -> Algo Locked for today.")
            break


def monitor_positions():
    if not STATE["positions"]:
        return
    if STATE["auto_sq_off"] and is_after_sq_off():
        for p in list(STATE["positions"]):
            close_position(p["id"], "3:15 SQ-OFF")
        return

    for p in list(STATE["positions"]):
        spot = STATE["prices"].get(p["sym"], 0.0)
        if not spot:
            continue
        ltp = estimate_option_price(p["sym"], spot, p["strike"], p["type"])
        p["ltp"] = ltp
        p["pnl"] = round((ltp - p["entryPrem"]) * p["qty"], 2)
        p["highestPrem"] = max(p.get("highestPrem", p["entryPrem"]), ltp)

        # Trailing SL: +10% move par SL cost + 2% par lock
        if STATE["trailing_sl"] and p["highestPrem"] >= p["entryPrem"] * 1.10:
            new_sl = round(max(p["sl"], p["entryPrem"] * 1.02), 2)
            if new_sl > p["sl"]:
                p["sl"] = new_sl
                log_feed(f"Trailing SL updated: {p['sym']} {p['strike']} {p['type']} -> Rs {new_sl}")

        if STATE["auto_exit"]:
            if ltp <= p["sl"]:
                close_position(p["id"], "AUTO SL")
            elif ltp >= p["target"]:
                close_position(p["id"], "AUTO TGT")


def maybe_auto_entry(sym: str, sig: dict):
    if not STATE["auto_entry"] or STATE["algo_locked"]:
        return
    if STATE["auto_sq_off"] and is_after_sq_off():
        return

    # 1) Sirf 1 open position ek time par (teeno indices ek saath nahi)
    if len(STATE["positions"]) >= 1:
        return

    # 2) Trade close hone ke baad 15 minute ka cooldown
    if STATE["trade_log"]:
        last_time_str = STATE["trade_log"][0].get("time", "")
        if last_time_str:
            try:
                last_dt = datetime.strptime(last_time_str, "%H:%M:%S").replace(
                    year=now_ist().year, month=now_ist().month, day=now_ist().day, tzinfo=IST
                )
                if (now_ist() - last_dt).total_seconds() < 900:  # 900 sec = 15 min
                    return
            except Exception:
                pass

    if STATE["closed_trades"] >= STATE["max_trades"]:
        return

    # 3) Sirf 5/5 (CE) ya 0/5 (PE) strong signal par entry
    opt_type = None
    if sig["bullScore"] == 5:
        opt_type = "CE"
    elif sig["bullScore"] == 0:
        opt_type = "PE"
    if not opt_type:
        return

    spot = STATE["prices"].get(sym, 0.0)
    strike = int(round(spot / STEP[sym]) * STEP[sym])
    prem = estimate_option_price(sym, spot, strike, opt_type)
    sl = round(max(1.0, prem * (1.0 - STATE["sl_pct"] / 100.0)), 2)
    tgt = round(prem * (1.0 + STATE["tgt_pct"] / 100.0), 2)

    STATE["positions"].append({
        "id": int(time.time() * 1000),
        "sym": sym,
        "strike": strike,
        "type": opt_type,
        "entryPrem": prem,
        "ltp": prem,
        "highestPrem": prem,
        "sl": sl,
        "target": tgt,
        "qty": LOTS[sym],
        "pnl": 0.0,
        "source": "CLOUD AUTO",
    })
    log_feed(f"AUTO BUY {sym} {strike} {opt_type} @ Rs {prem} (Score {sig['bullScore']}/5)")


def process_tick(sym: str, price: float):
    STATE["prices"][sym] = price
    if sym not in STATE["open_price"]:
        STATE["open_price"][sym] = price
        offset = 35.0 if sym == "BANKNIFTY" else 15.0
        STATE["orb_high"][sym] = price + offset
        STATE["orb_low"][sym] = price - offset

    if len(STATE["candles"][sym]) == 0:
        STATE["orb_high"][sym] = max(STATE["orb_high"][sym], price)
        STATE["orb_low"][sym] = min(STATE["orb_low"][sym], price)

    tf = STATE["timeframe_sec"]
    bucket = int(time.time() // tf) * tf
    cur = STATE["current_candle"][sym]
    if cur is None:
        STATE["current_candle"][sym] = {"t": bucket, "o": price, "h": price, "l": price, "c": price}
    elif bucket > cur["t"]:
        STATE["candles"][sym].append(dict(cur))
        if len(STATE["candles"][sym]) > 50:
            STATE["candles"][sym].pop(0)
        sig = compute_signal(sym)
        STATE["signals"][sym] = sig
        log_feed(f"{sym} 5m Candle Close -> Score {sig['bullScore']}/5")
        if is_market_hours():
            maybe_auto_entry(sym, sig)
        STATE["current_candle"][sym] = {"t": bucket, "o": price, "h": price, "l": price, "c": price}
    else:
        cur["h"] = max(cur["h"], price)
        cur["l"] = min(cur["l"], price)
        cur["c"] = price

    if sym not in STATE["signals"]:
        STATE["signals"][sym] = compute_signal(sym)


async def background_algo_loop():
    log_feed("24x7 Cloud Algo Engine started.")
    relogin_counter = 0
    while True:
        reset_daily_if_new_day()
        try:
            for name, info in TOKENS.items():
                try:
                    res = smartApi.ltpData(info["exchange"], info["tradingsymbol"], info["symboltoken"])
                    if res and res.get("status"):
                        ltp = float(res["data"]["ltp"])
                        process_tick(name, ltp)
                    elif res and "Invalid Token" in str(res.get("message", "")):
                        relogin_counter += 1
                except Exception as e:
                    print(f"{name} fetch error:", e)
                    relogin_counter += 1

            if relogin_counter >= 3:
                relogin_counter = 0
                try:
                    login_angel()
                except Exception as le:
                    log_feed(f"Relogin error: {le}")

            monitor_positions()
            STATE["last_update"] = now_ist().strftime("%H:%M:%S")
        except Exception as e:
            print("Loop error:", e)

        await asyncio.sleep(2)  # Har 2 second mein background check


@app.on_event("startup")
async def startup_event():
    try:
        login_angel()
    except Exception as e:
        log_feed(f"Startup Login Error: {e}")
    asyncio.create_task(background_algo_loop())


@app.get("/")
def home():
    return {
        "status": "ProSignal Cloud Algo Running 24x7!",
        "last_update": STATE["last_update"],
        "market_open": is_market_hours(),
        "open_positions": len(STATE["positions"]),
        "realized_pnl": STATE["realized_pnl"],
    }


@app.get("/api/state")
def get_state():
    return STATE


@app.post("/api/reset")
def api_reset():
    STATE["realized_pnl"] = 0.0
    STATE["closed_trades"] = 0
    STATE["algo_locked"] = False
    STATE["positions"] = []
    STATE["trade_log"] = []
    log_feed("Manual session reset via API.")
    return {"ok": True}


@app.post("/api/close/{pos_id}")
def api_close(pos_id: int):
    close_position(pos_id, "MANUAL")
    return {"ok": True}


@app.websocket("/ws/live")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            if STATE["prices"]:
                await websocket.send_text(json.dumps(STATE["prices"]))
            await asyncio.sleep(1)
    except Exception:
        pass
