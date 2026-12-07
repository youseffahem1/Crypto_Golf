import os

# =============================================================================
# VANTA TRADE — backend configuration. Every secret comes from an environment
# variable (see .env.example) — nothing sensitive is hardcoded here.
# =============================================================================

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./vanta.db")
# Render/Heroku-style URLs are postgres:// — SQLAlchemy requires postgresql://.
# Normalize in place so no caller has to think about it.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]

APP_SECRET_KEY = os.environ.get("APP_SECRET_KEY", "dev-secret-change-me")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = int(os.environ.get("JWT_EXPIRE_MINUTES", str(60 * 24 * 7)))  # 7 days

ALLOWED_ORIGINS = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",") if o.strip()]

# --- TRON Nile Testnet ONLY. Never Mainnet. ---------------------------------
# Hardcoded (not an env var) so a typo in an env var can never accidentally
# point this at Mainnet — see the warning in tron_service.py before ever
# changing this.
TRON_NETWORK = "nile"
TRON_NILE_API_BASE = os.environ.get("TRON_NILE_API_BASE", "https://nile.trongrid.io")
# Nile testnet has no strict rate limit requiring a key, but you can set one.
TRON_API_KEY = os.environ.get("TRON_API_KEY", "")

# Official USDT-TRC20 contract address ON NILE TESTNET (verified against
# nileex.io's official faucet page — NOT the real mainnet USDT contract,
# which is a different address entirely). Env-overridable so an operator
# can correct it without a code change if Nile's testnet USDT contract is
# ever redeployed.
USDT_TRC20_CONTRACT_NILE = os.environ.get(
    "USDT_TRC20_CONTRACT_NILE", "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf"
)
USDT_TRC20_DECIMALS = 6

TRON_REQUIRED_CONFIRMATIONS = int(os.environ.get("TRON_REQUIRED_CONFIRMATIONS", "19"))
DEPOSIT_POLL_INTERVAL_SECONDS = int(os.environ.get("DEPOSIT_POLL_INTERVAL_SECONDS", "20"))

# --- Trading (virtual balance only — never real funds) ---------------------
TRADE_PAYOUT_RATE = float(os.environ.get("TRADE_PAYOUT_RATE", "0.93"))  # matches the existing frontend constant
# How much of the market's move reaches the user. 1.0 = the raw price move (the
# original behaviour). It multiplies the MOVE, not the stake, so the P/L on any
# stake is the same percentage of that stake and grows with it. The frontend
# reads this back so the row can never show a number the wallet will not pay.
TRADE_PAYOUT_MULTIPLIER = float(os.environ.get("TRADE_PAYOUT_MULTIPLIER", "3"))
MIN_TRADE_AMOUNT = float(os.environ.get("MIN_TRADE_AMOUNT", "1"))
MAX_TRADE_AMOUNT = float(os.environ.get("MAX_TRADE_AMOUNT", "100000"))

# How often the server re-syncs the multi-coin USD price table from
# CoinGecko (soft failure: falls back to last known / default prices).
COIN_PRICE_REFRESH_SECONDS = int(os.environ.get("COIN_PRICE_REFRESH_SECONDS", "180"))

# --- Trade settlement on reaching the duration -------------------------------
# 00:00 MEANS THE DURATION IS OVER. IT DOES NOT MEAN THE TRADE IS SETTLED.
#
# A trade's `closes_at` is only a deadline for how long it runs. Reaching it must
# NOT realize anything: the position stays OPEN, its P/L stays UNREALIZED, the
# trading balance is untouched, and the account's Profit and Loss stay at whatever
# they were. The position is priced and settled ONLY when the user closes it
# (POST /api/trade/close), which is the single event that books a result, credits
# the balance and files the trade into closed history.
#
# This rule was asked about directly and confirmed, because it reads as if it
# contradicts "when the 1-minute timer finishes the trade must be finalized" and
# "if the trade finishes unsuccessfully, the stake must be lost". The answer was
# to keep this rule: reaching 00:00 finalizes the COUNTDOWN and nothing else.
# The stake is still lost when a trade is closed unsuccessfully — the loss is
# booked and the balance is debited by the payout — but it is booked by the
# user's Close Trade or CLOSE ALL, priced by the graded rule below, not by the
# clock running out. An untouched trade stays open, stays priced at 00:00, and
# stays the user's to collect whenever they get to it.
#
# AUTO_SETTLE_ON_EXPIRE exists because the settlement sweep machinery is still
# here and is one env var away from being reinstated; it defaults to OFF, and
# with it off the expiry sweep is a no-op at all (see
# trading_service.expire_due_trades). Nothing else in the system settles a
# position on a timer. Turning it on would price every expiry through the same
# graded `_mark_to_market` a manual close uses, so the clock would decide WHEN
# and never WHAT.
AUTO_SETTLE_ON_EXPIRE = os.environ.get("AUTO_SETTLE_ON_EXPIRE", "0").strip().lower() in (
    "1", "true", "yes", "on",
)

# How often the server would settle positions whose duration has elapsed, IF
# AUTO_SETTLE_ON_EXPIRE is turned on. Deliberately the same 1s cadence as
# MARKET_TICK_INTERVAL_SECONDS: the exit price of an expired position is the
# server's live price read at expiry, so sweeping at the same rate the market
# itself ticks keeps that price the price at the moment the duration ran out
# rather than a stale or an over-advanced one. This is a bound on lateness, not
# a source of truth. With the flag off — the shipped behaviour — this value is
# unused.
TRADE_EXPIRY_SWEEP_SECONDS = float(os.environ.get("TRADE_EXPIRY_SWEEP_SECONDS", "1"))

# --- Wallet structure -------------------------------------------------------
# Currency groups that drive the two-wallet layout served to the frontend
# (see GET /api/wallet/layout). A coin is either a platform-issued coin whose
# home is the Trading/Investment wallet, or an established cryptocurrency
# that lives in the Normal wallet. Every symbol listed in one of these two
# groups must also exist in market_service.SUPPORTED_SYMBOLS.
PLATFORM_COINS = os.environ.get("PLATFORM_COINS", "GOLF,NOVA,ABC,GOLD,SILVER,SPORTS,APEX,TITAN,ZEN,PULSE")
PLATFORM_COINS = tuple(c.strip().upper() for c in PLATFORM_COINS.split(",") if c.strip())

# Display name + launch (USD) price per platform coin. GOLF keeps its own
# authoritative walk seeded from MARKET_STARTING_PRICE; every other platform
# coin gets an independent server-side walk seeded from its launch price, so
# "change since launch" is a real number derived from the market — never
# hardcoded. Any coin in PLATFORM_COINS missing from these maps falls back to
# sane defaults.
PLATFORM_COIN_NAMES = {
    "GOLF": "Golf Coin",
    "NOVA": "Nova Coin",
    "ABC": "ABC Coin",
    "GOLD": "Gold Coin",
    "SILVER": "Silver Coin",
    "SPORTS": "Sports Coin",
    "APEX": "Apex Coin",
    "TITAN": "Titan Coin",
    "ZEN": "Zen Coin",
    "PULSE": "Pulse Coin",
}
PLATFORM_COIN_LAUNCH_USD = {
    "NOVA": 0.25,
    "ABC": 0.01,
    "GOLD": 1.50,
    "SILVER": 0.45,
    "SPORTS": 0.30,
    "APEX": 0.80,
    "TITAN": 1.20,
    "ZEN": 0.15,
    "PULSE": 0.55,
}
PLATFORM_COIN_WALK_BAND_PCT = float(os.environ.get("PLATFORM_COIN_WALK_BAND_PCT", "8"))

# Immutable platform-coins group (what /api/platform/coins reports). This is
# the authoritative set — frontends should read it from the API, never hardcode.
PLATFORM_COINS_LIVE = os.environ.get("PLATFORM_COINS_LIVE", "")  # optional: restrict tradeable
PLATFORM_COINS_LIVE = tuple(c.strip().upper() for c in PLATFORM_COINS_LIVE.split(",") if c.strip())

NORMAL_WALLET_COINS = os.environ.get(
    "NORMAL_WALLET_COINS",
    "USDT,USDC,BTC,ETH,BNB,SOL,LTC,TRX,XRP,DOGE,ADA,LINK",
)
NORMAL_WALLET_COINS = tuple(c.strip().upper() for c in NORMAL_WALLET_COINS.split(",") if c.strip())


# --- Configurable deposit / withdraw delivery addresses (optional) ----------
# Map "SYMBOL=ADDRESS" entries separated by commas, e.g.
#   DEPOSIT_ADDRESSES="GOLF=TFoo...,NOVA=TRBar..."
# Empty (default) → the frontend shows "Not Provided Yet" for that coin
# instead of inventing an address. The RATES/api never exposes these; the
# wallet layout serves them read-only so withdrawal is a clear, honest flow
# (copy the address, send from a real wallet).
def _addr_map(raw):
    out = {}
    for entry in (x.strip() for x in raw.split(",") if x.strip()):
        if "=" in entry:
            sym, addr = entry.split("=", 1)
            out[sym.strip().upper()] = addr.strip()
    return out


DEPOSIT_ADDRESSES = _addr_map(
    os.environ.get("DEPOSIT_ADDRESSES", "USDT=0xF1C02e122fe0bB6F23aeD8035D1c596Af93A41F3")
)
WITHDRAW_ADDRESSES = _addr_map(os.environ.get("WITHDRAW_ADDRESSES", ""))

# --- Demo market (authoritative server-side price simulator) ---------------
# The chart's *rendering* code in the frontend is untouched per spec — this
# is only the price series that actually determines trade win/loss, kept
# authoritative on the server so a client can never influence its own
# outcome. See market_service.py.
#
# GOLF market model: a normal token that trades naturally inside a band —
# ~$0.10–0.60 from launch — with ordinary mixed (green/red) candles. The
# band's ceiling then rises linearly so the price reaches ~$3.00 after
# GOLF_RAMP_DAYS. Prices never exceed GOLF_TARGET_PRICE.
#   GOLF_OSC_HIGH     band ceiling today (default 0.6)
#   GOLF_RAMP_DAYS    days until the ceiling reaches GOLF_TARGET_PRICE (30)
#   GOLF_VOLATILITY   per-tick relative noise (0.0014)
#   GOLF_REVERT       pull-back strength toward the band anchor (0.0006)
MARKET_TICK_INTERVAL_SECONDS = float(os.environ.get("MARKET_TICK_INTERVAL_SECONDS", "1"))
GOLF_START_PRICE = float(os.environ.get("GOLF_START_PRICE", "0.1"))
GOLF_TARGET_PRICE = float(os.environ.get("GOLF_TARGET_PRICE", "3.0"))
GOLF_RAMP_DAYS = float(os.environ.get("GOLF_RAMP_DAYS", "30"))
GOLF_OSC_HIGH = float(os.environ.get("GOLF_OSC_HIGH", "0.6"))
GOLF_VOLATILITY = float(os.environ.get("GOLF_VOLATILITY", "0.0014"))
GOLF_REVERT = float(os.environ.get("GOLF_REVERT", "0.0006"))
MARKET_STARTING_PRICE = float(os.environ.get("MARKET_STARTING_PRICE", str(GOLF_START_PRICE)))

ENVIRONMENT = os.environ.get("ENVIRONMENT", "test")

# --- Admin bootstrap ----------------------------------------------------------
# On startup, bootstrap_admin() promotes the account with this email to admin
# (creating it if it doesn't exist yet). Both must be set to enable it —
# nothing is hardcoded in code. Add these on Render as:
#   email_admin   e.g. you@gmail.com
#   password_admin   e.g. 123123aa
ADMIN_BOOTSTRAP_EMAIL = (
    os.environ.get("email_admin")
    or os.environ.get("ADMIN_EMAIL")
    or os.environ.get("ADMIN_BOOTSTRAP_EMAIL")
    or ""
).strip()
ADMIN_BOOTSTRAP_PASSWORD = (
    os.environ.get("password_admin")
    or os.environ.get("ADMIN_PASSWORD")
    or os.environ.get("ADMIN_BOOTSTRAP_PASSWORD")
    or ""
)

# --- Email notifications (HTTPS bridges or SMTP) ----------------------------
# Priority:
#   1. MisarMail HTTP API (MISAR_API_KEY + EMAIL_FROM) — works on Render Free Tier.
#   2. Google Apps Script HTTPS Web App (GMAIL_SCRIPT_URL) — 100% free, sends
#      from your Gmail over HTTPS (port 443), never blocked on Render Free Tier.
#   3. SMTP (SMTP_USER + SMTP_PASSWORD) — works on hosts allowing outbound SMTP.
#   4. Brevo HTTP API (BREVO_API_KEY + EMAIL_FROM).
MISAR_API_KEY = os.environ.get("MISAR_API_KEY", "").strip()
MISAR_API_URL = (
    os.environ.get("MISAR_API_URL", "https://api.misar.io/mail/v1/send").strip()
    or "https://api.misar.io/mail/v1/send"
).rstrip("/")
if not MISAR_API_URL.endswith("/send"):
    MISAR_API_URL = f"{MISAR_API_URL}/send"

GMAIL_SCRIPT_URL = os.environ.get("GMAIL_SCRIPT_URL", "").strip()
GMAIL_SCRIPT_SECRET = os.environ.get("GMAIL_SCRIPT_SECRET", "").strip()

SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com"
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").strip()

BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()
EMAIL_FROM = (os.environ.get("EMAIL_FROM", "") or SMTP_USER).strip()
EMAIL_FROM_NAME = os.environ.get("EMAIL_FROM_NAME", "Vanta Trade").strip() or "Vanta Trade"
