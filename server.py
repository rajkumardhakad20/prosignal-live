import os
import json
import asyncio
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

smartApi = SmartConnect(api_key=API_KEY)
session = None

def login_angel():
    global session
    totp = pyotp.TOTP(TOTP_SECRET).now()
    session = smartApi.generateSession(CLIENT_ID, MPIN, totp)
    return session

@app.on_event("startup")
async def startup_event():
    try:
        login_angel()
    except Exception as e:
        print("Login Error:", e)

@app.get("/")
def home():
    return {"status": "ProSignal Live Server Running!"}

@app.websocket("/ws/live")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    while True:
        live_data = {}
        for name, info in TOKENS.items():
            try:
                res = smartApi.ltpData(info["exchange"], info["tradingsymbol"], info["symboltoken"])
                if res.get("status"):
                    live_data[name] = res["data"]["ltp"]
            except Exception as e:
                print(f"{name} error:", e)
        if live_data:
            await websocket.send_text(json.dumps(live_data))
        await asyncio.sleep(1)  # Har 1 second mein live price update
