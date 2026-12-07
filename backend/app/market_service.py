"""
Server-side authoritative demo market for GOLFUSDT. This is what actually
determines trade win/loss (see trading_service.py) — completely separate
from whatever the frontend's own chart-rendering code independently draws
for visual purposes. The frontend's existing candle-drawing/animation code
is untouched; this service only gives it a real, tamper-proof price series
to sync FROM (see GET /market/price and /market/candles).

The forming candle is advanced in memory on every tick and only
checkpointed to the SQLite file every CHECKPOINT_SECONDS. Previously the
DB was committed once per second, which touched backend/vanta.db every
tick — any file-watching dev server (Live Server, watchers…) reloaded the
page on every write, wiping the session and making the site "refresh every
second".

Simple bounded random walk, deliberately similar in shape to the existing
frontend's own local simulator (small noise + gentle drift + rare
impulses, clamped to a band) — there is no real underlying exchange for a
token that only exists in this test environment, so a fair, transparent,
non-gameable-by-the-client simulator standing in for the market is exactly
the "Simulation for the chart only" the spec calls for. The client can
never influence this value.
"""
import random
import json
import urllib.request
from datetime import datetime, timedelta
from sqlalchemy.orm import Session

from . import models
from .config import (
    MARKET_STARTING_PRICE, PLATFORM_COINS, PLATFORM_COIN_NAMES,
    PLATFORM_COIN_LAUNCH_USD, PLATFORM_COIN_WALK_BAND_PCT,
    GOLF_START_PRICE, GOLF_TARGET_PRICE, GOLF_RAMP_DAYS,
    GOLF_OSC_HIGH, GOLF_VOLATILITY, GOLF_REVERT,
)

SYMBOL = "GOLFUSDT"
CANDLE_INTERVAL_SECONDS = 60  # the 1m candle stays open a full 60s before a new one opens

# GOLF market model: the coin trades like a normal token within a natural
# band (currently ~$0.10–0.60) with ordinary up/down candles; the band's
# ceiling then rises slowly so the price reaches ~$3.00 after GOLF_RAMP_DAYS.
# Every tick adds symmetric relative noise plus a mild pull back toward the
# ceiling's anchor — so it oscillates organically (mixed green/red candles,
# wicks included) instead of marching straight up.
GOLF_START = float(GOLF_START_PRICE)
GOLF_TARGET = float(GOLF_TARGET_PRICE)
GOLF_RAMP_SECONDS = float(GOLF_RAMP_DAYS) * 86400.0
GOLF_OSC_HIGH = float(GOLF_OSC_HIGH)
GOLF_VOL = float(GOLF_VOLATILITY)
GOLF_REVERT = float(GOLF_REVERT)
GOLF_FLOOR = 0.30
PRICE_BAND_LOW = GOLF_FLOOR
PRICE_BAND_HIGH = GOLF_TARGET

# Platform coins that get their own independent authoritative price walk.
# GOLF uses the original single-walk machinery below (unchanged behaviour);
# every other configured platform coin (NOVA, ABC, …) runs its own bounded
# walk seeded from its launch price so change-% since launch is real data.
PLATFORM_WALK_SYMBOLS = tuple(
    s for s in PLATFORM_COINS if s and s != "GOLF"
)

# Extra-coins default metadata (used by /api/platform/coins fallback).
PLATFORM_EXTRA_META = {
    sym: {
        "name": PLATFORM_COIN_NAMES.get(sym, f"{sym} Coin"),
        "launch": float(PLATFORM_COIN_LAUNCH_USD.get(sym, 0.01)),
    }
    for sym in PLATFORM_WALK_SYMBOLS
}

# Every coin the platform lists for convert / invest. USDT is the accounting
# base unit (price 1.0). GOLF keeps its own authoritative walk below; the
# other coins use CoinGecko when reachable and fall back to these defaults,
# and platform walk coins (NOVA/ABC) resolve from their own walks.
SUPPORTED_SYMBOLS = (
    "USDT", "USDC", "BTC", "ETH", "SOL", "TRX", "BNB", "XRP", "DOGE", "ADA", "LINK", "LTC"
) + PLATFORM_COINS

DEFAULT_USD_PRICES = {
    "USDT": 1.0, "USDC": 1.0, "BTC": 77386.0, "ETH": 2434.95, "SOL": 94.82,
    "TRX": 0.3432, "BNB": 682.40, "XRP": 1.58, "DOGE": 0.18,
    "ADA": 0.82, "LINK": 22.41, "LTC": 82.15,
}
for _sym, _meta in PLATFORM_EXTRA_META.items():
    DEFAULT_USD_PRICES.setdefault(_sym, _meta["launch"])

COINGECKO_IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "TRX": "tron",
    "BNB": "binancecoin", "XRP": "ripple", "DOGE": "dogecoin",
    "ADA": "cardano", "LINK": "chainlink",
    "USDC": "usd-coin", "LTC": "litecoin",
}

# Live-ish USD price table for the coins above (server-side, refreshed from
# CoinGecko by main.py; GOLF resolved separately from its own tick).
_usd_prices = {k: v for k, v in DEFAULT_USD_PRICES.items() if k != "USDT"}

# How often the in-memory market state is written back to the SQLite file.
CHECKPOINT_SECONDS = 300

# In-memory market state, updated every tick without touching the disk.
_state = {"forming": None, "closed": [], "wave_dir": 1, "wave_ticks": 0}
_last_checkpoint = None

# ============================================================================
# Per-coin authoritative walks for the other platform coins (NOVA, ABC, …).
# Each coin gets its OWN independent bounded random walk seeded from its
# launch price, checkpointed to the candles table under "<SYM>USDT". The
# client can never influence these values — same guarantee as GOLF.
# ============================================================================
_extra_states = {
    sym: {
        "forming": None, "closed": [],
        "start": float(meta["launch"]),
        "lo": float(meta["launch"]) * (1.0 - PLATFORM_COIN_WALK_BAND_PCT / 100.0),
        "hi": float(meta["launch"]) * (1.0 + PLATFORM_COIN_WALK_BAND_PCT / 100.0),
        "wave_dir": 1, "wave_ticks": 0,
    }
    for sym, meta in PLATFORM_EXTRA_META.items()
}
_extra_last_checkpoint = None


def extra_candle_symbol(sym: str) -> str:
    return sym + "USDT"


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _row_dict(row, symbol=SYMBOL):
    return {
        "symbol": symbol, "open": row.open, "high": row.high,
        "low": row.low, "close": row.close, "open_time": row.open_time,
    }


def _candle_orm(c):
    return models.Candle(
        symbol=c["symbol"], open=c["open"], high=c["high"],
        low=c["low"], close=c["close"], open_time=c["open_time"],
    )


def _last_db_candle(db: Session):
    return (
        db.query(models.Candle).filter_by(symbol=SYMBOL)
        .order_by(models.Candle.open_time.desc()).first()
    )


def ensure_seeded(db: Session):
    """Idempotent: seeds an initial candle history for GOLF and every other
    configured platform coin (each from its own launch price) if none exists
    yet."""
    _reseed_golf_if_out_of_band(db)
    _seed_golf(db)
    for sym in list(_extra_states.keys()):
        _seed_extra(db, sym)


def _reseed_golf_if_out_of_band(db: Session):
    """If the persisted GOLF series was seeded under an older price model
    outside the current weekly schedule, drop it so it re-seeds from
    GOLF_START (~$0.3333)."""
    first = db.query(models.Candle).filter_by(symbol=SYMBOL) \
        .order_by(models.Candle.open_time.asc()).first()
    last = _last_db_candle(db)
    if last is None or first is None:
        return
    elapsed_days = max(0.0, (last.open_time - first.open_time).total_seconds() / 86400.0)
    if last.close > GOLF_TARGET * 1.001 or last.close < GOLF_FLOOR * 0.9:
        db.query(models.Candle).filter_by(symbol=SYMBOL).delete()
        db.commit()
    elif elapsed_days < 7.0 and (last.close < 0.30 or last.close > 0.37):
        db.query(models.Candle).filter_by(symbol=SYMBOL).delete()
        db.commit()


def _seed_golf(db: Session):
    exists = db.query(models.Candle).filter_by(symbol=SYMBOL).first()
    if exists:
        return
    now = datetime.utcnow()
    # ~4h of seeded history in Week 1 (~$0.3333, band $0.31-$0.36).
    price = GOLF_START
    ceil = GOLF_OSC_HIGH
    anchor = GOLF_START
    rows = []
    for i in range(240):
        open_ = price
        pull = (anchor - price) * GOLF_REVERT * CANDLE_INTERVAL_SECONDS
        noise = price * random.uniform(-GOLF_VOL, GOLF_VOL) * 8.0
        impulse = price * random.uniform(-GOLF_VOL, GOLF_VOL) * 16.0 if random.random() < 0.04 else 0.0
        close = _clamp(open_ + pull + noise + impulse, 0.31, ceil)
        high = max(open_, close) + open_ * random.uniform(0.001, 0.005)
        low = min(open_, close) - open_ * random.uniform(0.001, 0.005)
        rows.append(models.Candle(
            symbol=SYMBOL, open=open_, high=high, low=low, close=close,
            open_time=now - timedelta(seconds=(240 - i) * CANDLE_INTERVAL_SECONDS),
        ))
        price = close
    db.add_all(rows)
    db.commit()


def _seed_extra(db: Session, sym: str):
    st = _extra_states[sym]
    c_sym = extra_candle_symbol(sym)
    exists = db.query(models.Candle).filter_by(symbol=c_sym).first()
    if exists:
        return
    now = datetime.utcnow()
    launch, lo, hi = st["start"], st["lo"], st["hi"]
    target = launch * (1.0 + random.uniform(-PLATFORM_COIN_WALK_BAND_PCT / 200.0, PLATFORM_COIN_WALK_BAND_PCT / 100.0))
    price = launch
    rows = []
    for i in range(120):
        t = (i + 1) / 120.0
        base = launch + (target - launch) * t
        open_ = price
        close = _clamp(base + random.uniform(-abs(hi) * 0.01, abs(hi) * 0.01), lo, hi)
        high = max(open_, close) + abs(random.uniform(lo, hi)) * 0.001
        low = min(open_, close) - abs(random.uniform(lo, hi)) * 0.001
        rows.append(models.Candle(
            symbol=c_sym, open=open_, high=high, low=low, close=close,
            open_time=now - timedelta(seconds=(120 - i) * CANDLE_INTERVAL_SECONDS),
        ))
        price = close
    db.add_all(rows)
    db.commit()


def _merge_in_memory(db: Session, state, candle_symbol: str):
    """Write one walk's closed/forming candles into the DB, merging by
    open_time so a checkpoint never duplicates a candle."""
    last = db.query(models.Candle).filter_by(symbol=candle_symbol) \
        .order_by(models.Candle.open_time.desc()).first()

    for c in state["closed"]:
        if last is not None and last.open_time == c["open_time"]:
            last.open, last.high, last.low, last.close = (
                c["open"], c["high"], c["low"], c["close"],
            )
        else:
            db.add(_candle_orm(c))

    f = state["forming"]
    if f is not None:
        if last is not None and last.open_time == f["open_time"]:
            last.open, last.high, last.low, last.close = f["open"], f["high"], f["low"], f["close"]
        else:
            db.add(_candle_orm(f))

    state["closed"] = []


def _checkpoint(db: Session):
    """Write the accumulated in-memory GOLF candles back to the DB. Runs
    rarely (every CHECKPOINT_SECONDS), so the SQLite file is not touched
    every tick."""
    _merge_in_memory(db, _state, SYMBOL)
    db.commit()

    count = db.query(models.Candle).filter_by(symbol=SYMBOL).count()
    if count > 2000:
        old = (
            db.query(models.Candle).filter_by(symbol=SYMBOL)
            .order_by(models.Candle.open_time.asc()).limit(count - 2000).all()
        )
        for row in old:
            db.delete(row)
        db.commit()


def _extra_checkpoint(db: Session):
    for sym, st in _extra_states.items():
        _merge_in_memory(db, st, extra_candle_symbol(sym))
    db.commit()


def _golf_band(db: Session):
    """Weekly rising band (lo, hi, anchor) anchored to the first GOLF candle:
      Week 1 (days 0-7):  ~$0.3333 ($1 / 3)
      Week 2 (days 7-14): ~$0.5000 (2 GOLF = $1)
      Week 3 (days 14-21): ~$0.7200
      Week 4 (days 21-28): ~$0.9200 (just before $1)
      Week 5+ (days 28+):  $1.00+ rising toward GOLF_TARGET
    """
    first = db.query(models.Candle).filter_by(symbol=SYMBOL) \
        .order_by(models.Candle.open_time.asc()).first()
    newest = db.query(models.Candle).filter_by(symbol=SYMBOL) \
        .order_by(models.Candle.open_time.desc()).first()
    if first is None or newest is None:
        return (0.31, GOLF_OSC_HIGH, GOLF_START)
    days = max(0.0, (newest.open_time - first.open_time).total_seconds() / 86400.0)
    if days < 7.0:
        return (0.31, GOLF_OSC_HIGH, GOLF_START)
    if days < 14.0:
        return (0.47, 0.53, 0.50)
    if days < 21.0:
        return (0.68, 0.76, 0.72)
    if days < 28.0:
        return (0.87, 0.98, 0.92)
    extra_frac = min(1.0, (days - 28.0) / 28.0)
    anchor = min(GOLF_TARGET, 1.05 + (GOLF_TARGET - 1.05) * extra_frac)
    return (anchor * 0.94, min(GOLF_TARGET, anchor * 1.06), anchor)


def _golf_ceiling(db: Session) -> float:
    return _golf_band(db)[1]


def tick(db: Session):
    """Advances the market by one server tick — called periodically by the
    background loop in main.py. Advances GOLF AND every other configured
    platform coin. Either nudges the currently-forming candle or closes it
    and opens a new one, using plain OHLC-consistent math (high always >=
    max(open,close), low always <= min(open,close)). Updates live in memory;
    the DB is checkpointed rarely."""
    now = datetime.utcnow()
    global _last_checkpoint

    if _state["forming"] is None:
        last = _last_db_candle(db)
        if last is None:
            _seed_golf(db)
            last = _last_db_candle(db)
        lo, hi, anc = _golf_band(db)
        _state["forming"] = {
            "symbol": SYMBOL, "open": last.open, "high": last.high,
            "low": last.low, "close": last.close, "open_time": last.open_time,
            "lo": lo, "ceil": hi, "anchor": anc,
        }
        _last_checkpoint = now

    forming = _state["forming"]
    age = (now - forming["open_time"]).total_seconds()

    band_lo = forming.get("lo") or 0.31
    band_hi = min(forming.get("ceil") or GOLF_OSC_HIGH, PRICE_BAND_HIGH)
    band_span = max(0.01, band_hi - band_lo)
    anchor = forming.get("anchor") or (band_lo + band_span * 0.5)

    # Natural alternating up/down swing waves (8–18s each) so live trading
    # smoothly moves through BOTH gains and losses instead of sticking at the
    # ceiling or drifting one way.
    wave_ticks = int(_state.get("wave_ticks", 0)) - 1
    wave_dir = int(_state.get("wave_dir", 1)) or 1
    if forming["close"] >= band_lo + band_span * 0.85:
        wave_dir = -1
        wave_ticks = random.randint(10, 18)
    elif forming["close"] <= band_lo + band_span * 0.18:
        wave_dir = 1
        wave_ticks = random.randint(10, 18)
    elif wave_ticks <= 0:
        wave_dir = -wave_dir
        wave_ticks = random.randint(8, 18)
    _state["wave_dir"] = wave_dir
    _state["wave_ticks"] = wave_ticks

    pull = (anchor - forming["close"]) * GOLF_REVERT
    wave_step = forming["close"] * wave_dir * (GOLF_VOL * 0.55)
    noise = forming["close"] * random.uniform(-GOLF_VOL * 0.85, GOLF_VOL * 0.85)
    impulse = forming["close"] * random.uniform(-GOLF_VOL * 2.5, GOLF_VOL * 2.5) if random.random() < 0.03 else 0.0
    new_close = _clamp(forming["close"] + pull + wave_step + noise + impulse, band_lo, band_hi)

    if age >= CANDLE_INTERVAL_SECONDS:
        closed = dict(forming)
        _state["closed"].append(closed)
        lo, hi, anc = _golf_band(db)
        _state["forming"] = {
            "symbol": SYMBOL, "open": closed["close"],
            "high": max(closed["close"], new_close),
            "low": min(closed["close"], new_close),
            "close": new_close, "open_time": now,
            "lo": lo, "ceil": hi, "anchor": anc,
        }
    else:
        forming["close"] = new_close
        forming["high"] = max(forming["high"], new_close)
        forming["low"] = min(forming["low"], new_close)

    if _last_checkpoint is None or (now - _last_checkpoint).total_seconds() >= CHECKPOINT_SECONDS:
        _checkpoint(db)
        _last_checkpoint = now

    _tick_extras(db, now)


def _tick_extras(db: Session, now: datetime):
    global _extra_last_checkpoint
    for sym, st in _extra_states.items():
        c_sym = extra_candle_symbol(sym)
        if st["forming"] is None:
            last = db.query(models.Candle).filter_by(symbol=c_sym) \
                .order_by(models.Candle.open_time.desc()).first()
            if last is None:
                _seed_extra(db, sym)
                last = db.query(models.Candle).filter_by(symbol=c_sym) \
                    .order_by(models.Candle.open_time.desc()).first()
            st["forming"] = {
                "symbol": c_sym, "open": last.open, "high": last.high,
                "low": last.low, "close": last.close, "open_time": last.open_time,
            }

        forming = st["forming"]
        age = (now - forming["open_time"]).total_seconds()
        span = st["hi"] - st["lo"]
        mid = (st["lo"] + st["hi"]) * 0.5
        w_ticks = int(st.get("wave_ticks", 0)) - 1
        w_dir = int(st.get("wave_dir", 1)) or 1
        if forming["close"] >= st["lo"] + span * 0.85:
            w_dir = -1
            w_ticks = random.randint(10, 18)
        elif forming["close"] <= st["lo"] + span * 0.15:
            w_dir = 1
            w_ticks = random.randint(10, 18)
        elif w_ticks <= 0:
            w_dir = -w_dir
            w_ticks = random.randint(8, 18)
        st["wave_dir"] = w_dir
        st["wave_ticks"] = w_ticks

        pull = (mid - forming["close"]) * 0.002
        wave_step = w_dir * span * 0.0045
        noise = random.uniform(-span * 0.005, span * 0.005)
        impulse = random.uniform(-span * 0.012, span * 0.012) if random.random() < 0.03 else 0.0
        new_close = _clamp(forming["close"] + pull + wave_step + noise + impulse, st["lo"], st["hi"])

        if age >= CANDLE_INTERVAL_SECONDS:
            closed = dict(forming)
            st["closed"].append(closed)
            st["forming"] = {
                "symbol": c_sym, "open": closed["close"],
                "high": max(closed["close"], new_close),
                "low": min(closed["close"], new_close),
                "close": new_close, "open_time": now,
            }
        else:
            forming["close"] = new_close
            forming["high"] = max(forming["high"], new_close)
            forming["low"] = min(forming["low"], new_close)

    if _extra_last_checkpoint is None or (now - _extra_last_checkpoint).total_seconds() >= CHECKPOINT_SECONDS:
        _extra_checkpoint(db)
        _extra_last_checkpoint = now


def _extra_current(db: Session, sym: str) -> float:
    st = _extra_states.get(sym)
    if not st:
        return 0.0
    if st["forming"] is not None:
        return st["forming"]["close"]
    if st["closed"]:
        return st["closed"][-1]["close"]
    last = db.query(models.Candle).filter_by(symbol=extra_candle_symbol(sym)) \
        .order_by(models.Candle.open_time.desc()).first()
    return last.close if last else st["start"]


def get_current_price(db: Session, symbol: str = "GOLF") -> float:
    """Server-authoritative current price of a platform coin. GOLF keeps the
    original walk; NOVA/ABC/… use their own independent walks."""
    if symbol != "GOLF":
        return _extra_current(db, symbol)
    if _state["forming"] is not None:
        return _state["forming"]["close"]
    if _state["closed"]:
        return _state["closed"][-1]["close"]
    last = _last_db_candle(db)
    return last.close if last else MARKET_STARTING_PRICE


def get_candles(db: Session, symbol: str = SYMBOL, limit: int = 150) -> list:
    """Candle history for a platform coin. `symbol` is the paired candle
    id (default "GOLFUSDT"); extra coins accept "<SYM>USDT"."""
    if symbol != SYMBOL:
        return _extra_candles(db, symbol, limit)

    rows = (
        db.query(models.Candle).filter_by(symbol=SYMBOL)
        .order_by(models.Candle.open_time.desc()).limit(limit).all()
    )

    mem = {}
    for c in _state["closed"]:
        mem[c["open_time"]] = c
    if _state["forming"] is not None:
        mem[_state["forming"]["open_time"]] = _state["forming"]

    out = []
    for row in rows:
        mine = mem.get(row.open_time)
        out.append(mine if mine is not None else _row_dict(row))

    out.reverse()

    newest = out[-1]["open_time"] if out else None
    extra = [c for c in _state["closed"] if newest is None or c["open_time"] > newest]
    extra.sort(key=lambda c: c["open_time"])
    if _state["forming"] is not None and (newest is None or _state["forming"]["open_time"] > newest):
        extra.append(_state["forming"])
    out = (out + extra)[-limit:]

    return out


def _extra_candles(db: Session, candle_symbol: str, limit: int) -> list:
    coin = candle_symbol[:-4] if candle_symbol.endswith("USDT") else candle_symbol
    st = _extra_states.get(coin)
    rows = (
        db.query(models.Candle).filter_by(symbol=candle_symbol)
        .order_by(models.Candle.open_time.desc()).limit(limit).all()
    )

    mem = {}
    if st:
        for c in st["closed"]:
            mem[c["open_time"]] = c
        if st["forming"] is not None:
            mem[st["forming"]["open_time"]] = st["forming"]

    out = []
    for row in rows:
        mine = mem.get(row.open_time)
        out.append(mine if mine is not None else _row_dict(row, candle_symbol))
    out.reverse()

    newest = out[-1]["open_time"] if out else None
    extra = [c for c in (st["closed"] if st else []) if newest is None or c["open_time"] > newest]
    extra.sort(key=lambda c: c["open_time"])
    if st and st["forming"] is not None and (newest is None or st["forming"]["open_time"] > newest):
        extra.append(st["forming"])
    return (out + extra)[-limit:]


def platform_launch_price(symbol: str) -> float:
    """USD price the platform coin launched at — the denominator for every
    change-% / performance figure, so it is always derived, never invented."""
    if symbol == "GOLF":
        return MARKET_STARTING_PRICE
    meta = PLATFORM_EXTRA_META.get(symbol, {})
    return float(meta.get("launch", DEFAULT_USD_PRICES.get(symbol, 0.0)))


def get_change_pct(db: Session, symbol: str) -> float:
    """Percent change of a platform coin since launch (real, derived)."""
    price = get_current_price(db, symbol)
    launch = platform_launch_price(symbol)
    if not launch:
        return 0.0
    return round((price - launch) / launch * 100.0, 2)


# =============================================================================
# Multi-coin USD prices (for Convert / Invest on any listed currency)
# =============================================================================

def get_usd_price(db: Session, symbol: str) -> float:
    """Server-authoritative USD/coin price used for all conversions.
    USDT is the base unit (1.0); GOLF and every other platform coin resolve
    from their own live walks; the remaining coins use the CoinGecko-
    refreshed table (or last-known default value)."""
    if symbol == "USDT":
        return 1.0
    if symbol == "GOLF":
        return get_current_price(db)
    if symbol in _extra_states:
        return _extra_current(db, symbol)
    return _usd_prices.get(symbol) or DEFAULT_USD_PRICES.get(symbol, 0.0)


def get_all_usd_prices(db: Session) -> dict:
    """Price for every listed symbol in USDT (USDT itself = 1.0)."""
    out = {}
    for s in SUPPORTED_SYMBOLS:
        out[s] = get_usd_price(db, s)
    return out


def refresh_prices_from_coingecko() -> bool:
    """Best-effort refresh of the coin price table from CoinGecko. Never
    raises — on any network/parse failure it silently keeps the last good /
    default prices, so conversion simply continues on fallbacks."""
    try:
        ids = ",".join(COINGECKO_IDS.values())
        url = (
            "https://api.coingecko.com/api/v3/simple/price"
            f"?ids={ids}&vs_currencies=usd"
        )
        req = urllib.request.Request(
            url, headers={"User-Agent": "vanta-trade/1.0", "Accept": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for sym, cid in COINGECKO_IDS.items():
            usd = data.get(cid, {}).get("usd")
            if isinstance(usd, (int, float)) and usd > 0:
                _usd_prices[sym] = float(usd)
        return True
    except Exception:
        return False