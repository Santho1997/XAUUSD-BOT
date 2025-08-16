# XAUUSD Bot – Alpha Vantage Free: nutzt FX_INTRADAY (wenn verfügbar),
# sonst Fallback auf CURRENCY_EXCHANGE_RATE (Quote-only) und baut 1m-Historie selbst.
# Strategie: EMA20/50/200 + MA(5/20)-Cross + RSI(14). TP/SL + Telegram.
# Kein Finanzrat.

import os, time, requests
from typing import List, Optional, Dict

# ===== Secrets & Parameter =====
ALPHA_KEY = os.getenv("ALPHAVANTAGE_API_KEY", "")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

FROM_SYMBOL = os.getenv("FROM_SYMBOL", "XAU")
TO_SYMBOL = os.getenv("TO_SYMBOL", "USD")

PIP_VALUE = float(os.getenv("PIP_VALUE",
                            "0.1"))  # ~0.1 Preis = 1 Pip bei XAUUSD
TP_PIPS = float(os.getenv("TP_PIPS", "100"))
SL_PIPS = float(os.getenv("SL_PIPS", "50"))
COOLDOWN_MIN = int(os.getenv("COOLDOWN_MIN", "10"))

SLEEP_SECONDS = 60
HISTORY_LEN = 1000  # wir halten ~1000 Minuten im Speicher


# ===== Telegram =====
def tg_send(text: str):
    if not (TG_TOKEN and TG_CHAT_ID): return
    try:
        url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
        requests.post(url,
                      json={
                          "chat_id": TG_CHAT_ID,
                          "text": text,
                          "parse_mode": "Markdown"
                      },
                      timeout=15)
    except Exception as e:
        print("Telegram-Fehler:", e)


# ===== Alpha Vantage: 1m Kerzen (free, wenn erlaubt) =====
def av_fetch_fx_intraday() -> Optional[List[float]]:
    url = "https://www.alphavantage.co/query"
    params = {
        "function": "FX_INTRADAY",
        "from_symbol": FROM_SYMBOL,
        "to_symbol": TO_SYMBOL,
        "interval": "1min",
        "outputsize": "compact",
        "apikey": ALPHA_KEY
    }
    r = requests.get(url, params=params, timeout=20)
    r.raise_for_status()
    js = r.json()
    # Premium/Limits/Busy erkennen
    if any(k in js for k in ("Information", "Note", "Error Message")):
        return None
    key = next((k for k in js.keys() if k.startswith("Time Series FX")), None)
    if not key: return None
    series = js[key]
    items = sorted(series.items(), key=lambda x: x[0])  # alt->neu
    closes = [float(v["4. close"]) for _, v in items]
    return closes if closes else None


# ===== Alpha Vantage: Echtzeit-Quote (immer free) =====
def av_realtime_quote() -> Optional[float]:
    url = "https://www.alphavantage.co/query"
    params = {
        "function": "CURRENCY_EXCHANGE_RATE",
        "from_currency": FROM_SYMBOL,
        "to_currency": TO_SYMBOL,
        "apikey": ALPHA_KEY
    }
    r = requests.get(url, params=params, timeout=20)
    r.raise_for_status()
    js = r.json()
    data = js.get("Realtime Currency Exchange Rate") or js.get(
        "Realtime Currency Exchange Rate ")
    if not data: return None
    px = data.get("5. Exchange Rate") or data.get("5. Exchange Rate ")
    try:
        return float(px)
    except:
        return None


# ===== Indikatoren =====
def ema(vals: List[float], period: int) -> List[float]:
    k, out, prev = 2 / (period + 1), [], None
    for x in vals:
        prev = x if prev is None else (x - prev) * k + prev
        out.append(prev)
    return out


def sma(vals: List[float], period: int):
    out, s = [], 0.0
    for i, x in enumerate(vals):
        s += x
        if i >= period: s -= vals[i - period]
        out.append(s / period if i >= period - 1 else None)
    return out


def rsi(vals: List[float], period: int = 14):
    if len(vals) < 2: return [None] * len(vals)
    gains, losses = [0.0], [0.0]
    for i in range(1, len(vals)):
        d = vals[i] - vals[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    rsis, avg_g, avg_l = [], None, None
    for i in range(len(vals)):
        if i < period:
            rsis.append(None)
            continue
        if i == period:
            avg_g = sum(gains[1:period + 1]) / period
            avg_l = sum(losses[1:period + 1]) / period
        else:
            avg_g = (avg_g * (period - 1) + gains[i]) / period
            avg_l = (avg_l * (period - 1) + losses[i]) / period
        rs = avg_g / (avg_l + 1e-12)
        rsis.append(100 - (100 / (1 + rs)))
    while len(rsis) < len(vals):
        rsis.insert(0, None)
    return rsis


def decide(series: List[float]) -> Dict:
    e20, e50, e200 = ema(series, 20), ema(series, 50), ema(series, 200)
    r = rsi(series, 14)
    return {
        "price": series[-1],
        "e20": e20[-1],
        "e50": e50[-1],
        "e200": e200[-1],
        "e200_up": (len(e200) > 5 and e200[-1] > e200[-5]),
        "e200_dn": (len(e200) > 5 and e200[-1] < e200[-5]),
        "rsi": r[-1]
    }


def ma_cross(series: List[float]) -> Dict[str, bool]:
    m5, m20 = sma(series, 5), sma(series, 20)
    up = (m5[-2] is not None and m20[-2] is not None and m5[-2] < m20[-2]
          and m5[-1] > m20[-1])
    dn = (m5[-2] is not None and m20[-2] is not None and m5[-2] > m20[-2]
          and m5[-1] < m20[-1])
    return {"up": up, "dn": dn}


def make_signal(side: str, px: float) -> Dict:
    if side == "BUY":
        tp, sl = px + TP_PIPS * PIP_VALUE, px - SL_PIPS * PIP_VALUE
    else:
        tp, sl = px - TP_PIPS * PIP_VALUE, px + SL_PIPS * PIP_VALUE
    return {"side": side, "px": px, "tp": tp, "sl": sl}


def aggregate_1m(series: List[float], n: int) -> List[float]:
    if len(series) < n: return []
    end = len(series) - (len(series) % n)
    return [series[i] for i in range(n - 1, end, n)]


def quality_signal(c1: List[float]) -> Optional[Dict]:
    # baue 5m & 15m aus 1m
    c5, c15 = aggregate_1m(c1, 5), aggregate_1m(c1, 15)
    if not (len(c5) >= 44 and len(c15) >= 14):
        return None
    d1, d5, d15 = decide(c1), decide(c5), decide(c15)
    cross = ma_cross(c1)

    buy_trend = (d15["price"]
                 > d15["e200"]) and d15["e200_up"] and (d15["rsi"]
                                                        and d15["rsi"] >= 60)
    buy_pull = (d5["e20"] > d5["e50"]) and (d5["rsi"] and d5["rsi"] >= 55)
    buy_trig = (d1["price"] > d1["e20"]) and (d1["rsi"] and d1["rsi"]
                                              >= 60) and cross["up"]

    sell_trend = (d15["price"]
                  < d15["e200"]) and d15["e200_dn"] and (d15["rsi"]
                                                         and d15["rsi"] <= 40)
    sell_pull = (d5["e20"] < d5["e50"]) and (d5["rsi"] and d5["rsi"] <= 45)
    sell_trig = (d1["price"] < d1["e20"]) and (d1["rsi"] and d1["rsi"]
                                               <= 40) and cross["dn"]

    if buy_trend and buy_pull and buy_trig:
        return make_signal("BUY", d1["price"])
    if sell_trend and sell_pull and sell_trig:
        return make_signal("SELL", d1["price"])
    return None


# ===== Main =====
def main():
    if not (ALPHA_KEY and TG_TOKEN and TG_CHAT_ID):
        raise SystemExit(
            "Bitte Secrets ALPHAVANTAGE_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID setzen!"
        )

    tg_send(f"🤖 XAU/USD Bot gestartet (Alpha Vantage Free)\n"
            f"Modus: Intraday 1m *oder* Quote-Fallback\n"
            f"TP {TP_PIPS} | SL {SL_PIPS} | Pip≈{PIP_VALUE}\n"
            f"WARM-UP: Bis ~200 Minuten, bis volle Indikatoren aktiv sind.")

    series: List[float] = []
    last_signal_min = -10**9
    last_info_print = 0

    # Start: versuche einmal Intraday-Backfill
    backfilled = False
    intraday_ok = False

    try:
        closes = av_fetch_fx_intraday()
        if closes:
            series = (series + closes)[-HISTORY_LEN:]
            intraday_ok = True
            backfilled = True
    except Exception:
        pass

    while True:
        try:
            if intraday_ok:
                # hole 1m Stapel (kompakt ~100) regelmäßig
                closes = av_fetch_fx_intraday()
                if closes:
                    if not series:
                        series = closes[-HISTORY_LEN:]
                    else:
                        last = series[-1]
                        start = 0
                        for i in range(len(closes) - 1, -1, -1):
                            if abs(closes[i] - last) < 1e-9:
                                start = i + 1
                                break
                        if start < len(closes):
                            series += closes[start:]
                            series = series[-HISTORY_LEN:]
                else:
                    intraday_ok = False  # ab jetzt Fallback nutzen
            else:
                # Fallback: Echtzeitquote jede Minute, baue 1m Schlusskursreihe
                q = av_realtime_quote()
                if q is not None:
                    if series and abs(series[-1] - q) < 1e-12:
                        pass  # gleicher Wert, nichts tun
                    else:
                        series.append(q)
                        series = series[-HISTORY_LEN:]
                # beim ersten Loop eventuell einmalig versuchen, zu backfillen
                if not backfilled:
                    try:
                        closes = av_fetch_fx_intraday()
                        if closes:
                            # hänge hinten dran und sortiere alt->neu
                            series = (closes + series)[-HISTORY_LEN:]
                            intraday_ok = True
                    except Exception:
                        pass
                    backfilled = True

            # Signale nur, wenn genug Historie vorhanden
            sig = quality_signal(series) if len(series) >= 220 else None
            now_min = int(time.time() // 60)

            if sig and (now_min - last_signal_min) >= COOLDOWN_MIN:
                msg = (
                    f"*{FROM_SYMBOL}/{TO_SYMBOL}* – *{sig['side']}*\n"
                    f"Preis: `{sig['px']:.2f}`\n"
                    f"TP: `{sig['tp']:.2f}`  |  SL: `{sig['sl']:.2f}`\n"
                    f"Bestätigt: 15m Trend, 5m Pullback, 1m Trigger + MA(5/20) + RSI 60/40\n"
                    f"_Cooldown {COOLDOWN_MIN}m_")
                tg_send(msg)
                last_signal_min = now_min

        except Exception as e:
            msg = str(e)
            if time.time() - last_info_print > 120:
                print("Hinweis:", msg)
                last_info_print = time.time()
        finally:
            time.sleep(SLEEP_SECONDS)


if __name__ == "__main__":
    main()
