#!/usr/bin/env python3
"""
RS Leaders World · escáner de líderes de fuerza relativa por país.

Para cada país:
  1. Descarga el universo de acciones desde el screener público de TradingView.
  2. Descarga cierres diarios (2 años) de Yahoo Finance con yfinance.
  3. RS = cierre de la acción / cierre del benchmark del país.
  4. Una acción "califica" si su RS supera estrictamente el máximo de RS de las
     250 sesiones anteriores (la sesión actual se excluye) en al menos una de
     las últimas 10 sesiones completadas.
  5. Escribe data/<codigo>.json (+ data/index.json) que lee index.html.

Uso:
  python scanner.py                      # todos los países
  python scanner.py --countries es,us    # solo algunos
  python scanner.py --no-live-fx         # usa los tipos de cambio fijos de abajo
"""
import argparse
import datetime as dt
import json
import math
import os
import sys
import time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

LOOKBACK = 250   # sesiones previas para el máximo de RS
WINDOW = 10      # ventana de señal (sesiones completadas)
HISTORY = 20     # sesiones del gráfico de rotación sectorial
ADR_PERIOD = 14
RSL_N = 30        # sesiones de la línea RS que se guardan para los gráficos de rotación (15 visibles + 15 para el ranking)
MIN_IND = 3      # mínimo de acciones para publicar una industria

# Umbrales por defecto (en USD equivalentes). EEUU = los de la web original.
PRESETS = {
    "us":   {"price_usd": 10.0, "value_usd": 30e6, "vol10": 350_000, "adr": 4.0},
    "intl": {"price_usd": 2.0,  "value_usd": 3e6,  "vol10": 50_000,  "adr": 3.0},
}

# usd = USD por 1 unidad de moneda local (aprox.; se refresca en vivo si se puede).
# ex   = bolsas de TradingView admitidas -> sufijo de Yahoo Finance.
COUNTRIES = {
    "us": dict(name="Estados Unidos", flag="🇺🇸", market="america", bench="SPY", bench_name="SPY",
               cur="USD", usd=1.0, tz="America/New_York", close=16.0, preset="us",
               ex={"NASDAQ": "", "NYSE": "", "AMEX": ""}),
    "ca": dict(name="Canadá", flag="🇨🇦", market="canada", bench="^GSPTSE", bench_name="S&P/TSX Composite",
               cur="CAD", usd=0.72, tz="America/Toronto", close=16.0, preset="intl", ex={"TSX": ".TO"}),
    "mx": dict(name="México", flag="🇲🇽", market="mexico", bench="^MXX", bench_name="S&P/BMV IPC",
               cur="MXN", usd=0.055, tz="America/Mexico_City", close=15.0, preset="intl", ex={"BMV": ".MX"}),
    "br": dict(name="Brasil", flag="🇧🇷", market="brazil", bench="^BVSP", bench_name="Ibovespa",
               cur="BRL", usd=0.18, tz="America/Sao_Paulo", close=17.0, preset="intl", ex={"BMFBOVESPA": ".SA"}),
    "es": dict(name="España", flag="🇪🇸", market="spain", bench="^IBEX", bench_name="IBEX 35",
               cur="EUR", usd=1.10, tz="Europe/Madrid", close=17.5, preset="intl", ex={"BME": ".MC"}),
    "de": dict(name="Alemania", flag="🇩🇪", market="germany", bench="^GDAXI", bench_name="DAX",
               cur="EUR", usd=1.10, tz="Europe/Berlin", close=17.5, preset="intl", ex={"XETR": ".DE"}),
    "fr": dict(name="Francia", flag="🇫🇷", market="france", bench="^FCHI", bench_name="CAC 40",
               cur="EUR", usd=1.10, tz="Europe/Paris", close=17.5, preset="intl", ex={"EURONEXT": ".PA"}),
    "it": dict(name="Italia", flag="🇮🇹", market="italy", bench="FTSEMIB.MI", bench_name="FTSE MIB",
               cur="EUR", usd=1.10, tz="Europe/Rome", close=17.5, preset="intl", ex={"MIL": ".MI"}),
    "uk": dict(name="Reino Unido", flag="🇬🇧", market="uk", bench="^FTSE", bench_name="FTSE 100",
               cur="GBX", usd=0.0130, tz="Europe/London", close=16.5, preset="intl", ex={"LSE": ".L"}),
    "nl": dict(name="Países Bajos", flag="🇳🇱", market="netherlands", bench="^AEX", bench_name="AEX",
               cur="EUR", usd=1.10, tz="Europe/Amsterdam", close=17.5, preset="intl", ex={"EURONEXT": ".AS"}),
    "be": dict(name="Bélgica", flag="🇧🇪", market="belgium", bench="^BFX", bench_name="BEL 20",
               cur="EUR", usd=1.10, tz="Europe/Brussels", close=17.5, preset="intl", ex={"EURONEXT": ".BR"}),
    "pt": dict(name="Portugal", flag="🇵🇹", market="portugal", bench="PSI20.LS", bench_name="PSI",
               cur="EUR", usd=1.10, tz="Europe/Lisbon", close=16.5, preset="intl", ex={"EURONEXT": ".LS"}),
    "ch": dict(name="Suiza", flag="🇨🇭", market="switzerland", bench="^SSMI", bench_name="SMI",
               cur="CHF", usd=1.15, tz="Europe/Zurich", close=17.5, preset="intl", ex={"SIX": ".SW"}),
    "se": dict(name="Suecia", flag="🇸🇪", market="sweden", bench="^OMX", bench_name="OMX Stockholm 30",
               cur="SEK", usd=0.095, tz="Europe/Stockholm", close=17.5, preset="intl", ex={"OMXSTO": ".ST"}),
    "dk": dict(name="Dinamarca", flag="🇩🇰", market="denmark", bench="^OMXC25", bench_name="OMX Copenhagen 25",
               cur="DKK", usd=0.147, tz="Europe/Copenhagen", close=17.0, preset="intl", ex={"OMXCOP": ".CO"}),
    "no": dict(name="Noruega", flag="🇳🇴", market="norway", bench="OSEBX.OL", bench_name="Oslo Børs Benchmark",
               cur="NOK", usd=0.092, tz="Europe/Oslo", close=16.5, preset="intl", ex={"OSL": ".OL"}),
    "fi": dict(name="Finlandia", flag="🇫🇮", market="finland", bench="^OMXH25", bench_name="OMX Helsinki 25",
               cur="EUR", usd=1.10, tz="Europe/Helsinki", close=18.5, preset="intl", ex={"OMXHEX": ".HE"}),
    "jp": dict(name="Japón", flag="🇯🇵", market="japan", bench="^N225", bench_name="Nikkei 225",
               cur="JPY", usd=0.0066, tz="Asia/Tokyo", close=15.5, preset="intl", ex={"TSE": ".T"}),
    "hk": dict(name="Hong Kong", flag="🇭🇰", market="hongkong", bench="^HSI", bench_name="Hang Seng",
               cur="HKD", usd=0.128, tz="Asia/Hong_Kong", close=16.5, preset="intl", ex={"HKEX": ".HK"}),
    "cn": dict(name="China", flag="🇨🇳", market="china", bench="000001.SS", bench_name="SSE Composite",
               cur="CNY", usd=0.14, tz="Asia/Shanghai", close=15.5, preset="intl", ex={"SSE": ".SS", "SZSE": ".SZ"}),
    "kr": dict(name="Corea del Sur", flag="🇰🇷", market="korea", bench="^KS11", bench_name="KOSPI",
               cur="KRW", usd=0.00072, tz="Asia/Seoul", close=15.5, preset="intl", ex={"KRX": ".KS", "KOSDAQ": ".KQ"}),
    "tw": dict(name="Taiwán", flag="🇹🇼", market="taiwan", bench="^TWII", bench_name="TAIEX",
               cur="TWD", usd=0.031, tz="Asia/Taipei", close=14.0, preset="intl", ex={"TWSE": ".TW", "TPEX": ".TWO"}),
    "in": dict(name="India", flag="🇮🇳", market="india", bench="^NSEI", bench_name="Nifty 50",
               cur="INR", usd=0.012, tz="Asia/Kolkata", close=15.75, preset="intl", ex={"NSE": ".NS"}),
    "au": dict(name="Australia", flag="🇦🇺", market="australia", bench="^AXJO", bench_name="S&P/ASX 200",
               cur="AUD", usd=0.66, tz="Australia/Sydney", close=16.5, preset="intl", ex={"ASX": ".AX"}),
    "sg": dict(name="Singapur", flag="🇸🇬", market="singapore", bench="^STI", bench_name="Straits Times",
               cur="SGD", usd=0.75, tz="Asia/Singapore", close=17.25, preset="intl", ex={"SGX": ".SI"}),
}

# Tipos de cambio en vivo: moneda -> (ticker Yahoo, invertir, escala)
FX_LIVE = {
    "CAD": ("CAD=X", True, 1), "MXN": ("MXN=X", True, 1), "BRL": ("BRL=X", True, 1),
    "EUR": ("EURUSD=X", False, 1), "GBX": ("GBPUSD=X", False, 0.01), "CHF": ("CHF=X", True, 1),
    "SEK": ("SEK=X", True, 1), "DKK": ("DKK=X", True, 1), "NOK": ("NOK=X", True, 1),
    "JPY": ("JPY=X", True, 1), "HKD": ("HKD=X", True, 1), "CNY": ("CNY=X", True, 1),
    "KRW": ("KRW=X", True, 1), "TWD": ("TWD=X", True, 1), "INR": ("INR=X", True, 1),
    "AUD": ("AUDUSD=X", False, 1), "SGD": ("SGD=X", True, 1),
}

# Símbolos de TradingView de los índices (para abrir su gráfico desde la web). Si alguno no abre el gráfico, corrígelo aquí.
TV_INDEX = {
    "ca": "TSX:TSX", "mx": "BMV:ME", "br": "BMFBOVESPA:IBOV", "es": "BME:IBC", "de": "XETR:DAX", "fr": "EURONEXT:PX1",
    "it": "INDEX:FTSEMIB", "uk": "FTSE:UKX", "nl": "EURONEXT:AEX", "be": "EURONEXT:BEL20", "pt": "EURONEXT:PSI20",
    "ch": "SIX:SMI", "se": "OMXSTO:OMXS30", "dk": "OMXCOP:OMXC25", "no": "OSL:OSEBX", "fi": "OMXHEX:OMXH25",
    "jp": "TVC:NI225", "hk": "HSI:HSI", "cn": "SSE:000001", "kr": "KRX:KOSPI", "tw": "TWSE:TAIEX",
    "in": "NSE:NIFTY", "au": "ASX:XJO", "sg": "SGX:STI",
}
# EEUU se reparte en tres índices, cada uno cuenta como un índice en sí mismo: (clave, nombre, índice, ticker Yahoo, símbolo TradingView)
US_INDICES = [
    ("us-sp500", "EEUU · S&P 500", "S&P 500", "^GSPC", "SP:SPX"),
    ("us-nasdaq", "EEUU · Nasdaq", "Nasdaq Composite", "^IXIC", "NASDAQ:IXIC"),
    ("us-dow", "EEUU · Dow Jones", "Dow Jones Industrial", "^DJI", "DJ:DJI"),
]

TV_URL = "https://scanner.tradingview.com/{market}/scan"
TV_COLUMN_SETS = [
    ["name", "description", "sector", "industry", "close", "average_volume_10d_calc",
     "average_volume_30d_calc", "float_shares_outstanding_current", "type", "subtype"],
    ["name", "description", "sector", "industry", "close", "average_volume_10d_calc",
     "average_volume_30d_calc", "type", "subtype"],
    ["name", "description", "sector", "close", "average_volume_10d_calc",
     "average_volume_30d_calc", "type", "subtype"],
    ["name", "description", "close", "average_volume_10d_calc",
     "average_volume_30d_calc", "type", "subtype"],
]
BAD_SUBTYPES = {"preferred", "unit", "right", "warrant", "trust", "structured", "closedend"}
HEADERS = {"User-Agent": "Mozilla/5.0 (RS-Leaders-World)", "Content-Type": "application/json"}


def log(*a):
    print(*a, flush=True)


# ----------------------------------------------------------------------------
# Configuración derivada
# ----------------------------------------------------------------------------
def nice(x):
    return float(f"{x:.2g}")


def thresholds(cfg, usd):
    p = PRESETS[cfg["preset"]]
    defaults = {
        "price": nice(p["price_usd"] / usd),
        "value_usd": p["value_usd"],
        "vol10": p["vol10"],
        "adr": p["adr"],
    }
    floor = {
        "price": nice(defaults["price"] * 0.5),
        "value_usd": defaults["value_usd"] * 0.5,
        "vol10": defaults["vol10"] * 0.5,
        "adr": max(defaults["adr"] - 1.0, 1.5),
    }
    return defaults, floor


def refresh_fx():
    fx = {}
    for cur, (tk, inv, scale) in FX_LIVE.items():
        try:
            s = yf.Ticker(tk).history(period="5d")["Close"].dropna()
            if len(s):
                v = float(s.iloc[-1])
                fx[cur] = (1.0 / v if inv else v) * scale
        except Exception as e:  # noqa: BLE001
            log(f"  [fx] {cur}: {e}")
    return fx


# ----------------------------------------------------------------------------
# Universo (TradingView)
# ----------------------------------------------------------------------------
def tv_universe(cfg, floor):
    url = TV_URL.format(market=cfg["market"])
    for cols in TV_COLUMN_SETS:
        out, start, page = [], 0, 1000
        try:
            while True:
                payload = {
                    "filter": [
                        {"left": "type", "operation": "in_range", "right": ["stock", "dr"]},
                        {"left": "close", "operation": "greater", "right": floor["price"]},
                        {"left": "average_volume_10d_calc", "operation": "greater", "right": floor["vol10"]},
                    ],
                    "options": {"lang": "en"},
                    "markets": [cfg["market"]],
                    "symbols": {"query": {"types": []}, "tickers": []},
                    "columns": cols,
                    "sort": {"sortBy": "average_volume_10d_calc", "sortOrder": "desc"},
                    "range": [start, start + page],
                }
                r = requests.post(url, json=payload, headers=HEADERS, timeout=60)
                r.raise_for_status()
                j = r.json()
                data = j.get("data") or []
                for item in data:
                    d = dict(zip(cols, item["d"]))
                    exch, _, _tk = item["s"].partition(":")
                    d["exchange"] = exch
                    out.append(d)
                total = j.get("totalCount", 0)
                if not data or start + page >= total:
                    break
                start += page
                time.sleep(0.5)
            return out
        except requests.HTTPError as e:
            log(f"  [tv] columnas {len(cols)} rechazadas ({e}); probando set más pequeño")
            continue
    return []


def yahoo_symbol(cfg, exch, ticker):
    t = str(ticker).strip().upper().rstrip(".").replace("/", "-").replace("_", "-").replace(".", "-")
    if cfg["market"] == "hongkong" and t.isdigit():
        t = t.zfill(4)
    if cfg["market"] in ("korea", "china") and t.isdigit():
        t = t.zfill(6)
    return t + cfg["ex"][exch]


def build_universe(code, cfg, usd, floor):
    raw = tv_universe(cfg, floor)
    uni = {}
    for d in raw:
        exch = d.get("exchange")
        if exch not in cfg["ex"]:
            continue
        if (d.get("subtype") or "").lower() in BAD_SUBTYPES:
            continue
        close, v30 = d.get("close") or 0, d.get("average_volume_30d_calc") or 0
        if close * v30 * usd < floor["value_usd"] * 0.5:   # margen: se reevalúa con datos de Yahoo
            continue
        ysym = yahoo_symbol(cfg, exch, d["name"])
        uni[ysym] = {
            "t": f"{exch}:{d['name']}", "sym": d["name"], "ex": exch,
            "name": d.get("description") or d["name"],
            "sector": d.get("sector") or "Otros",
            "industry": d.get("industry") or "Otros",
            "float": d.get("float_shares_outstanding_current"),
        }
    return uni, len(raw)


# ----------------------------------------------------------------------------
# Precios (Yahoo Finance)
# ----------------------------------------------------------------------------
def norm_index(df):
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    df = df.copy()
    df.index = idx.normalize()
    return df[~df.index.duplicated(keep="last")]


def get_benchmark(cfg, now_utc):
    h = yf.Ticker(cfg["bench"]).history(period="2y", auto_adjust=True)
    if h is None or h.empty:
        return None
    s = norm_index(h)["Close"].dropna()
    local = now_utc.astimezone(ZoneInfo(cfg["tz"]))
    # Si la sesión de hoy aún no ha cerrado, la barra es parcial: se descarta.
    if len(s) and s.index[-1].date() == local.date() and local.hour + local.minute / 60 < cfg["close"] + 0.25:
        s = s.iloc[:-1]
    return s


def download(symbols, chunk=100):
    out = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i:i + chunk]
        df = None
        for attempt in range(3):
            try:
                df = yf.download(part, period="2y", interval="1d", auto_adjust=True,
                                 group_by="ticker", threads=True, progress=False)
                break
            except Exception as e:  # noqa: BLE001
                log(f"    reintento {attempt + 1}: {e}")
                time.sleep(3 * (attempt + 1))
        if df is None or df.empty:
            continue
        if isinstance(df.columns, pd.MultiIndex):
            top = set(df.columns.get_level_values(0))
            for s in part:
                if s in top:
                    sub = df[s].dropna(how="all")
                    if not sub.empty:
                        out[s] = norm_index(sub)
        else:
            out[part[0]] = norm_index(df.dropna(how="all"))
        log(f"    descargados {min(i + chunk, len(symbols))}/{len(symbols)}")
        time.sleep(1.0)
    return out


# ----------------------------------------------------------------------------
# Cálculo
# ----------------------------------------------------------------------------
def lead_signal(hr, hp):
    """RS antes que precio.

    Devuelve cuántas sesiones hace del último nuevo máximo de RS que llegó SIN nuevo máximo de
    precio ese día, siempre que el precio tampoco haya hecho nuevo máximo desde entonces.
    None si no hay señal activa. hr y hp son secuencias de 0/1 (o "0"/"1"), de la más antigua a hoy.
    """
    h = [c in (1, "1", True) for c in hr]
    p = [c in (1, "1", True) for c in hp]
    n = len(h)
    for d in range(n - 1, -1, -1):
        if h[d] and not p[d]:
            return None if any(p[d + 1:]) else n - 1 - d
    return None


def macd_hist(px, fast=12, slow=26, sig=9):
    """Histograma del MACD (12, 26, 9) sobre una serie de precios diaria."""
    px = px.dropna()
    macd = px.ewm(span=fast, adjust=False).mean() - px.ewm(span=slow, adjust=False).mean()
    return macd - macd.ewm(span=sig, adjust=False).mean()


def to_4h(df, tz, last_date):
    """Cierres de barras de 4 h construidas con velas de 1 h.

    Cada sesión se divide en bloques de 4 velas consecutivas desde la apertura
    (en EEUU: 9:30-13:30 y 13:30-16:00, igual que el gráfico de 4 H de TradingView).
    Devuelve una Serie indexada por (día, nº de bloque); solo hasta last_date.
    """
    if df is None or "Close" not in df:
        return None
    c = df["Close"].dropna()
    if c.empty:
        return None
    idx = pd.DatetimeIndex(c.index)
    if idx.tz is not None:
        idx = idx.tz_convert(tz).tz_localize(None)
    c = pd.Series(c.to_numpy(dtype=float), index=idx).sort_index()
    c = c[~c.index.duplicated(keep="last")]
    day = c.index.normalize()
    blk = c.groupby(day).cumcount().to_numpy() // 4
    out = c.groupby([day, blk]).last()
    out = out[out.index.get_level_values(0) <= last_date]
    return out


def download_intraday(symbols, tz, last_date, chunk=100):
    """Descarga velas de 1 h (6 meses) y las convierte a barras de 4 h."""
    out = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i:i + chunk]
        df = None
        for attempt in range(3):
            try:
                df = yf.download(part, period="6mo", interval="1h", auto_adjust=True,
                                 group_by="ticker", threads=True, progress=False)
                break
            except Exception as e:  # noqa: BLE001
                log(f"    reintento 1h {attempt + 1}: {e}")
                time.sleep(3 * (attempt + 1))
        if df is None or df.empty:
            continue
        if isinstance(df.columns, pd.MultiIndex):
            top = set(df.columns.get_level_values(0))
            items = [(sym, df[sym]) for sym in part if sym in top]
        else:
            items = [(part[0], df)]
        for sym, sub in items:
            try:
                b = to_4h(sub, tz, last_date)
            except Exception:  # noqa: BLE001
                continue
            if b is not None and len(b) >= 60:
                out[sym] = b
        log(f"    1 h descargadas {min(i + chunk, len(symbols))}/{len(symbols)}")
        time.sleep(1.0)
    return out


def macd4h_signal(close4h, dates, hr):
    """Histograma MACD (12, 26, 9) en 4 h: por debajo de 0 y, además, tras un máximo de RS.

    close4h: cierres de 4 h (Serie con índice (día, bloque)); dates: fechas de las sesiones diarias
    (el índice del benchmark, de la más antigua a hoy); hr: máximos de RS de las últimas
    len(hr) sesiones (0/1).
    Devuelve (mn, md, mr):
      mn = barras de 4 h seguidas con el histograma < 0 hasta la última barra (0 si es >= 0).
      md = hace cuántas sesiones empezó esa racha negativa (0 = hoy).
      mr = hace cuántas sesiones fue el último máximo de RS en un día ANTERIOR al día en que el
           histograma pasó a negativo, dentro de la ventana de len(hr) sesiones (None = sin señal).
    """
    if close4h is None or len(close4h) < 60:
        return None, None, None
    hist = macd_hist(close4h)
    vals = hist.to_numpy()
    mn = 0
    for v in vals[::-1]:
        if v < 0:
            mn += 1
        else:
            break
    if mn == 0:
        return 0, None, None
    cross_day = hist.index[len(vals) - mn][0]
    dates = pd.DatetimeIndex(dates)
    md = int(len(dates) - 1 - dates.get_loc(cross_day)) if cross_day in dates else None
    h = [c in (1, "1", True) for c in hr]
    n = len(h)
    sd = list(dates[-n:])
    if cross_day not in sd:
        return mn, md, None
    ci = sd.index(cross_day)
    mr = None
    for d in range(ci - 1, -1, -1):
        if h[d]:
            mr = n - 1 - d
            break
    return mn, md, mr


def analyze(df, bench):
    """Devuelve métricas de RS de una acción frente al benchmark, o None."""
    if not {"Close", "High", "Low", "Volume"}.issubset(df.columns):
        return None
    close = df["Close"].reindex(bench.index).ffill(limit=3)
    if pd.isna(close.iloc[-1]):
        return None
    rs = close / bench
    if rs.notna().sum() < LOOKBACK + WINDOW:
        return None

    prior = rs.shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).max()
    brk = (rs > prior).fillna(False)
    flags = brk.astype(float).rolling(WINDOW, min_periods=1).max().gt(0)

    last = brk.iloc[-WINDOW:].to_numpy()
    qualifies = bool(last.any())
    ago, above = None, None
    if qualifies:
        pos = int(np.where(last)[0][-1])               # última sesión con ruptura dentro de la ventana
        ago = WINDOW - 1 - pos
        d = brk.index[-WINDOW + pos]
        above = float((rs[d] / prior[d] - 1) * 100)

    hi = df["High"].dropna().iloc[-ADR_PERIOD:]
    lo = df["Low"].reindex(hi.index)
    adr = float(((hi / lo).mean() - 1) * 100) if len(hi) == ADR_PERIOD else float("nan")
    vol10 = float(df["Volume"].iloc[-10:].mean())
    value_local = float(df["Close"].iloc[-30:].mean() * df["Volume"].iloc[-30:].mean())
    # secado de volumen (últimas 5 sesiones frente a la media de 50) y distancia a las medias de 21 y 50 sesiones
    cl, vol = df["Close"].dropna(), df["Volume"].dropna()
    vr = d21 = d50 = None
    if len(vol) >= 50:
        v50 = float(vol.iloc[-50:].mean())
        vr = round(float(vol.iloc[-5:].mean()) / v50, 2) if v50 else None
    if len(cl) >= 50:
        ema21, sma50 = float(cl.ewm(span=21, adjust=False).mean().iloc[-1]), float(cl.iloc[-50:].mean())
        d21 = round((float(cl.iloc[-1]) / ema21 - 1) * 100, 1) if ema21 else None
        d50 = round((float(cl.iloc[-1]) / sma50 - 1) * 100, 1) if sma50 else None
    rs_max = float(rs.iloc[-LOOKBACK:].max())
    score = rs5 = rs20 = float("nan")
    if len(rs) >= 253:
        a = rs.iloc[-1]
        score = float(0.4 * (a / rs.iloc[-64] - 1) + 0.2 * (a / rs.iloc[-127] - 1)
                      + 0.2 * (a / rs.iloc[-190] - 1) + 0.2 * (a / rs.iloc[-253] - 1))
        rs5 = float((a / rs.iloc[-6] - 1) * 100)
        rs20 = float((a / rs.iloc[-21] - 1) * 100)
    rs1 = float((rs.iloc[-1] / rs.iloc[-2] - 1) * 100)
    # score ponderado de cada una de las últimas HISTORY sesiones (para el rating de 20 días)
    scores = None
    if len(rs) >= 252 + HISTORY + 1:
        sc = []
        for o in range(HISTORY):
            a0 = rs.iloc[-1 - o]
            sc.append(0.4 * (a0 / rs.iloc[-1 - o - 63] - 1) + 0.2 * (a0 / rs.iloc[-1 - o - 126] - 1)
                      + 0.2 * (a0 / rs.iloc[-1 - o - 189] - 1) + 0.2 * (a0 / rs.iloc[-1 - o - 252] - 1))
        if np.isfinite(sc).all():
            scores = [float(x) for x in sc]
    prior_px = close.shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).max()
    flag = lambda ser: "".join("1" if x else "0" for x in ser.iloc[-HISTORY:])   # noqa: E731
    hr_s, hp_s = flag(brk), flag(close > prior_px)
    c6 = float(close.iloc[-6]) if len(close) >= 6 else float("nan")
    pw = round((float(close.iloc[-1]) / c6 - 1) * 100, 2) if np.isfinite(c6) and c6 else None   # rendimiento de la última semana (5 sesiones)
    c16 = float(close.iloc[-16]) if len(close) >= 16 else float("nan")
    p15 = round((float(close.iloc[-1]) / c16 - 1) * 100, 2) if np.isfinite(c16) and c16 else None   # rendimiento de las últimas 15 sesiones
    base = rs.iloc[-253] if len(rs) >= 253 else float("nan")
    sp = None
    if np.isfinite(base) and base:
        sp = [round(float(v), 1) for v in (rs / base * 100).iloc[-15:]]
    return {
        "scores": scores, "rs1": rs1, "hr": hr_s, "hp": hp_s, "lead": lead_signal(hr_s[-WINDOW:], hp_s[-WINDOW:]),
        "dp": float((close.iloc[-1] / close.iloc[-LOOKBACK:].max() - 1) * 100),
        "bars": df[["High", "Low", "Close"]].iloc[-15:].to_numpy(dtype=float).tolist(),
        "pw": pw, "p15": p15, "sp": sp, "vr": vr, "d21": d21, "d50": d50,
        "score": score, "rs5": rs5, "rs20": rs20,
        "close": close, "price": float(close.iloc[-1]), "adr": adr, "vol10": vol10, "value_local": value_local,
        "qualifies": qualifies, "ago": ago, "above": above,
        "rs": float(rs.iloc[-1]), "rs_ratio": float(rs.iloc[-1] / rs_max),
        "hist": flags.iloc[-HISTORY:].to_list(),
    }


def key_level(bars, n, tol_pct, price):
    """Nivel de precio en el que coinciden varias velas diarias mientras el MACD 4h está por debajo de 0.

    bars: [[máximo, mínimo, cierre], ...] diarias (la última es hoy); n: nº de velas desde que el histograma 4h es negativo.
    Agrupa máximos, mínimos y cierres que coinciden dentro de tol_pct; el nivel es el grupo con más velas distintas (mínimo 2).
    Devuelve (nivel, nº de velas, tipos de puntos, distancia % al precio) o None.
    """
    b = bars[-n:] if n else bars
    if len(b) < 2 or not price:
        return None
    pts = sorted((x, i, k) for i, bar in enumerate(b) for x, k in zip(bar, "HLC"))
    best, i = None, 0
    while i < len(pts):
        j = i
        while j + 1 < len(pts) and pts[j + 1][0] <= pts[i][0] * (1 + tol_pct / 100):
            j += 1
        cl = pts[i:j + 1]
        nb = len({p[1] for p in cl})
        if nb >= 2:
            lvl = sorted(p[0] for p in cl)[len(cl) // 2]
            cand = (nb, len(cl), -abs(lvl / price - 1), lvl, "".join(sorted({p[2] for p in cl}, key="HLC".index)))
            best = cand if best is None or cand[:3] > best[:3] else best
        i = j + 1
    if best is None:
        return None
    nb, _, _, lvl, kinds = best
    return round(lvl, 4), nb, kinds, round((lvl / price - 1) * 100, 1)


def stk_entry(m, value_usd):
    return {"price": m["price"], "value_usd": value_usd, "score": m["score"], "scores": m["scores"],
            "rs1": m["rs1"], "rs5": m["rs5"], "rs20": m["rs20"], "ago": m["ago"],
            "hr": m["hr"], "hp": m["hp"], "pw": m["pw"], "p15": m["p15"], "sp": m["sp"],
            "lead": m["lead"], "dp": m["dp"], "mn": None, "md": None, "mr": None,
            "hist": m["hist"], "vr": m["vr"], "bars": m["bars"],
            "above": m["above"], "rs_ratio": m["rs_ratio"], "d21": m["d21"], "d50": m["d50"]}


def add_ratings(stk):
    """Rating 1-99 de cada acción para cada una de las últimas HISTORY sesiones
    (percentil de su score RS entre todas las acciones líquidas del país ese día)."""
    if not stk:
        return
    df = pd.DataFrame({k: v["scores"] for k, v in stk.items()}).T      # filas = acciones, columnas = 0..WINDOW-1 (0 = hoy)
    rt = (df.rank(pct=True) * 98 + 1).round().astype(int)
    for k, v in stk.items():
        seq = [int(rt.loc[k, o]) for o in range(HISTORY - 1, -1, -1)]    # de la más antigua a hoy
        v["rt"], v["rts"] = seq[-1], seq


def industry_table(closes, info, bench, qual, stk=None, h4=None, sess=None):
    """Ranking de industrias por RS frente al benchmark.

    Índice de industria = media igual ponderada de los retornos diarios de sus acciones.
    Línea RS = índice de industria / benchmark.
    Rating (1-99) = percentil del score ponderado IBD: 40% 3m + 20% 6m + 20% 9m + 20% 12m
    del cambio de la línea RS, calculado para cada una de las últimas WINDOW sesiones.
    """
    if len(bench) < 252 + HISTORY + 2:
        return []
    groups = {}
    for ysym in closes:
        groups.setdefault(info[ysym]["industry"], []).append(ysym)

    lines, scores, extra = {}, {}, {}
    for ind, syms in groups.items():
        if ind == "Otros" or len(syms) < MIN_IND:
            continue
        px = pd.concat([closes[x] for x in syms], axis=1)
        ret = (px / px.shift(1) - 1).clip(-0.5, 1.0)
        ew = ret.mean(axis=1, skipna=True).fillna(0.0)
        idx_px = (1 + ew).cumprod()                       # índice de precio de la industria
        rs = (idx_px / bench).astype(float)
        if not np.isfinite(rs.iloc[-(252 + HISTORY):]).all():
            continue
        # nuevos máximos (frente a las LOOKBACK sesiones previas) en las últimas WINDOW sesiones
        prior_rs = rs.shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).max()
        prior_px = idx_px.shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).max()
        pw_i = round(float(idx_px.iloc[-1] / idx_px.iloc[-6] - 1) * 100, 2)
        p15_i = round(float(idx_px.iloc[-1] / idx_px.iloc[-16] - 1) * 100, 2)
        hr_l = (rs > prior_rs).iloc[-HISTORY:].astype(int).tolist()
        hp_l = (idx_px > prior_px).iloc[-HISTORY:].astype(int).tolist()
        # ruptura de RS reciente (cuándo y con qué fuerza), distancia al máximo de RS y a las medias
        last_i = [k for k, v in enumerate(hr_l[-WINDOW:]) if v]
        ago_i = (WINDOW - 1 - last_i[-1]) if last_i else None
        above_i = None
        if last_i:
            pos_i = len(rs) - WINDOW + last_i[-1]
            pv_i = prior_rs.iloc[pos_i]
            above_i = round(float(rs.iloc[pos_i] / pv_i - 1) * 100, 2) if np.isfinite(pv_i) and pv_i else None
        ema21_i = float(idx_px.ewm(span=21, adjust=False).mean().iloc[-1])
        sma50_i = float(idx_px.iloc[-50:].mean())
        mn_i = md_i = mr_i = None
        if h4 and sess is not None:
            cols = [h4[x] for x in groups[ind] if x in h4]
            if len(cols) >= MIN_IND:
                pf = pd.concat(cols, axis=1).sort_index().ffill()
                ew4 = (pf / pf.shift(1) - 1).clip(-0.5, 1.0).mean(axis=1, skipna=True).fillna(0.0)
                mn_i, md_i, mr_i = macd4h_signal((1 + ew4).cumprod(), sess, hr_l[-WINDOW:])
        extra[ind] = {
            "hr": hr_l, "hp": hp_l,
            "pw": pw_i, "p15": p15_i,
            "ld": lead_signal(hr_l[-WINDOW:], hp_l[-WINDOW:]), "mn": mn_i, "md": md_i, "mr": mr_i,
            "dp": round(float(idx_px.iloc[-1] / idx_px.iloc[-LOOKBACK:].max() - 1) * 100, 1),
            "ago": ago_i, "above": above_i,
            "rs_ratio": round(float(rs.iloc[-1] / rs.iloc[-LOOKBACK:].max()), 4),
            "d21": round((float(idx_px.iloc[-1]) / ema21_i - 1) * 100, 1),
            "d50": round((float(idx_px.iloc[-1]) / sma50_i - 1) * 100, 1),
            "rsl": [round(float(v), 3) for v in (rs.iloc[-RSL_N:] / rs.iloc[-RSL_N] * 100)],
        }
        sc = []
        for o in range(HISTORY):                     # o = 0 hoy, 19 hace 19 sesiones
            a = rs.iloc[-1 - o]
            sc.append(0.4 * (a / rs.iloc[-1 - o - 63] - 1) + 0.2 * (a / rs.iloc[-1 - o - 126] - 1)
                      + 0.2 * (a / rs.iloc[-1 - o - 189] - 1) + 0.2 * (a / rs.iloc[-1 - o - 252] - 1))
        lines[ind], scores[ind] = rs, sc
    if not lines:
        return []

    sdf = pd.DataFrame(scores).T                       # industrias x offsets
    rating = (sdf.rank(pct=True) * 98 + 1).round().astype(int)
    stk = stk or {}
    out = []
    for ind, rs in lines.items():
        base = float(rs.iloc[-253])
        members = []
        for x in groups[ind]:
            v = stk.get(x)
            if v is None:
                continue
            members.append({
                "t": info[x]["t"], "n": info[x]["name"], "p": clean(v["price"], 4),
                "rt": v["rt"], "r": v["rts"], "hr": v["hr"], "hp": v["hp"], "pw": v["pw"], "p15": v["p15"], "sp": v["sp"],
                "d1": clean(v["rs1"], 2), "d5": clean(v["rs5"], 2), "d20": clean(v["rs20"], 2),
                "ago": v["ago"], "sc": clean(v["score"] * 100, 1),
                "ld": v["lead"], "dp": clean(v["dp"], 1),
                "ab": clean(v["above"], 2), "rr": clean(v["rs_ratio"], 4), "vr": v["vr"], "d21": v["d21"], "d50": v["d50"], "mn": v["mn"], "md": v["md"], "mr": v["mr"],
            })
        members.sort(key=lambda a: -(a["sc"] if a["sc"] is not None else -1e9))
        # acciones de la industria con ruptura de RS en las últimas 2 / 5 / 10 sesiones (ago = sesiones desde la ruptura)
        agos = [stk[x]["ago"] for x in groups[ind] if x in stk and stk[x]["ago"] is not None]
        q10 = sum(1 for a in agos if a <= WINDOW - 1)
        q5 = sum(1 for a in agos if a <= 4)
        q2 = sum(1 for a in agos if a <= 1)
        q1 = sum(1 for a in agos if a <= 0)
        q3 = sum(1 for a in agos if a <= 2)
        rsn = rs / base * 100
        sectors = [info[x]["sector"] for x in groups[ind]]
        hs = [stk[x]["hist"] for x in groups[ind] if stk and x in stk and stk[x].get("hist")]
        hc = [sum(1 for hh in hs if hh[i]) for i in range(HISTORY)] if hs else None
        vrs = [stk[x]["vr"] for x in groups[ind] if x in stk and stk[x].get("vr") is not None]
        out.append({
            "vr": round(float(np.median(vrs)), 2) if vrs else None,
            "hn": len(hs), "hc": hc,
            "industry": ind,
            "sector": max(set(sectors), key=sectors.count),
            "n": len(groups[ind]),
            "q1": q1,
            "q2": q2,
            "q3": q3,
            "q5": q5,
            "q10": q10,
            "rating": [int(rating.loc[ind, o]) for o in range(HISTORY - 1, -1, -1)],
            "hr": extra[ind]["hr"],
            "hp": extra[ind]["hp"],
            "pw": extra[ind]["pw"],
            "p15": extra[ind]["p15"],
            "lead": extra[ind]["ld"],
            "mn": extra[ind]["mn"],
            "md": extra[ind]["md"],
            "mr": extra[ind]["mr"],
            "dp": extra[ind]["dp"],
            "ago": extra[ind]["ago"], "above": extra[ind]["above"], "rs_ratio": extra[ind]["rs_ratio"],
            "d21": extra[ind]["d21"], "d50": extra[ind]["d50"], "rsl": extra[ind]["rsl"],
            "spark": [round(float(v), 1) for v in rsn.iloc[-15:]],
            "_d20": round(float(rs.iloc[-1] / rs.iloc[-21] - 1) * 100, 2),
            "m": members,
        })
    out.sort(key=lambda r: (-r["rating"][-1], -r["_d20"]))
    for r in out:
        r.pop("_d20")
    return out


def group_rs_lines(closes, info, bench, key="sector"):
    """Línea RS (índice igual ponderado del grupo / benchmark) de las últimas RSL_N sesiones, base 100 al inicio."""
    groups = {}
    for y in closes:
        groups.setdefault(info[y][key], []).append(y)
    out = {}
    for name, syms in groups.items():
        if name == "Otros" or len(syms) < MIN_IND:
            continue
        px = pd.concat([closes[x] for x in syms], axis=1)
        ew = (px / px.shift(1) - 1).clip(-0.5, 1.0).mean(axis=1, skipna=True).fillna(0.0)
        rs = ((1 + ew).cumprod() / bench).astype(float).iloc[-RSL_N:]
        if len(rs) < RSL_N or not np.isfinite(rs).all():
            continue
        out[name] = [round(float(v), 3) for v in (rs / rs.iloc[0] * 100)]
    return out


def download_monthly(symbols, chunk=100):
    """Cierres mensuales (10 años) de cada acción; el último es el mes en curso. Solo series con 40 o más meses."""
    out = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i:i + chunk]
        df = None
        for attempt in range(3):
            try:
                df = yf.download(part, period="10y", interval="1mo", auto_adjust=True,
                                 group_by="ticker", threads=True, progress=False)
                break
            except Exception as e:  # noqa: BLE001
                log(f"    reintento 1mo {attempt + 1}: {e}")
                time.sleep(3 * (attempt + 1))
        if df is None or df.empty:
            continue
        if isinstance(df.columns, pd.MultiIndex):
            top = set(df.columns.get_level_values(0))
            items = [(sym, df[sym]) for sym in part if sym in top]
        else:
            items = [(part[0], df)]
        for sym, sub in items:
            if "Close" not in sub:
                continue
            c = sub["Close"].dropna().astype(float)
            if len(c) >= 40:
                out[sym] = c
        log(f"    mensuales descargadas {min(i + chunk, len(symbols))}/{len(symbols)}")
        time.sleep(1.0)
    return out


def register_stock(registry, i, v):
    """Datos de una acción que comparten los scans (se guardan una sola vez por ticker)."""
    if i["t"] not in registry:
        registry[i["t"]] = {"n": i["name"], "s": i["sector"], "i": i["industry"], "rt": v["rt"], "r": v["rts"],
                            "hr": v["hr"], "hp": v["hp"], "pw": v["pw"], "p15": v["p15"], "sp": v["sp"],
                            "ls": 1 if v["ago"] is not None else 0,
                            "dp": round(v["dp"], 1) if v.get("dp") is not None else None}


def rs_lead_scan(stk, info, registry, n=5):
    """Acciones que en las últimas n sesiones marcaron un nuevo máximo de RS en un día SIN nuevo máximo de precio.

    e = 0 pendiente (el precio sigue sin marcar máximo desde entonces); e = 1 el precio ya confirmó con un máximo.
    d = hace cuántas sesiones fue ese máximo de RS (0 = hoy); pa = hace cuántas sesiones el precio marcó máximo (si lo hizo).
    """
    rows = []
    for ysym, v in stk.items():
        hr, hp = v["hr"][-n:], v["hp"][-n:]
        d = next((k for k in range(n - 1, -1, -1) if hr[k] == "1" and hp[k] != "1"), None)
        if d is None:
            continue
        after = [k for k in range(d + 1, n) if hp[k] == "1"]
        i = info[ysym]
        rows.append((v["rt"] or 0, {"t": i["t"], "d": n - 1 - d, "e": 1 if after else 0,
                                   "pa": (n - 1 - after[0]) if after else None}))
        register_stock(registry, i, v)
    rows = [r for _, r in sorted(rows, key=lambda x: (x[1]["e"], x[1]["d"], -x[0]))]
    return {"window": n, "evaluated": len(stk), "count": len(rows),
            "pending": sum(1 for r in rows if r["e"] == 0), "rows": rows}


def tf_scan(series_map, stk, info, fmt, last=None, registry=None):
    """Acciones con el histograma del MACD (12, 26, 9) por debajo de 0 en el marco temporal de las series dadas
    (mensual, semanal o diario; la última vela es la del periodo en curso).

    h = histograma en % del precio (comparable entre acciones); m = periodos seguidos en negativo.
    """
    rows = []
    for ysym, c in series_map.items():
        if ysym not in stk:
            continue
        hist = macd_hist(c)
        h = float(hist.iloc[-1])
        if not np.isfinite(h) or h >= 0:
            continue
        streak = 0
        for v in hist.to_numpy()[::-1]:
            if v < 0:
                streak += 1
            else:
                break
        v, i = stk[ysym], info[ysym]
        rows.append((v["rt"] or 0, {"t": i["t"], "h": round(h / float(c.iloc[-1]) * 100, 2), "m": min(streak, 60)}))
        if registry is not None:
            register_stock(registry, i, v)
    rows = [r for _, r in sorted(rows, key=lambda x: -x[0])]
    if last is None:
        lst = max((c.index[-1] for c in series_map.values()), default=None)
        last = lst.strftime(fmt) if lst is not None else None
    return {"evaluated": len([y for y in series_map if y in stk]), "negative": len(rows), "last_month": last, "rows": rows}


def monthly_scan(mon, stk, info, registry=None):
    return tf_scan(mon, stk, info, "%Y-%m", registry=registry)


def sector_history(stk, info):
    """Por sector: nº de acciones líquidas (n) y, para cada una de las últimas HISTORY sesiones,
    cuántas estaban en la lista RS (c). El porcentaje es c / n."""
    out = {}
    for y, v in stk.items():
        sec = info[y]["sector"]
        d = out.setdefault(sec, {"n": 0, "c": [0] * HISTORY})
        d["n"] += 1
        for i, ok in enumerate(v["hist"][-HISTORY:]):
            if ok:
                d["c"][i] += 1
    return {k: d for k, d in out.items() if d["n"] >= 3 and k != "Otros"}


def index_table(items, vti, h4=None):
    """Ranking de índices bursátiles por RS frente a VTI.

    items: lista de dicts {code, px}; px = Serie del índice (en USD si hay tipo de cambio)
    alineada al calendario de VTI. Mismo cálculo que las industrias: línea RS = índice / VTI,
    rating 1-99 (percentil entre los índices) con la ponderación 40/20/20/20, máximos de RS y de
    precio de las últimas WINDOW sesiones, RS antes que precio y MACD 4h.
    """
    if len(vti) < 252 + HISTORY + 2:
        return []
    lines, scores, extra = {}, {}, {}
    for it in items:
        px = it["px"]
        if px is None or len(px) != len(vti):
            continue
        rs = (px / vti).astype(float)
        if not np.isfinite(rs.iloc[-(252 + HISTORY):]).all():
            continue
        sc = []
        for o in range(HISTORY):
            a = rs.iloc[-1 - o]
            sc.append(0.4 * (a / rs.iloc[-1 - o - 63] - 1) + 0.2 * (a / rs.iloc[-1 - o - 126] - 1)
                      + 0.2 * (a / rs.iloc[-1 - o - 189] - 1) + 0.2 * (a / rs.iloc[-1 - o - 252] - 1))
        prior_rs = rs.shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).max()
        prior_px = px.shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).max()
        hr = (rs > prior_rs).iloc[-HISTORY:].astype(int).tolist()
        hp = (px > prior_px).iloc[-HISTORY:].astype(int).tolist()
        hr10, hp10 = hr[-WINDOW:], hp[-WINDOW:]
        pw = round(float(px.iloc[-1] / px.iloc[-6] - 1) * 100, 2)
        p15 = round(float(px.iloc[-1] / px.iloc[-16] - 1) * 100, 2)
        base = float(rs.iloc[-253])
        last_hr = [i for i, v in enumerate(hr10) if v]
        above = None
        if last_hr:
            pos = len(rs) - WINDOW + last_hr[-1]
            pv = prior_rs.iloc[pos]
            above = round(float(rs.iloc[pos] / pv - 1) * 100, 2) if np.isfinite(pv) and pv else None
        ema21 = float(px.ewm(span=21, adjust=False).mean().iloc[-1])
        sma50 = float(px.iloc[-50:].mean())
        mn, md, mr = macd4h_signal((h4 or {}).get(it["code"]), vti.index, hr10)
        lines[it["code"]], scores[it["code"]] = rs, sc
        extra[it["code"]] = {
            "hr": hr, "hp": hp, "pw": pw, "p15": p15,
            "sp": [round(float(v), 1) for v in (rs / base * 100).iloc[-15:]],
            "ago": (WINDOW - 1 - last_hr[-1]) if last_hr else None,
            "lead": lead_signal(hr10, hp10),
            "dp": round(float(px.iloc[-1] / px.iloc[-LOOKBACK:].max() - 1) * 100, 1),
            "mn": mn, "md": md, "mr": mr,
            "above": above, "rs_ratio": round(float(rs.iloc[-1] / rs.iloc[-LOOKBACK:].max()), 4),
            "d21": round((float(px.iloc[-1]) / ema21 - 1) * 100, 1), "d50": round((float(px.iloc[-1]) / sma50 - 1) * 100, 1),
            "px30": [round(float(v), 3) for v in (px.iloc[-RSL_N:] / px.iloc[-RSL_N] * 100)],
        }
    if not lines:
        return []
    sdf = pd.DataFrame(scores).T
    rating = (sdf.rank(pct=True) * 98 + 1).round().astype(int)
    by = {it["code"]: it for it in items}
    out = []
    for code in lines:
        it = by[code]
        out.append({"code": code, "country": it.get("country", code), "name": it["name"], "flag": it.get("flag", ""),
                    "index": it["index"], "ticker": it["ticker"], "tv": it.get("tv"), "usd": it["usd"],
                    "rating": [int(rating.loc[code, o]) for o in range(HISTORY - 1, -1, -1)],
                    **extra[code]})
    out.sort(key=lambda r: -r["rating"][-1])
    return out


def fx_history(cur):
    """USD por 1 unidad de moneda local, serie diaria (2 años), o None."""
    if cur == "USD" or cur not in FX_LIVE:
        return None
    tk, inv, _scale = FX_LIVE[cur]
    h = yf.Ticker(tk).history(period="2y")
    if h is None or h.empty:
        return None
    s = norm_index(h)["Close"].dropna()
    return (1.0 / s) if inv else s


def run_world(out_dir, now_utc):
    """Índices de todos los países frente a VTI -> data/world.json"""
    log("\n== Índices del mundo vs VTI ==")
    h = yf.Ticker("VTI").history(period="2y", auto_adjust=True)
    if h is None or h.empty:
        log("  ! VTI sin datos")
        return
    vti = norm_index(h)["Close"].dropna()
    local = now_utc.astimezone(ZoneInfo("America/New_York"))
    if len(vti) and vti.index[-1].date() == local.date() and local.hour + local.minute / 60 < 16.25:
        vti = vti.iloc[:-1]
    items, h4, fxc = [], {}, {}
    specs = []
    for code, cfg in COUNTRIES.items():
        if code == "us":
            for key, name, idx_name, ticker, tvs in US_INDICES:
                specs.append((key, code, cfg, name, idx_name, ticker, tvs))
        else:
            specs.append((code, code, cfg, cfg["name"], cfg["bench_name"], cfg["bench"], TV_INDEX.get(code)))
    for key, code, cfg, name, idx_name, ticker, tvs in specs:
        try:
            hh = yf.Ticker(ticker).history(period="2y", auto_adjust=True)
            if hh is None or hh.empty:
                log(f"  - {key}: {ticker} sin datos")
                continue
            ser = norm_index(hh)["Close"].dropna().reindex(vti.index).ffill(limit=3)
            usd = False
            if cfg["cur"] != "USD":
                if cfg["cur"] not in fxc:
                    fxc[cfg["cur"]] = fx_history(cfg["cur"])
                fx = fxc[cfg["cur"]]
                if fx is not None:
                    ser = ser * fx.reindex(vti.index).ffill(limit=5)
                    usd = True
            else:
                usd = True
            items.append({"code": key, "country": code, "name": name, "flag": cfg["flag"], "index": idx_name,
                          "ticker": ticker, "tv": tvs, "px": ser, "usd": usd})
            b = download_intraday([ticker], cfg["tz"], vti.index[-1])
            if ticker in b:
                h4[key] = b[ticker]
        except Exception as e:  # noqa: BLE001
            log(f"  ! {key}: {e}")
    rows = index_table(items, vti, h4)
    meta = {"benchmark": "VTI", "benchmark_name": "VTI (Vanguard Total Stock Market)",
            "last_date": vti.index[-1].strftime("%Y-%m-%d"), "window": WINDOW, "lookback": LOOKBACK,
            "generated_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")}
    dates = [d.strftime("%Y-%m-%d") for d in vti.index[-HISTORY:]]
    with open(os.path.join(out_dir, "world.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "dates": dates, "dates30": [d.strftime("%Y-%m-%d") for d in vti.index[-RSL_N:]],
                   "rows": rows}, f, ensure_ascii=False, separators=(",", ":"))
    log(f"  -> {len(rows)} índices · último día {meta['last_date']}")


def clean(v, nd=4):
    if v is None:
        return None
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return round(v, nd)
    return v


def core_pass(prices, bench, uni, usd, floor):
    """Primera pasada sobre todas las acciones con los datos hasta la última sesión de `bench`:
    métricas de cada acción, filas de la lista de líderes y acciones líquidas."""
    last = bench.index[-1]
    rows, sector_days, closes, stk = [], [dict() for _ in range(HISTORY)], {}, {}
    for ysym, df in prices.items():
        if df.index[-1] > last:
            df = df.loc[:last]
        try:
            m = analyze(df, bench)
        except Exception as e:  # noqa: BLE001
            log(f"    {ysym}: {e}")
            continue
        if m is None:
            continue
        value_usd = m["value_local"] * usd
        if m["price"] < floor["price"] or m["vol10"] < floor["vol10"] or value_usd < floor["value_usd"]:
            continue
        closes[ysym] = m["close"]          # las industrias usan todas las acciones líquidas
        if math.isfinite(m["score"]) and m.get("scores"):
            stk[ysym] = stk_entry(m, value_usd)
        if math.isnan(m["adr"]) or m["adr"] < floor["adr"]:
            continue
        info = uni[ysym]
        for i, ok in enumerate(m["hist"]):
            if ok:
                sd = sector_days[i]
                sd[info["sector"]] = sd.get(info["sector"], 0) + 1
        if m["qualifies"]:
            rows.append({**info, "price": clean(m["price"], 4), "adr": clean(m["adr"], 2),
                         "vol10": clean(m["vol10"], 0), "value_usd": clean(value_usd, 0),
                         "ago": m["ago"], "rs": clean(m["rs"], 6), "rs_ratio": clean(m["rs_ratio"], 4),
                         "above": clean(m["above"], 2), "lead": m["lead"], "dp": clean(m["dp"], 1),
                         "vr": m["vr"], "d21": m["d21"], "d50": m["d50"]})
    rows.sort(key=lambda r: (r["ago"], -(r["above"] or 0)))
    return rows, closes, stk, sector_days


def finish_tables(rows, closes, stk, bench, uni, h4, cut_h4=False):
    """Ratings, señal MACD 4h, datos de cada fila de líderes y tabla de industrias."""
    qual = {}
    for r in rows:
        qual[r["industry"]] = qual.get(r["industry"], 0) + 1
    add_ratings(stk)
    sess = bench.index
    last = bench.index[-1]
    if cut_h4:      # snapshot de un día pasado: solo barras de 4 h hasta ese día
        h4 = {y: s[s.index.get_level_values(0) <= last] for y, s in h4.items()}
    for ysym, v in stk.items():
        v["mn"], v["md"], v["mr"] = macd4h_signal(h4.get(ysym), sess, v["hr"][-WINDOW:])
    by_t = {uni[y]["t"]: v for y, v in stk.items()}
    for r in rows:                                    # lista de líderes: rating, gráficos y señales por acción
        v = by_t.get(r["t"])
        if v:
            r.update(mn=v["mn"], md=v["md"], mr=v["mr"], rt=v["rt"], rts=v["rts"], hr=v["hr"], hp=v["hp"], pw=v["pw"], p15=v["p15"])
            if v["mn"] and v["mn"] > 0:
                tol = min(max(0.1 * (r.get("adr") or 3.0), 0.3), 1.0)      # «casi iguales»: 0,3% a 1% según la volatilidad
                n = 15 if v["md"] is None else min(v["md"] + 1, 15)
                lv = key_level(v["bars"], n, tol, v["price"])
                if lv:
                    r.update(nv=lv[0], nn=lv[1], nk=lv[2], nd=lv[3])
        else:
            r.update(mn=None, md=None, mr=None)
    industries = industry_table(closes, uni, bench, qual, stk, h4, sess)
    return rows, industries


def write_snapshots(code, usd, floor, prices, bench, uni, h4, rows, industries, out_dir, history=True, keep=10):
    """Guarda las tablas de líderes e industrias de cada una de las últimas `keep` sesiones en data/hist/<pais>/<fecha>.json.

    La de hoy sale de la ejecución actual. Las de días anteriores que no existan todavía se recalculan con los datos
    hasta ese día (solo la primera vez); las que ya existen no se tocan. Los archivos de fechas fuera de la ventana se borran.
    Cada industria lleva también p1 y p2: sus acciones en RS1 y RS2 la sesión anterior (para el aviso de «0 a más»).
    """
    folder = os.path.join(out_dir, "hist", code)
    os.makedirs(folder, exist_ok=True)
    n = len(bench)
    dates = [bench.index[n - 1 - c].strftime("%Y-%m-%d") for c in range(keep) if n - 1 - c >= 0]
    have, prev = [], None
    for cut in range(len(dates) - 1, -1, -1):          # de la sesión más antigua a hoy
        D = dates[cut]
        path = os.path.join(folder, f"{D}.json")
        if cut == 0:
            r_k, i_k = rows, industries
        elif os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    i_old = json.load(f).get("industries", [])
                prev = {x["industry"]: (x.get("q1"), x.get("q2")) for x in i_old}
            except Exception:  # noqa: BLE001
                prev = None
            have.append(D)
            continue
        elif not history:
            prev = None
            continue
        else:
            bk = bench.iloc[:n - cut]
            log(f"  recalculando la sesión {D} ({cut} atrás)")
            r_k, c_k, s_k, _ = core_pass(prices, bk, uni, usd, floor)
            r_k, i_k = finish_tables(r_k, c_k, s_k, bk, uni, h4, cut_h4=True)
        for x in i_k:
            p = (prev or {}).get(x["industry"])
            x["p1"], x["p2"] = (p[0], p[1]) if p else (None, None)
        prev = {x["industry"]: (x.get("q1"), x.get("q2")) for x in i_k}
        idates = [d.strftime("%Y-%m-%d") for d in bench.index[max(0, n - cut - HISTORY):n - cut]]
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"date": D, "rows": r_k, "industries": i_k, "industry_dates": idates}, f, ensure_ascii=False, separators=(",", ":"))
        have.append(D)
    for fn in os.listdir(folder):                      # fuera de la ventana de 10 sesiones
        if fn.endswith(".json") and fn[:-5] not in dates:
            os.remove(os.path.join(folder, fn))
    return sorted(have)


def run_country(code, cfg, usd, now_utc, out_dir="data", history=True):
    defaults, floor = thresholds(cfg, usd)
    log(f"\n== {cfg['flag']} {cfg['name']} ({code}) · benchmark {cfg['bench']} ==")
    uni, raw_n = build_universe(code, cfg, usd, floor)
    log(f"  universo TradingView: {raw_n} · tras prefiltro: {len(uni)}")
    if not uni:
        return None
    bench = get_benchmark(cfg, now_utc)
    if bench is None or len(bench) < LOOKBACK + WINDOW:
        log("  ! benchmark sin datos suficientes")
        return None
    prices = download(list(uni))
    log(f"  series válidas: {len(prices)}")

    rows, closes, stk, sector_days = core_pass(prices, bench, uni, usd, floor)
    h4 = download_intraday(list(closes), cfg["tz"], bench.index[-1])
    log(f"  barras de 4 h disponibles: {len(h4)}")
    rows, industries = finish_tables(rows, closes, stk, bench, uni, h4)
    mon = download_monthly(list(stk))
    log(f"  series mensuales: {len(mon)}")
    macd_reg = {}
    monthly = monthly_scan(mon, stk, uni, macd_reg)
    log(f"  MACD mensual < 0: {monthly['negative']} de {monthly['evaluated']}")
    last_day = bench.index[-1].strftime("%Y-%m-%d")
    wk = {y: closes[y].dropna().resample("W-FRI").last().dropna() for y in stk if y in closes}
    wk = {y: c for y, c in wk.items() if len(c) >= 40}
    dy = {y: closes[y].dropna() for y in stk if y in closes}
    dy = {y: c for y, c in dy.items() if len(c) >= 60}
    weekly = tf_scan(wk, stk, uni, "%Y-%m-%d", last_day, macd_reg)
    daily = tf_scan(dy, stk, uni, "%Y-%m-%d", last_day, macd_reg)
    log(f"  MACD semanal < 0: {weekly['negative']} de {weekly['evaluated']} · diario < 0: {daily['negative']} de {daily['evaluated']}")
    rs_lead = rs_lead_scan(stk, uni, macd_reg)
    log(f"  RS alto antes que precio (5 sesiones): {rs_lead['count']} ({rs_lead['pending']} pendientes)")
    ind_dates = [d.strftime("%Y-%m-%d") for d in bench.index[-HISTORY:]]
    snap_dates = write_snapshots(code, usd, floor, prices, bench, uni, h4, rows, industries, out_dir, history)
    log(f"  sesiones guardadas para el selector de día: {len(snap_dates)}")

    dates = [d.strftime("%Y-%m-%d") for d in bench.index[-HISTORY:]]
    history_days = [{"date": d, "total": sum(sd.values()), "sectors": sd}
                    for d, sd in zip(dates, sector_days)]
    meta = {
        "code": code, "name": cfg["name"], "benchmark": cfg["bench"], "benchmark_name": cfg["bench_name"],
        "currency": cfg["cur"], "usd_per_unit": usd, "last_date": dates[-1],
        "generated_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "universe": raw_n, "scanned": len(prices),
        "lookback": LOOKBACK, "window": WINDOW, "adr_period": ADR_PERIOD,
        "defaults": defaults, "floor": floor, "industry_count": len(industries),
    }
    log(f"  -> {len(rows)} acciones califican · {len(industries)} industrias · último día {dates[-1]}")
    return {"meta": meta, "rows": rows, "history": history_days, "snap_dates": snap_dates,
            "sector_hist": {"dates": dates, "sectors": sector_history(stk, uni)},
            "monthly_macd": monthly, "weekly_macd": weekly, "daily_macd": daily, "macd_stocks": macd_reg, "rs_lead": rs_lead,
            "sector_rs": {"dates": [d.strftime("%Y-%m-%d") for d in bench.index[-RSL_N:]], "sectors": group_rs_lines(closes, uni, bench)},
            "industry_dates": ind_dates, "industries": industries}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--countries", default="", help="códigos separados por coma (vacío = todos)")
    ap.add_argument("--out", default="data")
    ap.add_argument("--no-live-fx", action="store_true")
    ap.add_argument("--no-world", action="store_true", help="no calcular los índices del mundo vs VTI")
    ap.add_argument("--no-history", action="store_true", help="no recalcular las sesiones anteriores para el selector de día")
    args = ap.parse_args()

    codes = [c.strip().lower() for c in args.countries.split(",") if c.strip()] or list(COUNTRIES)
    bad = [c for c in codes if c not in COUNTRIES]
    if bad:
        sys.exit(f"Códigos desconocidos: {bad}. Disponibles: {list(COUNTRIES)}")

    os.makedirs(args.out, exist_ok=True)
    now_utc = dt.datetime.now(dt.timezone.utc)
    live = {} if args.no_live_fx else refresh_fx()

    idx_path = os.path.join(args.out, "index.json")
    index = {}
    if os.path.exists(idx_path):
        try:
            index = json.load(open(idx_path, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            index = {}

    ok = 0
    for code in codes:
        cfg = COUNTRIES[code]
        usd = live.get(cfg["cur"], cfg["usd"])
        try:
            res = run_country(code, cfg, usd, now_utc, args.out, not args.no_history)
        except Exception as e:  # noqa: BLE001
            log(f"  ! {code} falló: {e}")
            continue
        if not res:
            continue
        with open(os.path.join(args.out, f"{code}.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, separators=(",", ":"))
        index[code] = {"name": cfg["name"], "last_date": res["meta"]["last_date"],
                       "qualifying": len(res["rows"]), "generated_at": res["meta"]["generated_at"]}
        ok += 1

    with open(idx_path, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    if not args.no_world:
        try:
            run_world(args.out, now_utc)
        except Exception as e:  # noqa: BLE001
            log(f"  ! índices del mundo: {e}")
    log(f"\nHecho: {ok}/{len(codes)} países actualizados")
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
