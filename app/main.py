import os, secrets, hashlib, base64, urllib.parse, time, logging, re, asyncio, json
from datetime import datetime, timezone
from typing import Optional
import httpx
import websockets
from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, Request, HTTPException, Form, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy import create_engine, text, inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from app.research import analyze_candles, backtest_directional_proxy, analyze_digital_contract, backtest_digital_contract, backtest_digit_strategy, backtest_digit_walk_forward, backtest_higher_lower_strategy, backtest_digit_archive_sessions, backtest_digit_probability_validation, scan_digit_contracts
from app.paper_engine import evaluate_contract, session_stop_reason, payout_aware_result, backtest_bot_directional_baseline, payout_economics, payout_aware_holdout_evaluation, wilson_confidence_interval_percent, summarize_payout_history, compare_strategy_histories, paper_entry_gate
from app.tick_archive import create_tick_archive_tables, save_tick_collection
from app.tick_collector import BATCH_SIZE, run_public_tick_collector
from app.research_readiness import assess_market_readiness

APP_ID = os.getenv("DERIV_APP_ID", "d-2tj63j6")
TRACKING_TOKEN = os.getenv("DERIV_TRACKING_TOKEN", "MG9M")
AFFILIATE_ID = os.getenv("DERIV_AFFILIATE_ID", "")
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./777_local.db")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
if DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("godmode")
engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})
app = FastAPI(title="777 GODMODE AI", version="0.2.0")
app.add_middleware(SessionMiddleware, secret_key=os.getenv("SESSION_SECRET", "CHANGE-ME-before-deploy"), https_only=os.getenv("COOKIE_SECURE","true").lower()=="true", same_site="lax")
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app.mount("/static", StaticFiles(directory=os.path.join(BASE_DIR, "static")), name="static")

def db_init():
    id_type = "SERIAL PRIMARY KEY" if engine.dialect.name == "postgresql" else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with engine.begin() as c:
        c.execute(text(f"""CREATE TABLE IF NOT EXISTS users (
          id {id_type}, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
          is_admin INTEGER DEFAULT 0, partnership_status TEXT DEFAULT 'pending',
          deriv_loginid TEXT, deriv_token_enc TEXT, created_at TEXT NOT NULL)"""))
        c.execute(text(f"""CREATE TABLE IF NOT EXISTS trades (
          id {id_type}, user_id INTEGER NOT NULL, symbol TEXT, contract_type TEXT,
          direction TEXT, stake REAL, duration INTEGER, confidence REAL, martingale_level INTEGER,
          mode TEXT, status TEXT, buy_price REAL, sell_price REAL, payout REAL, profit REAL,
          notes TEXT, created_at TEXT NOT NULL, closed_at TEXT)"""))
        c.execute(text(f"""CREATE TABLE IF NOT EXISTS strategy_bots (
          id {id_type}, user_id INTEGER NOT NULL, name TEXT NOT NULL, market TEXT NOT NULL,
          contract TEXT NOT NULL, expiry_ticks INTEGER NOT NULL, stake REAL NOT NULL,
          max_session_loss_stakes INTEGER NOT NULL, max_consecutive_rounds INTEGER NOT NULL,
          digit INTEGER NOT NULL, entry_rule TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'paper_research',
          created_at TEXT NOT NULL)"""))
        c.execute(text(f"""CREATE TABLE IF NOT EXISTS bot_sessions (
          id {id_type}, user_id INTEGER NOT NULL, bot_id INTEGER NOT NULL,
          status TEXT NOT NULL, rounds_completed INTEGER NOT NULL DEFAULT 0,
          realized_pnl REAL NOT NULL DEFAULT 0, stop_reason TEXT,
          started_at TEXT NOT NULL, updated_at TEXT NOT NULL)"""))
        bot_columns = {col["name"] for col in inspect(engine).get_columns("strategy_bots")}
        if "take_profit_stakes" not in bot_columns:
            c.execute(text("ALTER TABLE strategy_bots ADD COLUMN take_profit_stakes REAL NOT NULL DEFAULT 3"))
        if "currency" not in bot_columns:
            c.execute(text("ALTER TABLE strategy_bots ADD COLUMN currency TEXT NOT NULL DEFAULT 'USD'"))
        if "expiry_unit" not in bot_columns:
            c.execute(text("ALTER TABLE strategy_bots ADD COLUMN expiry_unit TEXT NOT NULL DEFAULT 't'"))
        if "barrier_offset" not in bot_columns:
            c.execute(text("ALTER TABLE strategy_bots ADD COLUMN barrier_offset REAL NOT NULL DEFAULT 0"))
        c.execute(text(f"""CREATE TABLE IF NOT EXISTS bot_paper_rounds (
          id {id_type}, user_id INTEGER NOT NULL, bot_id INTEGER NOT NULL,
          session_id INTEGER NOT NULL, round_number INTEGER NOT NULL,
          entry_quote TEXT NOT NULL, exit_quote TEXT NOT NULL,
          entry_epoch INTEGER NOT NULL, exit_epoch INTEGER NOT NULL,
          outcome TEXT NOT NULL, result_r REAL NOT NULL, created_at TEXT NOT NULL)"""))
        round_columns = {col["name"] for col in inspect(engine).get_columns("bot_paper_rounds")}
        for column, definition in {"ask_price":"REAL","payout":"REAL","currency":"TEXT","net_profit":"REAL"}.items():
            if column not in round_columns:
                c.execute(text(f"ALTER TABLE bot_paper_rounds ADD COLUMN {column} {definition}"))
        create_tick_archive_tables(c, id_type)
        c.execute(text(f"""CREATE TABLE IF NOT EXISTS tick_collector_subscriptions (
          id {id_type},
          user_id INTEGER NOT NULL,
          bot_id INTEGER NOT NULL,
          symbol TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 1,
          started_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          UNIQUE(user_id,bot_id)
        )"""))
        c.execute(text("""CREATE INDEX IF NOT EXISTS ix_tick_collector_subscriptions_symbol_active
          ON tick_collector_subscriptions(symbol,active)"""))
        c.execute(text("""CREATE TABLE IF NOT EXISTS tick_collector_state (
          symbol TEXT PRIMARY KEY,
          status TEXT NOT NULL,
          started_at TEXT,
          last_tick_at TEXT,
          last_capture_at TEXT,
          ticks_received BIGINT NOT NULL DEFAULT 0,
          batches_saved INTEGER NOT NULL DEFAULT 0,
          reconnects INTEGER NOT NULL DEFAULT 0,
          last_error TEXT,
          quality_status TEXT,
          quality_detail TEXT,
          updated_at TEXT NOT NULL
        )"""))
        c.execute(text(f"""CREATE TABLE IF NOT EXISTS learning_notes (
          id {id_type}, trade_id INTEGER NOT NULL, category TEXT, review TEXT,
          created_at TEXT NOT NULL)"""))
db_init()
PAPER_TASKS = {}
TICK_COLLECTOR_TASKS = {}

def update_collector_state(symbol, **values):
    allowed = {"status","started_at","last_tick_at","last_capture_at","ticks_received",
               "batches_saved","reconnects","last_error","quality_status","quality_detail"}
    updates = {key:value for key,value in values.items() if key in allowed}
    if not updates:
        return
    updates["updated_at"] = now()
    with engine.begin() as connection:
        exists = connection.execute(text("SELECT symbol FROM tick_collector_state WHERE symbol=:s"),
                                    {"s":symbol}).first()
        if exists:
            assignments = ", ".join(f"{key}=:{key}" for key in updates)
            connection.execute(text(f"UPDATE tick_collector_state SET {assignments} WHERE symbol=:symbol"),
                               {**updates,"symbol":symbol})
        else:
            fields = ["symbol", *updates.keys()]
            params = {**updates,"symbol":symbol}
            placeholders = ", ".join(":"+key for key in fields)
            connection.execute(text(f"INSERT INTO tick_collector_state ({', '.join(fields)}) VALUES ({placeholders})"),
                               params)


async def start_collector_task(symbol):
    existing = TICK_COLLECTOR_TASKS.get(symbol)
    if existing and not existing.done():
        return existing
    async def runner():
        update_collector_state(symbol,status="CONNECTING",last_error=None)
        def on_event(event):
            kind = event.get("type")
            if kind == "tick":
                update_collector_state(symbol,status="RUNNING",last_tick_at=event.get("at"),
                    ticks_received=event.get("ticks_received"))
            elif kind == "batch_saved":
                update_collector_state(symbol,status="RUNNING",last_capture_at=event.get("at"),
                    batches_saved=event.get("batches_saved"),
                    quality_status=event.get("quality_status"),quality_detail=event.get("quality_detail"))
            elif kind == "reconnect":
                update_collector_state(symbol,status="RECONNECTING",
                    reconnects=event.get("reconnects"),last_error=event.get("reason"))
            elif kind == "connected":
                update_collector_state(symbol,status="RUNNING",last_error=None)
            elif kind == "stopped":
                update_collector_state(symbol,status="STOPPED")
        try:
            await run_public_tick_collector(engine,symbol,on_event=on_event)
        finally:
            active = False
            with engine.connect() as connection:
                active = connection.execute(text("SELECT 1 FROM tick_collector_subscriptions WHERE symbol=:s AND active=1 LIMIT 1"),
                                            {"s":symbol}).first() is not None
            update_collector_state(symbol,status="RESTART_PENDING" if active else "STOPPED")
            TICK_COLLECTOR_TASKS.pop(symbol,None)
    task=asyncio.create_task(runner())
    TICK_COLLECTOR_TASKS[symbol]=task
    return task

# A process restart cannot safely resume an in-memory market stream.
with engine.begin() as _c:
    _c.execute(text("""UPDATE bot_sessions SET status='PAUSED',
      stop_reason='Server restarted; restart the paper session to reconnect the feed',
      updated_at=:t WHERE status IN ('RUNNING_FEED','ARMED_WAITING_FOR_FEED')"""), {"t": datetime.now(timezone.utc).isoformat()})

@app.on_event("startup")
async def resume_tick_collectors():
    """Resume opt-in collection subscriptions after an application restart."""
    with engine.connect() as connection:
        symbols = connection.execute(text("""SELECT DISTINCT symbol FROM tick_collector_subscriptions
          WHERE active=1""")).scalars().all()
    for symbol in symbols:
        await start_collector_task(symbol)


@app.on_event("shutdown")
async def pause_tick_collector_processes():
    """Close sockets cleanly; durable subscriptions remain active for next startup."""
    tasks=list(TICK_COLLECTOR_TASKS.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks,return_exceptions=True)


def fernet():
    secret = os.getenv("TOKEN_ENCRYPTION_KEY")
    if not secret:
        raise RuntimeError("TOKEN_ENCRYPTION_KEY is not configured")
    # Derive a Fernet-compatible key from the deployment secret.
    derived = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(derived)

def now():
    return datetime.now(timezone.utc).isoformat()

def hash_password(password: str):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310000)
    return base64.b64encode(salt + digest).decode()

def verify_password(password, encoded):
    raw = base64.b64decode(encoded.encode())
    return secrets.compare_digest(hashlib.pbkdf2_hmac("sha256", password.encode(), raw[:16], 310000), raw[16:])

def current_user(request):
    uid = request.session.get("uid")
    if not uid: return None
    with engine.connect() as c:
        row = c.execute(text("SELECT * FROM users WHERE id=:id"), {"id":uid}).mappings().first()
    return dict(row) if row else None

def require_user(request):
    user = current_user(request)
    if not user: raise HTTPException(401, "Sign in required")
    return user

@app.get("/health")
@app.get("/api/health")
def application_health():
    """Unauthenticated, read-only readiness probe for the web process and database."""
    checked_at = now()
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1")).scalar_one()
        database = "connected"
        status = "ok"
        http_status = 200
    except Exception as exc:
        # Do not expose connection strings, SQL, or driver details to callers.
        logger.warning("Health probe database check failed: %s", type(exc).__name__)
        database = "unavailable"
        status = "degraded"
        http_status = 503
    return JSONResponse(
        status_code=http_status,
        content={
            "status": status,
            "service": "777 GODMODE AI",
            "version": app.version,
            "database": database,
            "checked_at": checked_at,
            "mode": "research",
            "live_trading_enabled": False,
            "execution_enabled": False,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/")
def home(request: Request):
    return RedirectResponse("/dashboard" if current_user(request) else "/login", status_code=303)

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if current_user(request):
        return RedirectResponse("/dashboard", status_code=303)
    return open(os.path.join(BASE_DIR, "static", "login.html"), encoding="utf-8").read()

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    """Compatibility route: the unified Studio is now the only trading workspace."""
    require_user(request)
    return open(os.path.join(BASE_DIR, "static", "bot-studio.html"), encoding="utf-8").read()

@app.get("/bot-studio", response_class=HTMLResponse)
def bot_studio(request: Request):
    require_user(request)
    return open(os.path.join(BASE_DIR, "static", "bot-studio.html"), encoding="utf-8").read()

@app.get("/community-bot", response_class=HTMLResponse)
def community_bot(request: Request):
    require_user(request)
    return open(os.path.join(BASE_DIR, "static", "community-bot.html"), encoding="utf-8").read()

@app.get("/api/bots")
def list_bots(request: Request):
    user = require_user(request)
    with engine.connect() as c:
        rows = c.execute(text("""SELECT id,name,market,contract,expiry_ticks,expiry_unit,barrier_offset,stake,
          max_session_loss_stakes,max_consecutive_rounds,take_profit_stakes,digit,entry_rule,mode,created_at
          FROM strategy_bots WHERE user_id=:u ORDER BY id DESC LIMIT 100"""),
          {"u": user["id"]}).mappings().all()
    return {"bots": [dict(row) for row in rows], "execution_enabled": False}

@app.get("/api/bots/recovery-status")
def bot_recovery_status(request: Request):
    user = require_user(request)
    # Recovery is deliberately limited to the previously verified orphan group:
    # strategy id 1, market 1HZ100V, DIGITUNDER, 2 ticks, 1 USD stake.
    with engine.connect() as c:
        existing = c.execute(text("SELECT id FROM strategy_bots WHERE id=1")).first()
        own_rounds = c.execute(text(
            "SELECT COUNT(*) FROM bot_paper_rounds WHERE user_id=:u AND bot_id=1"
        ), {"u": user["id"]}).scalar_one()
        foreign_rounds = c.execute(text(
            "SELECT COUNT(*) FROM bot_paper_rounds WHERE bot_id=1 AND user_id<>:u"
        ), {"u": user["id"]}).scalar_one()
    recoverable = existing is None and own_rounds > 0 and foreign_rounds == 0
    return {
        "recoverable": bool(recoverable),
        "strategy_id": 1 if recoverable else None,
        "orphaned_rounds": int(own_rounds),
        "strategy": {
            "name": "My research strategy", "market": "1HZ100V",
            "contract": "DIGITUNDER", "expiry_ticks": 2, "stake": 1,
            "currency": "USD", "max_session_loss_stakes": 2,
            "take_profit_stakes": 3, "max_consecutive_rounds": 20,
            "digit": 5
        } if recoverable else None,
        "message": ("A previous strategy record is missing, but its paper history remains."
                    if recoverable else "No safe strategy recovery is currently available."),
        "execution_enabled": False,
        "live_trading_enabled": False
    }


@app.post("/api/bots/recover-previous")
def recover_previous_bot(request: Request):
    user = require_user(request)
    uid = user["id"]
    with engine.begin() as c:
        # Recheck every condition inside the write transaction. Never overwrite a row.
        existing = c.execute(text("SELECT id,user_id FROM strategy_bots WHERE id=1")).mappings().first()
        if existing:
            raise HTTPException(409, "Strategy ID 1 is already occupied. Nothing was changed.")
        own_rounds = c.execute(text(
            "SELECT COUNT(*) FROM bot_paper_rounds WHERE user_id=:u AND bot_id=1"
        ), {"u": uid}).scalar_one()
        foreign_rounds = c.execute(text(
            "SELECT COUNT(*) FROM bot_paper_rounds WHERE bot_id=1 AND user_id<>:u"
        ), {"u": uid}).scalar_one()
        if int(own_rounds or 0) < 1 or int(foreign_rounds or 0) != 0:
            raise HTTPException(409, "Orphaned history could not be safely verified. No data was changed.")
        params = {
            "id": 1, "u": uid, "name": "My research strategy",
            "market": "1HZ100V", "contract": "DIGITUNDER",
            "expiry": 2, "stake": 1.0, "loss": 2, "rounds": 20,
            "take_profit": 3.0, "digit": 5, "currency": "USD",
            "rule": ("Recovered configuration. Original entry-rule text was not present in the "
                     "orphaned round records; historical rounds were unfiltered replay, not a validated signal."),
            "created": now()
        }
        c.execute(text("""INSERT INTO strategy_bots
            (id,user_id,name,market,contract,expiry_ticks,stake,
             max_session_loss_stakes,max_consecutive_rounds,take_profit_stakes,
             digit,currency,entry_rule,mode,created_at)
            VALUES (:id,:u,:name,:market,:contract,:expiry,:stake,
                    :loss,:rounds,:take_profit,:digit,:currency,:rule,
                    'paper_research',:created)"""), params)
        if engine.dialect.name == "postgresql":
            c.execute(text("""SELECT setval(
                pg_get_serial_sequence('strategy_bots','id'),
                GREATEST((SELECT COALESCE(MAX(id),1) FROM strategy_bots),1), true
            )"""))
    return {
        "recovered": True, "bot_id": 1, "reconnected_paper_rounds": int(own_rounds),
        "archives_modified": False, "paper_session_started": False,
        "execution_enabled": False, "live_trading_enabled": False,
        "message": "Strategy configuration restored and its existing paper history reconnected. "
                   "No rounds or archives were edited; no session or order was started.",
        "warning": "The 39 historical rounds (or current verified count) were unfiltered replay, "
                   "not evidence of a validated strategy edge. The original entry-rule text was unavailable."
    }


@app.post("/api/bots")
async def save_bot(request: Request, payload: dict):
    user = require_user(request)
    name = payload.get("name")
    market = payload.get("market")
    contract = payload.get("contract")
    rule = payload.get("entry_rule", "")
    currency = str(payload.get("currency", "USD")).upper()
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
        raise HTTPException(400, "Strategy name must be 1–60 characters.")
    if not isinstance(market, str) or not re.fullmatch(r"[A-Z0-9_]{2,24}", market.strip().upper()):
        raise HTTPException(400, "Enter a valid Deriv market symbol.")
    allowed = {"UPORDOWN", "DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF", "CALL", "PUT", "HIGHER", "LOWER"}
    if contract not in allowed:
        raise HTTPException(400, "Unsupported contract type for this builder release.")
    await require_market_contract(market, contract)
    if currency not in {"USD","EUR","GBP","AUD"}:
        raise HTTPException(400, "Choose USD, EUR, GBP or AUD account currency.")
    if not isinstance(rule, str) or len(rule) > 500:
        raise HTTPException(400, "Entry rule must be 500 characters or fewer.")
    try:
        expiry = int(payload.get("expiry_ticks"))
        expiry_unit = str(payload.get("expiry_unit", "t")).lower()
        barrier_offset = float(payload.get("barrier_offset", 0) or 0)
        stake = float(payload.get("stake"))
        loss_limit = int(payload.get("max_session_loss_stakes"))
        rounds = int(payload.get("max_consecutive_rounds"))
        digit = int(payload.get("digit"))
        take_profit = float(payload.get("take_profit_stakes", 3))
    except (TypeError, ValueError):
        raise HTTPException(400, "Expiry, stake, risk limits, take-profit and digit must be valid numbers.")
    expiry_limits = {"t":1000,"s":86400,"m":1440,"h":24,"d":7}
    if expiry_unit not in expiry_limits or expiry < 1 or expiry > expiry_limits[expiry_unit]:
        raise HTTPException(400, "Expiry must be a positive supported tick/second/minute/hour/day value.")
    if not __import__("math").isfinite(barrier_offset) or abs(barrier_offset)>1e9:
        raise HTTPException(400, "Barrier offset must be a finite number within supported bounds.")
    if expiry_unit != "t" and contract in {"DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
        raise HTTPException(400, "Digit contracts currently require tick-based expiry.")
    if barrier_offset and contract not in {"CALL","PUT","HIGHER","LOWER"}:
        raise HTTPException(400, "Barrier offsets are supported only for CALL/PUT/HIGHER/LOWER contracts.")
    if contract in {"HIGHER","LOWER"} and barrier_offset == 0:
        raise HTTPException(400, "HIGHER/LOWER contracts require a non-zero barrier offset.")
    if not (0.35 <= stake <= float(os.getenv("MAX_PAPER_STAKE", "100"))):
        raise HTTPException(400, "Paper stake is outside the configured limit.")
    if not (1 <= loss_limit <= 20 and 1 <= rounds <= 100 and 0 <= digit <= 9
            and 0.5 <= take_profit <= 100):
        raise HTTPException(400, "Risk limits, take-profit or digit are outside allowed ranges.")
    if contract not in {"DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF"} and digit != 5:
        # Digit field is stored for a consistent schema; it has no meaning for non-digit contracts.
        digit = 5
    await validate_paper_configuration(market.strip().upper(),contract,expiry,stake,currency,digit,expiry_unit,barrier_offset)
    params = {"u":user["id"],"n":name.strip(),"m":market.strip().upper(),"ct":contract,
              "e":expiry,"unit":expiry_unit,"offset":barrier_offset,"s":stake,"l":loss_limit,"r":rounds,"tp":take_profit,"d":digit,
              "rule":rule.strip(),"currency":currency,"t":now()}
    insert_sql = """INSERT INTO strategy_bots
      (user_id,name,market,contract,expiry_ticks,expiry_unit,barrier_offset,stake,max_session_loss_stakes,
       max_consecutive_rounds,take_profit_stakes,digit,currency,entry_rule,mode,created_at)
      VALUES(:u,:n,:m,:ct,:e,:unit,:offset,:s,:l,:r,:tp,:d,:currency,:rule,'paper_research',:t)"""
    if engine.dialect.name == "postgresql":
        insert_sql += " RETURNING id"
    with engine.begin() as c:
        result = c.execute(text(insert_sql), params)
        bot_id = result.scalar_one() if engine.dialect.name == "postgresql" else result.lastrowid
    return {"saved": True, "bot_id": bot_id, "mode": "paper_research",
            "execution_enabled": False, "message": "Strategy saved. No bot is running and no order was placed."}

@app.put("/api/bots/{bot_id}")
async def update_bot(request: Request, bot_id: int, payload: dict):
    user = require_user(request)
    name = payload.get("name")
    market = payload.get("market")
    contract = payload.get("contract")
    rule = payload.get("entry_rule", "")
    currency = str(payload.get("currency", "USD")).upper()
    allowed = {"UPORDOWN", "DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF", "CALL", "PUT", "HIGHER", "LOWER"}
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
        raise HTTPException(400, "Strategy name must be 1–60 characters.")
    if not isinstance(market, str) or not re.fullmatch(r"[A-Z0-9_]{2,24}", market.strip().upper()):
        raise HTTPException(400, "Enter a valid Deriv market symbol.")
    if contract not in allowed:
        raise HTTPException(400, "Unsupported contract type for this builder release.")
    await require_market_contract(market, contract)
    if currency not in {"USD","EUR","GBP","AUD"}:
        raise HTTPException(400, "Choose USD, EUR, GBP or AUD account currency.")
    if not isinstance(rule, str) or len(rule) > 500:
        raise HTTPException(400, "Entry rule must be 500 characters or fewer.")
    try:
        expiry = int(payload.get("expiry_ticks"))
        expiry_unit = str(payload.get("expiry_unit", "t")).lower()
        barrier_offset = float(payload.get("barrier_offset", 0) or 0)
        stake = float(payload.get("stake"))
        loss_limit = int(payload.get("max_session_loss_stakes"))
        rounds = int(payload.get("max_consecutive_rounds"))
        digit = int(payload.get("digit"))
        take_profit = float(payload.get("take_profit_stakes", 3))
    except (TypeError, ValueError):
        raise HTTPException(400, "Expiry, stake, risk limits, take-profit and digit must be valid numbers.")
    expiry_limits = {"t":1000,"s":86400,"m":1440,"h":24,"d":7}
    if expiry_unit not in expiry_limits or expiry < 1 or expiry > expiry_limits[expiry_unit]:
        raise HTTPException(400, "Expiry must be a positive supported tick/second/minute/hour/day value.")
    if not __import__("math").isfinite(barrier_offset) or abs(barrier_offset)>1e9:
        raise HTTPException(400, "Barrier offset must be a finite number within supported bounds.")
    if expiry_unit != "t" and contract in {"DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
        raise HTTPException(400, "Digit contracts currently require tick-based expiry.")
    if barrier_offset and contract not in {"CALL","PUT","HIGHER","LOWER"}:
        raise HTTPException(400, "Barrier offsets are supported only for CALL/PUT/HIGHER/LOWER contracts.")
    if contract in {"HIGHER","LOWER"} and barrier_offset == 0:
        raise HTTPException(400, "HIGHER/LOWER contracts require a non-zero barrier offset.")
    if not (0.35 <= stake <= float(os.getenv("MAX_PAPER_STAKE", "100"))):
        raise HTTPException(400, "Paper stake is outside the configured limit.")
    if not (1 <= loss_limit <= 20 and 1 <= rounds <= 100 and 0 <= digit <= 9
            and 0.5 <= take_profit <= 100):
        raise HTTPException(400, "Risk limits, take-profit or digit are outside allowed ranges.")
    if contract not in {"DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF"}:
        digit = 5
    await validate_paper_configuration(market.strip().upper(),contract,expiry,stake,currency,digit,expiry_unit,barrier_offset)
    with engine.begin() as c:
        active = c.execute(text("""SELECT id FROM bot_sessions
          WHERE bot_id=:b AND user_id=:u AND status IN ('RUNNING_FEED','ARMED_WAITING_FOR_FEED')"""),
          {"b":bot_id,"u":user["id"]}).first()
        if active:
            raise HTTPException(409, "Pause or stop this paper session before editing its strategy.")
        result = c.execute(text("""UPDATE strategy_bots SET name=:n,market=:m,contract=:ct,
          expiry_ticks=:e,expiry_unit=:unit,barrier_offset=:offset,stake=:s,max_session_loss_stakes=:l,max_consecutive_rounds=:r,
          take_profit_stakes=:tp,digit=:d,currency=:currency,entry_rule=:rule
          WHERE id=:b AND user_id=:u"""),
          {"n":name.strip(),"m":market.strip().upper(),"ct":contract,"e":expiry,"unit":expiry_unit,"offset":barrier_offset,"s":stake,
           "l":loss_limit,"r":rounds,"tp":take_profit,"d":digit,"currency":currency,
           "rule":rule.strip(),"b":bot_id,"u":user["id"]})
        if result.rowcount == 0:
            raise HTTPException(404, "Strategy not found.")
    return {"updated":True,"bot_id":bot_id,"execution_enabled":False,
            "message":"Strategy updated. No bot is running and no order was placed."}

async def fetch_paper_proposal(market, contract, expiry_ticks, stake, currency, digit=None,
                              expiry_unit="t", barrier_offset=0.0):
    """Fetch a current read-only Deriv proposal; never buys a contract."""
    req_id = int(time.time() * 1000) % 2147483000
    unit = str(expiry_unit or "t").lower()
    if unit not in {"t","s","m","h","d"}:
        raise ValueError("Unsupported expiry unit.")
    request = {"proposal":1,"amount":float(stake),"basis":"stake",
      "contract_type":contract,"currency":currency,"duration":int(expiry_ticks),
      "duration_unit":unit,"underlying_symbol":market,"req_id":req_id}
    if contract in {"DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
        if unit != "t":
            raise ValueError("Digit contracts require tick-based expiry in this builder.")
        if digit is None or int(digit) < 0 or int(digit) > 9:
            raise ValueError("Choose a last-digit prediction from 0 to 9 for digit contracts.")
        request["barrier"] = str(int(digit))
    elif contract in {"CALL","PUT","HIGHER","LOWER"} and (float(barrier_offset or 0) != 0 or contract in {"HIGHER","LOWER"}):
        offset=float(barrier_offset)
        if contract in {"HIGHER","LOWER"} and offset == 0:
            raise ValueError("HIGHER/LOWER contracts require a non-zero barrier offset.")
        if not __import__("math").isfinite(offset):
            raise ValueError("Barrier offset must be finite.")
        request["barrier"] = format(offset, "+.10g")
    uri = "wss://api.derivws.com/trading/v1/options/ws/public"
    async with websockets.connect(uri,open_timeout=12,close_timeout=3,
                                  ping_interval=20,max_size=2**20) as ws:
        await ws.send(json.dumps(request))
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            raw = await asyncio.wait_for(ws.recv(),timeout=max(0.1,deadline-time.monotonic()))
            message=json.loads(raw)
            if message.get("req_id") not in (None,req_id):
                continue
            if message.get("error"):
                raise RuntimeError(str(message["error"].get("message","Proposal unavailable"))[:180])
            proposal=message.get("proposal")
            if isinstance(proposal,dict):
                return {"ask_price":float(proposal["ask_price"]),
                        "payout":float(proposal["payout"]),"currency":currency,
                        "duration_value":int(expiry_ticks),"duration_unit":unit,
                        "duration_ticks":int(expiry_ticks) if unit=="t" else None,
                        "spot":proposal.get("spot"),"spot_time":proposal.get("spot_time"),
                        "date_start":proposal.get("date_start"),"date_expiry":proposal.get("date_expiry"),
                        "barrier":request.get("barrier")}
    raise RuntimeError("Deriv did not return a price proposal before timeout.")


async def validate_paper_configuration(market, contract, expiry_ticks, stake, currency, digit,
                                       expiry_unit="t", barrier_offset=0.0):
    """A fresh proposal is the final read-only check for expiry and barrier validity."""
    try:
        quote = await fetch_paper_proposal(market, contract, expiry_ticks, stake, currency,
                                           digit, expiry_unit, barrier_offset)
        return {"valid":True,"duration_value":int(expiry_ticks),"duration_unit":expiry_unit,
                "barrier":quote.get("barrier"),"ask_price":quote["ask_price"],
                "payout":quote["payout"],"currency":currency}
    except (RuntimeError,ValueError,TypeError,KeyError,asyncio.TimeoutError) as exc:
        raise HTTPException(400,"Deriv did not validate this contract configuration: "+str(exc)[:160])


@app.get("/api/bots/{bot_id}/configuration-check")
async def bot_configuration_check(bot_id: int, request: Request):
    """Re-check a saved strategy against Deriv contract availability and a fresh proposal."""
    user = require_user(request)
    with engine.connect() as connection:
        bot = connection.execute(text("""SELECT id,name,market,contract,expiry_ticks,expiry_unit,
          barrier_offset,stake,currency,digit FROM strategy_bots
          WHERE id=:b AND user_id=:u"""), {"b":bot_id,"u":user["id"]}).mappings().first()
    if not bot:
        raise HTTPException(404, "Saved strategy not found.")
    config = {
        "strategy_id": int(bot["id"]), "name": bot["name"], "market": bot["market"],
        "contract": bot["contract"], "expiry_value": int(bot["expiry_ticks"]),
        "expiry_unit": bot.get("expiry_unit") or "t",
        "barrier_offset": float(bot.get("barrier_offset") or 0),
        "stake": float(bot["stake"]), "currency": bot["currency"],
        "digit": int(bot["digit"])
    }
    try:
        await require_market_contract(config["market"], config["contract"])
        proposal = await validate_paper_configuration(
            config["market"], config["contract"], config["expiry_value"],
            config["stake"], config["currency"], config["digit"],
            config["expiry_unit"], config["barrier_offset"])
        return {
            "valid": True, "status": "CONFIGURATION VALIDATED",
            "checked_at": now(), "configuration": config,
            "proposal_check": proposal, "execution_enabled": False,
            "live_trading_enabled": False,
            "message": "Deriv currently lists this contract and accepted a fresh proposal for the saved expiry and barrier. This is configuration validation, not a signal or trade."
        }
    except HTTPException as exc:
        return {
            "valid": False, "status": "CONFIGURATION MISMATCH",
            "checked_at": now(), "configuration": config,
            "reason": str(exc.detail), "execution_enabled": False,
            "live_trading_enabled": False
        }
    except Exception as exc:
        logger.info("Saved strategy %s configuration check failed: %s", bot_id, type(exc).__name__)
        return {
            "valid": False, "status": "CONFIGURATION NOT VERIFIED",
            "checked_at": now(), "configuration": config,
            "reason": "Deriv contract or proposal validation is temporarily unavailable.",
            "execution_enabled": False, "live_trading_enabled": False
        }


@app.get("/api/bots/{bot_id}/deriv-bot-decision")
def deriv_bot_export_decision(bot_id: int, request: Request):
    """Return the server-side fail-closed research decision for Deriv Bot XML export."""
    user = require_user(request)
    with engine.connect() as connection:
        bot = connection.execute(text("""SELECT id,name,market,contract,expiry_ticks,expiry_unit,
          barrier_offset,stake,currency,digit FROM strategy_bots
          WHERE id=:b AND user_id=:u"""), {"b":bot_id,"u":user["id"]}).mappings().first()
    if not bot:
        raise HTTPException(404, "Saved strategy not found.")
    gate = paper_entry_gate()
    config = {
        "strategy_id": int(bot["id"]), "name": bot["name"], "market": bot["market"],
        "contract": bot["contract"], "expiry_value": int(bot["expiry_ticks"]),
        "expiry_unit": bot.get("expiry_unit") or "t",
        "barrier_offset": float(bot.get("barrier_offset") or 0),
        "stake": float(bot["stake"]), "currency": bot["currency"], "digit": int(bot["digit"])
    }
    # This engine has no validated executable entry-rule evaluator. Do not let
    # a historical research candidate, proposal quote, or XML export bypass it.
    return {
        "strategy_id": bot_id, "configuration": config,
        "signal": "NO TRADE", "validated": False,
        "configuration_match": False, "execution_permission": False,
        "status": gate["status"], "reason": gate["reason"],
        "purchase_authorized": False, "execution_enabled": False,
        "live_trading_enabled": False
    }


@app.post("/api/bots/{bot_id}/payout-economics")
async def bot_payout_economics(bot_id: int, request: Request):
    """Fetch a fresh read-only proposal and show its break-even hurdle."""
    user = require_user(request)
    with engine.connect() as connection:
        bot = connection.execute(text("""SELECT market,contract,expiry_ticks,expiry_unit,barrier_offset,stake,currency,digit
          FROM strategy_bots WHERE id=:b AND user_id=:u"""),
          {"b":bot_id,"u":user["id"]}).mappings().first()
    if not bot:
        raise HTTPException(404, "Saved strategy not found.")
    if bot["contract"] not in {"CALL","PUT","HIGHER","LOWER","DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
        raise HTTPException(422, "Payout economics is not available for this contract in this release.")
    try:
        proposal = await fetch_paper_proposal(bot["market"],bot["contract"],
            int(bot["expiry_ticks"]),bot["stake"],bot["currency"],bot.get("digit"),
            bot.get("expiry_unit","t"),bot.get("barrier_offset",0))
        result = payout_economics(proposal["ask_price"],proposal["payout"],bot["stake"])
    except (RuntimeError,ValueError,TypeError,KeyError) as exc:
        raise HTTPException(502, "A valid Deriv proposal was not available: "+str(exc)[:160])
    result.update({"market":bot["market"],"contract":bot["contract"],
        "expiry_ticks":int(bot["expiry_ticks"]) if bot.get("expiry_unit","t")=="t" else None,
        "expiry_value":int(bot["expiry_ticks"]),"expiry_unit":bot.get("expiry_unit","t"),
        "barrier_offset":float(bot.get("barrier_offset",0) or 0),"currency":bot["currency"],
        "source":"fresh Deriv proposal snapshot","execution_enabled":False,
        "live_trading_enabled":False,"mode":"read_only_research"})
    return result


@app.get("/api/research/strategy-comparison")
def strategy_comparison(request: Request):
    """Compare the user's strategies within matching market/expiry/currency cohorts."""
    user=require_user(request)
    with engine.connect() as connection:
        rows=connection.execute(text("""SELECT b.id AS bot_id,b.name,b.market,b.contract,
            b.expiry_ticks,b.expiry_unit,b.barrier_offset,b.currency,b.stake,r.ask_price,r.payout,r.net_profit,r.outcome
            FROM strategy_bots b JOIN bot_paper_rounds r
              ON r.bot_id=b.id AND r.user_id=b.user_id
            WHERE b.user_id=:u AND r.user_id=:u
              AND r.ask_price IS NOT NULL AND r.payout IS NOT NULL AND r.net_profit IS NOT NULL
            ORDER BY r.created_at DESC,r.id DESC LIMIT 20000"""),
            {"u":user["id"]}).mappings().all()
    result=compare_strategy_histories([dict(row) for row in rows],minimum_sample=100)
    result.update({"source":"stored proposal snapshots paired with completed paper outcomes",
        "strategies_with_history":len({row["bot_id"] for row in rows})})
    return result


@app.get("/api/bots/{bot_id}/payout-history")
async def bot_payout_history(bot_id: int, request: Request):
    """Report stored proposal snapshots paired with completed paper outcomes."""
    user=require_user(request)
    with engine.connect() as connection:
        bot=connection.execute(text("SELECT id,market,contract,expiry_ticks,expiry_unit,barrier_offset,currency,stake FROM strategy_bots WHERE id=:b AND user_id=:u"),
            {"b":bot_id,"u":user["id"]}).mappings().first()
        if not bot:
            raise HTTPException(404,"Saved strategy not found.")
        rows=connection.execute(text("""SELECT ask_price,payout,net_profit,outcome
            FROM bot_paper_rounds WHERE bot_id=:b AND user_id=:u
            AND ask_price IS NOT NULL AND payout IS NOT NULL AND net_profit IS NOT NULL
            ORDER BY created_at DESC,id DESC LIMIT 5000"""),
            {"b":bot_id,"u":user["id"]}).mappings().all()
    history=[dict(row,stake=bot["stake"]) for row in rows]
    result=summarize_payout_history(history,minimum_sample=100)
    result.update({"bot_id":bot_id,"market":bot["market"],"contract":bot["contract"],
        "expiry_ticks":int(bot["expiry_ticks"]) if bot.get("expiry_unit","t")=="t" else None,
        "expiry_value":int(bot["expiry_ticks"]),"expiry_unit":bot.get("expiry_unit","t"),
        "barrier_offset":float(bot.get("barrier_offset",0) or 0),"currency":bot["currency"],
        "source":"stored proposal snapshots paired with completed paper replay outcomes",
        "mode":"historical_paper_research","execution_enabled":False,"live_trading_enabled":False})
    return result


async def run_paper_bot(user_id: int, bot_id: int, session_id: int):
    """Replay public ticks against proposal snapshots. No buy/order call is made."""
    key=(user_id,bot_id)
    try:
        with engine.connect() as c:
            bot=c.execute(text("""SELECT market,contract,expiry_ticks,expiry_unit,barrier_offset,stake,
              max_session_loss_stakes,max_consecutive_rounds,take_profit_stakes,digit,currency
              FROM strategy_bots WHERE id=:b AND user_id=:u"""),
              {"b":bot_id,"u":user_id}).mappings().first()
        if not bot:return
        with engine.connect() as c:
            linked=c.execute(text("SELECT deriv_loginid,deriv_token_enc FROM users WHERE id=:u"),
                             {"u":user_id}).first()
        if not linked or not linked[0] or not linked[1]:
            raise RuntimeError("Connect your Deriv account before starting payout-aware paper sessions")
        token=fernet().decrypt(linked[1].encode()).decode()
        async with httpx.AsyncClient(timeout=15) as client:
            account_response=await client.get(
                "https://api.derivws.com/trading/v1/options/accounts",
                headers={"Authorization":"Bearer "+token})
        if account_response.status_code!=200:
            raise RuntimeError("Could not verify the linked Deriv account currency")
        account_data=account_response.json()
        accounts=account_data.get("data",account_data.get("accounts",[]))
        if isinstance(accounts,dict):accounts=[accounts]
        account=next((x for x in accounts if
                     (x.get("loginid") or x.get("account_id"))==linked[0]),None)
        if not account or account.get("currency")!=bot["currency"]:
            raise RuntimeError("Selected currency does not match your linked Deriv account currency")
        contract=bot["contract"]
        if contract not in {"CALL","PUT","HIGHER","LOWER","DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
            with engine.begin() as c:
                c.execute(text("""UPDATE bot_sessions SET status='STOPPED',
                  stop_reason='This contract needs a direction or contract-specific runner',
                  updated_at=:t WHERE id=:id AND user_id=:u"""),
                  {"t":now(),"id":session_id,"u":user_id})
            return
        with engine.begin() as c:
            c.execute(text("""UPDATE bot_sessions SET status='RUNNING_FEED',stop_reason=NULL,updated_at=:t
              WHERE id=:id AND user_id=:u AND status IN ('ARMED_WAITING_FOR_FEED','PAUSED')"""),
              {"t":now(),"id":session_id,"u":user_id})
        uri="wss://api.derivws.com/trading/v1/options/ws/public"
        async with websockets.connect(uri,open_timeout=12,close_timeout=3,
                                      ping_interval=20,max_size=2**20) as ws:
            await ws.send(json.dumps({"ticks":bot["market"],"subscribe":1}))
            position=None
            async for raw in ws:
                message=json.loads(raw)
                if message.get("error"):
                    raise RuntimeError(str(message["error"].get("message","Feed error"))[:180])
                tick=message.get("tick")
                if not isinstance(tick,dict):continue
                if tick.get("symbol") and tick["symbol"]!=bot["market"]:continue
                quote,epoch,pip_size=tick.get("quote"),tick.get("epoch"),tick.get("pip_size")
                if quote is None or epoch is None or pip_size is None:continue
                try:
                    epoch,pip_size,quote_text=int(epoch),int(pip_size),str(quote)
                    from app.paper_engine import last_digit
                    last_digit(quote_text,pip_size)
                except (TypeError,ValueError):continue
                with engine.connect() as c:
                    state=c.execute(text("SELECT status FROM bot_sessions WHERE id=:id AND user_id=:u"),
                                    {"id":session_id,"u":user_id}).first()
                if not state or state[0]!="RUNNING_FEED":break
                if position is None:
                    proposal=await fetch_paper_proposal(bot["market"],contract,bot["expiry_ticks"],
                        bot["stake"],bot["currency"],bot.get("digit"),
                        bot.get("expiry_unit","t"),bot.get("barrier_offset",0))
                    unit=bot.get("expiry_unit","t")
                    time_based=unit!="t"
                    use_proposal_spot=contract in {"CALL","PUT","HIGHER","LOWER"} and proposal.get("spot") is not None
                    entry_quote=str(proposal.get("spot") if use_proposal_spot else quote_text)
                    entry_epoch=int(proposal.get("spot_time") or epoch) if time_based else epoch
                    fallback_expiry=entry_epoch+int(bot["expiry_ticks"])*{"s":1,"m":60,"h":3600,"d":86400}.get(unit,0)
                    target_epoch=int(proposal.get("date_expiry") or fallback_expiry) if time_based else None
                    position={"quote":entry_quote,"epoch":entry_epoch,"remaining":int(bot["expiry_ticks"]),
                              "target_epoch":target_epoch,"expiry_unit":unit,
                              "pip_size":pip_size,"proposal":proposal}
                    continue
                if position["expiry_unit"]=="t":
                    position["remaining"]-=1
                    if position["remaining"]>0:continue
                elif epoch < position["target_epoch"]:
                    continue
                result=evaluate_contract(contract,position["quote"],quote_text,
                                         target_digit=bot["digit"],pip_size=pip_size,
                                         barrier_offset=bot.get("barrier_offset",0))
                pricing=position["proposal"]
                payout_result=payout_aware_result(result["outcome"],pricing["ask_price"],
                                                  pricing["payout"],bot["stake"])
                net=payout_result["net_profit"]
                result_r=payout_result["result_r"]
                stamp=now()
                with engine.begin() as c:
                    current=c.execute(text("""SELECT status,rounds_completed,realized_pnl
                      FROM bot_sessions WHERE id=:id AND user_id=:u"""),
                      {"id":session_id,"u":user_id}).first()
                    if not current or current[0]!="RUNNING_FEED":break
                    rounds=int(current[1] or 0)+1
                    total_r=(float(current[2] or 0)+net)/float(bot["stake"])
                    reason=session_stop_reason(total_r,rounds,bot["max_session_loss_stakes"],
                                                bot["take_profit_stakes"],bot["max_consecutive_rounds"])
                    status="STOPPED" if reason else "RUNNING_FEED"
                    c.execute(text("""INSERT INTO bot_paper_rounds
                      (user_id,bot_id,session_id,round_number,entry_quote,exit_quote,entry_epoch,exit_epoch,
                       outcome,result_r,ask_price,payout,currency,net_profit,created_at)
                      VALUES(:u,:b,:s,:n,:eq,:xq,:ee,:xe,:o,:r,:ask,:pay,:cur,:net,:t)"""),
                      {"u":user_id,"b":bot_id,"s":session_id,"n":rounds,"eq":position["quote"],
                       "xq":quote_text,"ee":position["epoch"],"xe":epoch,"o":result["outcome"],
                       "r":result_r,"ask":pricing["ask_price"],"pay":pricing["payout"],
                       "cur":pricing["currency"],"net":net,"t":stamp})
                    c.execute(text("""UPDATE bot_sessions SET status=:st,rounds_completed=:n,
                      realized_pnl=:p,stop_reason=:why,updated_at=:t WHERE id=:id AND user_id=:u"""),
                      {"st":status,"n":rounds,"p":float(current[2] or 0)+net,"why":reason,
                       "t":stamp,"id":session_id,"u":user_id})
                if reason:break
                position=None
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.info("Payout-aware paper bot %s paused: %s",bot_id,type(exc).__name__)
        with engine.begin() as c:
            c.execute(text("""UPDATE bot_sessions SET status='PAUSED',
              stop_reason=:r,updated_at=:t WHERE id=:id AND user_id=:u AND status='RUNNING_FEED'"""),
              {"r":"Market feed or proposal unavailable; reconnect and restart the paper session",
               "t":now(),"id":session_id,"u":user_id})
    finally:
        task=PAPER_TASKS.get(key)
        if task is asyncio.current_task():PAPER_TASKS.pop(key,None)


@app.get("/api/bots/{bot_id}/paper-session")
def get_bot_paper_session(request: Request, bot_id: int):
    user = require_user(request)
    with engine.connect() as c:
        owned = c.execute(text("SELECT id FROM strategy_bots WHERE id=:b AND user_id=:u"),
                          {"b":bot_id,"u":user["id"]}).first()
        if not owned:
            raise HTTPException(404,"Strategy not found.")
        row = c.execute(text("""SELECT id,status,rounds_completed,realized_pnl,stop_reason,
          started_at,updated_at FROM bot_sessions WHERE bot_id=:b AND user_id=:u
          ORDER BY id DESC LIMIT 1"""),{"b":bot_id,"u":user["id"]}).mappings().first()
        rounds = []
        if row:
            rounds = [dict(x) for x in c.execute(text("""SELECT round_number,entry_quote,
              exit_quote,entry_epoch,exit_epoch,outcome,result_r,ask_price,payout,currency,net_profit FROM bot_paper_rounds
              WHERE session_id=:s AND user_id=:u ORDER BY round_number DESC LIMIT 20"""),
              {"s":row["id"],"u":user["id"]}).mappings().all()]
    session = dict(row) if row else None
    return {"session":session,"rounds":rounds,"execution_enabled":False,
            "mode":"paper_tick_replay","result_unit":"Net simulated account-currency result; R is net result divided by configured stake",
            "message":"Uses Deriv proposal ask_price and payout snapshots for hypothetical net results. No contract is bought; proposal prices can change before any real execution."}


@app.post("/api/bots/{bot_id}/paper-session")
async def control_bot_paper_session(request: Request, bot_id: int, payload: dict):
    user = require_user(request)
    action = payload.get("action")
    if action not in {"start","pause","stop"}:
        raise HTTPException(400,"Action must be start, pause or stop.")
    key = (user["id"],bot_id)
    stamp = now()
    with engine.begin() as c:
        bot = c.execute(text("""SELECT contract FROM strategy_bots
          WHERE id=:b AND user_id=:u"""),{"b":bot_id,"u":user["id"]}).first()
        if not bot:
            raise HTTPException(404,"Strategy not found.")
        if action == "start" and bot[0] not in {"CALL","PUT","HIGHER","LOWER","DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
            raise HTTPException(422,"This paper runner needs a configured direction; choose Higher, Lower or a digit contract.")
        if action == "start":
            gate = paper_entry_gate()
            if not gate["allowed"]:
                raise HTTPException(409, gate["reason"] + " Paper sessions are paused until the signal engine is validated.");
        row = c.execute(text("""SELECT id,status FROM bot_sessions WHERE bot_id=:b AND user_id=:u
          ORDER BY id DESC LIMIT 1"""),{"b":bot_id,"u":user["id"]}).first()
        if action == "start":
            active = PAPER_TASKS.get(key)
            if active and not active.done():
                raise HTTPException(409,"This paper session is already connected to the market feed.")
            if row and row[1] == "ARMED_WAITING_FOR_FEED":
                c.execute(text("""UPDATE bot_sessions SET status='ARMED_WAITING_FOR_FEED',
                  updated_at=:t,stop_reason=NULL WHERE id=:id AND user_id=:u"""),
                  {"t":stamp,"id":row[0],"u":user["id"]})
                session_id = row[0]
            else:
                ins = """INSERT INTO bot_sessions(user_id,bot_id,status,started_at,updated_at)
                  VALUES(:u,:b,'ARMED_WAITING_FOR_FEED',:t,:t)"""
                if engine.dialect.name == "postgresql":
                    ins += " RETURNING id"
                result = c.execute(text(ins),{"u":user["id"],"b":bot_id,"t":stamp})
                session_id = result.scalar_one() if engine.dialect.name == "postgresql" else result.lastrowid
        else:
            if not row:
                raise HTTPException(409,"Start a paper session first.")
            next_status = "PAUSED" if action == "pause" else "STOPPED"
            c.execute(text("""UPDATE bot_sessions SET status=:s,updated_at=:t,stop_reason=:r
              WHERE id=:id AND user_id=:u"""),
              {"s":next_status,"t":stamp,"r":"User stopped session" if action=="stop" else None,
               "id":row[0],"u":user["id"]})
            session_id = row[0]
    if action == "start":
        task = asyncio.create_task(run_paper_bot(user["id"],bot_id,session_id))
        PAPER_TASKS[key] = task
        return {"session_id":session_id,"status":"CONNECTING_FEED","execution_enabled":False,
                "mode":"paper_tick_replay","message":"Connecting to public Deriv ticks. No orders will be sent."}
    task = PAPER_TASKS.get(key)
    if task and not task.done():
        task.cancel()
    return {"session_id":session_id,"status":"PAUSED" if action=="pause" else "STOPPED",
            "execution_enabled":False,"mode":"paper_tick_replay",
            "message":"Paper feed control updated. No broker order was sent."}

@app.delete("/api/bots/{bot_id}")
async def delete_bot(request: Request, bot_id: int):
    user = require_user(request)
    with engine.begin() as c:
        result = c.execute(text("DELETE FROM strategy_bots WHERE id=:id AND user_id=:u"),
                           {"id":bot_id,"u":user["id"]})
        if result.rowcount == 0:
            raise HTTPException(404, "Strategy not found.")
        subscription = c.execute(text("""SELECT symbol FROM tick_collector_subscriptions
          WHERE user_id=:u AND bot_id=:b AND active=1"""),{"u":user["id"],"b":bot_id}).first()
        c.execute(text("""UPDATE tick_collector_subscriptions SET active=0,updated_at=:t
          WHERE user_id=:u AND bot_id=:b"""),{"t":now(),"u":user["id"],"b":bot_id})
    if subscription:
        symbol=subscription[0]
        with engine.connect() as c:
            remaining=c.execute(text("""SELECT COUNT(*) FROM tick_collector_subscriptions
              WHERE symbol=:s AND active=1"""),{"s":symbol}).scalar_one()
        if not remaining:
            task=TICK_COLLECTOR_TASKS.get(symbol)
            if task and not task.done():
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
    return {"deleted": True}

@app.get("/health")
def health():
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
        database = "connected"
    except SQLAlchemyError:
        logger.exception("Database health check failed")
        database = "unavailable"
    return {"status":"ok" if database == "connected" else "degraded", "database":database, "mode":"research", "live_trading_enabled":False}

@app.post("/register")
def register(email: str=Form(...), password: str=Form(...)):
    email=email.strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(400, "Enter a valid email address.")
    if len(password)<12 or len(password)>128:
        raise HTTPException(400, "Use a password between 12 and 128 characters.")
    try:
        with engine.begin() as c:
            c.execute(text("INSERT INTO users(email,password_hash,created_at) VALUES(:e,:p,:n)"),
                      {"e":email,"p":hash_password(password),"n":now()})
    except IntegrityError:
        raise HTTPException(409, "That email is already registered. Please sign in instead.")
    except SQLAlchemyError:
        logger.exception("Registration database failure")
        raise HTTPException(503, "Registration is temporarily unavailable. Please try again later.")
    except Exception:
        logger.exception("Unexpected registration failure")
        raise HTTPException(500, "We could not create your account. Please try again later.")
    return RedirectResponse("/login?registered=1", status_code=303)

@app.post("/login")
def login(request: Request, email: str=Form(...), password: str=Form(...)):
    with engine.connect() as c:
        row=c.execute(text("SELECT id,password_hash FROM users WHERE email=:e"),{"e":email.strip().lower()}).first()
    if not row or not verify_password(password,row[1]): raise HTTPException(401,"Invalid email or password")
    request.session.clear(); request.session["uid"]=row[0]
    return RedirectResponse("/dashboard",status_code=303)

@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/",status_code=303)

def pkce():
    verifier=base64.urlsafe_b64encode(secrets.token_bytes(48)).decode().rstrip("=")
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier,challenge

@app.get("/deriv/connect")
def deriv_connect(request: Request, signup: int=0):
    user=require_user(request)
    verifier,challenge=pkce()
    state=secrets.token_urlsafe(32)
    request.session["oauth_verifier"]=verifier
    request.session["oauth_state"]=state
    request.session["oauth_user_id"]=user["id"]
    redirect_uri=str(request.base_url).rstrip("/")+"/deriv/callback"
    params={"response_type":"code","client_id":APP_ID,"redirect_uri":redirect_uri,
            "scope":"trade","state":state,"code_challenge":challenge,"code_challenge_method":"S256"}
    if signup:
        params.update({"prompt":"registration","t":TRACKING_TOKEN,"utm_medium":"affiliate","utm_campaign":"777_godmode"})
        if AFFILIATE_ID: params["utm_source"]=AFFILIATE_ID
    return RedirectResponse("https://auth.deriv.com/oauth2/auth?"+urllib.parse.urlencode(params),status_code=302)

@app.get("/deriv/callback")
async def deriv_callback(request: Request, code: Optional[str]=None, state: Optional[str]=None, error: Optional[str]=None):
    if error: raise HTTPException(400,"Deriv authorisation was cancelled or rejected.")
    if not code or not state or not secrets.compare_digest(state,request.session.get("oauth_state","")):
        raise HTTPException(400,"OAuth state validation failed.")
    verifier=request.session.pop("oauth_verifier",None)
    uid=request.session.pop("oauth_user_id",None)
    request.session.pop("oauth_state",None)
    if not verifier or not uid: raise HTTPException(400,"OAuth session expired. Please reconnect.")
    redirect_uri=str(request.base_url).rstrip("/")+"/deriv/callback"
    async with httpx.AsyncClient(timeout=20) as client:
        r=await client.post("https://auth.deriv.com/oauth2/token",data={
          "grant_type":"authorization_code","client_id":APP_ID,"code":code,
          "code_verifier":verifier,"redirect_uri":redirect_uri})
    if r.status_code!=200: raise HTTPException(502,"Deriv token exchange failed. Please reconnect.")
    token_data=r.json()
    token=token_data.get("access_token")
    if not token: raise HTTPException(502,"Deriv did not return an access token.")
    # Encrypt tokens at rest. Never expose them to the browser or logs.
    try: encrypted=fernet().encrypt(token.encode()).decode()
    except Exception: raise HTTPException(500,"Server token encryption is not configured.")
    async with httpx.AsyncClient(timeout=20) as client:
        me=await client.get("https://api.derivws.com/trading/v1/options/accounts",
                            headers={"Authorization":"Bearer "+token})
    loginid=None
    if me.status_code==200:
        data=me.json()
        accounts=data.get("data",data.get("accounts",[]))
        if accounts: loginid=accounts[0].get("loginid") or accounts[0].get("account_id")
    with engine.begin() as c:
        c.execute(text("UPDATE users SET deriv_token_enc=:t,deriv_loginid=:l WHERE id=:u"),
                  {"t":encrypted,"l":loginid,"u":uid})
    return RedirectResponse("/dashboard?connected=1",status_code=303)

@app.get("/api/deriv/account")
async def deriv_account(request: Request):
    """Return linked Options account currency without exposing its OAuth token."""
    u = current_user(request)
    if not u:
        raise HTTPException(401, "Sign in required.")
    encrypted = u["deriv_token_enc"]
    loginid = u["deriv_loginid"]
    if not encrypted or not loginid:
        raise HTTPException(409, "Connect a Deriv account first.")
    try:
        token = fernet().decrypt(encrypted.encode()).decode()
    except (InvalidToken, ValueError):
        raise HTTPException(503, "Stored Deriv connection needs to be renewed.")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                "https://api.derivws.com/trading/v1/options/accounts",
                headers={"Authorization": "Bearer " + token}
            )
        if response.status_code == 401:
            raise HTTPException(401, "Deriv authorisation expired. Reconnect your account.")
        if response.status_code != 200:
            raise HTTPException(502, "Could not retrieve Deriv account details.")
        payload = response.json()
        accounts = payload.get("data", payload.get("accounts", []))
        if isinstance(accounts, dict):
            accounts = [accounts]
        account = next((a for a in accounts if
                        (a.get("loginid") or a.get("account_id")) == loginid), None)
        if not account:
            raise HTTPException(404, "Linked Deriv Options account was not found.")
        currency = account.get("currency")
        if not currency:
            raise HTTPException(502, "Deriv did not return the linked account currency.")
        return {"connected": True, "loginid": loginid, "currency": currency}
    except HTTPException:
        raise
    except httpx.HTTPError:
        raise HTTPException(502, "Deriv account lookup failed. Try again.")

@app.get("/api/me")
def me(request: Request):
    u=current_user(request)
    if not u:return {"authenticated":False}
    return {"authenticated":True,"email":u["email"],"partnership_status":u["partnership_status"],
            "deriv_connected":bool(u["deriv_token_enc"]),"deriv_loginid":u["deriv_loginid"],
            "is_admin":bool(u["is_admin"])}

_DERIV_MARKET_CACHE = {"fetched_at": 0.0, "markets": []}

@app.get("/api/markets")
async def markets(request: Request):
    """Return the current Deriv active-symbol catalogue using public data only."""
    require_user(request)
    now_ts = time.time()
    if _DERIV_MARKET_CACHE["markets"] and now_ts - _DERIV_MARKET_CACHE["fetched_at"] < 60:
        return {"provider":"Deriv","mode":"public_market_data",
                "markets":_DERIV_MARKET_CACHE["markets"],"cached":True,
                "fetched_at":_DERIV_MARKET_CACHE["fetched_at"],
                "authentication_required":False,"live_trading_enabled":False}
    uri = "wss://api.derivws.com/trading/v1/options/ws/public"
    try:
        async with websockets.connect(uri,open_timeout=12,close_timeout=3,
                                      ping_interval=20,max_size=2**20) as ws:
            await ws.send(json.dumps({"active_symbols":"brief","req_id":77701}))
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                raw = await asyncio.wait_for(ws.recv(),timeout=max(0.1,deadline-time.monotonic()))
                message = json.loads(raw)
                if message.get("error"):
                    raise RuntimeError(str(message["error"].get("message","Deriv market catalogue unavailable"))[:180])
                if message.get("msg_type") != "active_symbols":
                    continue
                rows = message.get("active_symbols") or []
                markets = []
                for row in rows:
                    symbol = row.get("underlying_symbol") or row.get("symbol")
                    if not symbol:
                        continue
                    markets.append({
                        "symbol":str(symbol),
                        "name":str(row.get("underlying_symbol_name") or row.get("display_name") or symbol),
                        "market":str(row.get("market") or ""),
                        "submarket":str(row.get("submarket") or ""),
                        "pip_size":row.get("pip_size",row.get("pip")),
                        "exchange_is_open":row.get("exchange_is_open"),
                        "is_trading_suspended":row.get("is_trading_suspended")
                    })
                markets.sort(key=lambda item:(item["market"],item["submarket"],item["name"].casefold(),item["symbol"]))
                if not markets:
                    raise RuntimeError("Deriv returned an empty active-symbol catalogue.")
                _DERIV_MARKET_CACHE.update({"fetched_at":time.time(),"markets":markets})
                return {"provider":"Deriv","mode":"public_market_data","markets":markets,
                        "cached":False,"fetched_at":_DERIV_MARKET_CACHE["fetched_at"],
                        "authentication_required":False,"live_trading_enabled":False}
        raise RuntimeError("Timed out waiting for Deriv active symbols.")
    except Exception as exc:
        if _DERIV_MARKET_CACHE["markets"]:
            return {"provider":"Deriv","mode":"public_market_data",
                    "markets":_DERIV_MARKET_CACHE["markets"],"cached":True,
                    "stale":True,"warning":"Live catalogue refresh failed; showing last successful catalogue.",
                    "authentication_required":False,"live_trading_enabled":False}
        logger.warning("Deriv active-symbol discovery failed: %s",type(exc).__name__)
        raise HTTPException(502,"Could not retrieve Deriv's live market catalogue. Please retry.")


_DERIV_CONTRACT_CACHE = {}

def _contract_label(contract_type, category=None):
    labels = {"CALL":"Rise","PUT":"Fall","UPORDOWN":"Higher/Lower","DIGITOVER":"Digit Over",
      "DIGITUNDER":"Digit Under","DIGITMATCH":"Digit Matches","DIGITDIFF":"Digit Differs",
      "DIGITODD":"Digit Odd","DIGITEVEN":"Digit Even","ONETOUCH":"Touch","NOTOUCH":"No Touch",
      "EXPIRYRANGE":"Ends Between","EXPIRYMISS":"Ends Outside","RANGE":"Stays Between"}
    label=labels.get(contract_type,contract_type.replace("_"," ").title())
    return label+(f" · {category}" if category else "")

async def fetch_deriv_contracts(symbol, allow_stale=False):
    symbol=str(symbol or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_]{2,24}",symbol):
        raise HTTPException(400,"Choose a valid Deriv market symbol.")
    now_ts=time.time()
    cached=_DERIV_CONTRACT_CACHE.get(symbol)
    if cached and now_ts-cached["fetched_at"]<60:
        return {**cached,"cached":True,"stale":False}
    req_id=int(now_ts*1000)%2147483000
    try:
        async with websockets.connect("wss://api.derivws.com/trading/v1/options/ws/public",
                open_timeout=12,close_timeout=3,ping_interval=20,max_size=2**20) as ws:
            await ws.send(json.dumps({"contracts_for":symbol,"req_id":req_id}))
            deadline=time.monotonic()+12
            while time.monotonic()<deadline:
                raw=await asyncio.wait_for(ws.recv(),timeout=max(0.1,deadline-time.monotonic()))
                message=json.loads(raw)
                if message.get("req_id") not in (None,req_id): continue
                if message.get("error"):
                    raise RuntimeError(str(message["error"].get("message","Deriv contract discovery unavailable"))[:180])
                if message.get("msg_type")!="contracts_for": continue
                body=message.get("contracts_for") or {}
                available=body.get("available")
                if not isinstance(available,list): raise RuntimeError("Invalid contracts_for response.")
                contracts=[];seen=set()
                for row in available:
                    if not isinstance(row,dict): continue
                    kind=str(row.get("contract_type") or "").upper()
                    if not re.fullmatch(r"[A-Z0-9_]{2,32}",kind) or kind in seen: continue
                    seen.add(kind);category=str(row.get("contract_category") or "")
                    contracts.append({"contract_type":kind,"label":_contract_label(kind,category),
                      "contract_category":category or None,"expiry_type":row.get("expiry_type"),
                      "min_contract_duration":row.get("min_contract_duration"),
                      "max_contract_duration":row.get("max_contract_duration"),
                      "barriers":row.get("barriers"),"sentiment":row.get("sentiment"),
                      "underlying_symbol":row.get("underlying_symbol") or symbol})
                contracts.sort(key=lambda x:(x["contract_category"] or "",x["label"],x["contract_type"]))
                result={"provider":"Deriv","symbol":symbol,"contracts":contracts,
                  "contract_types":[x["contract_type"] for x in contracts],"hit_count":body.get("hit_count",len(contracts)),
                  "fetched_at":time.time(),"cached":False,"stale":False,
                  "authentication_required":False,"live_trading_enabled":False}
                _DERIV_CONTRACT_CACHE[symbol]=result
                return result
        raise RuntimeError("Timed out waiting for Deriv contracts_for response.")
    except Exception as exc:
        if allow_stale and cached:
            return {**cached,"cached":True,"stale":True,"warning":"Live contract refresh failed; showing the last successful list."}
        logger.warning("Deriv contract discovery failed for %s: %s",symbol,type(exc).__name__)
        raise HTTPException(502,"Could not retrieve this market's live Deriv contract list. Retry before saving.")

async def require_market_contract(symbol,contract):
    result=await fetch_deriv_contracts(symbol,allow_stale=False)
    if str(contract or "").upper() not in set(result["contract_types"]):
        raise HTTPException(400,f"{contract} is not currently available for {symbol} according to Deriv contracts_for.")

@app.get("/api/markets/{symbol}/contracts")
async def market_contracts(symbol: str,request: Request):
    require_user(request)
    return await fetch_deriv_contracts(symbol,allow_stale=True)


@app.websocket("/api/deriv/public-feed")
async def deriv_public_feed(websocket: WebSocket):
    """Authenticated same-origin relay for Deriv public market data only."""
    user = current_user(websocket)
    if not user:
        await websocket.close(code=4401, reason="Sign in required")
        return
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host", "")
    if origin:
        origin_host = urllib.parse.urlsplit(origin).hostname
        request_host = urllib.parse.urlsplit("//" + host).hostname
        if not origin_host or origin_host != request_host:
            await websocket.close(code=4403, reason="Origin not allowed")
            return
    upstream = None
    try:
        upstream = await websockets.connect(
            "wss://api.derivws.com/trading/v1/options/ws/public",
            open_timeout=12, close_timeout=3, ping_interval=20, max_size=2**20
        )
        await websocket.accept()

        async def browser_to_deriv():
            while True:
                message = await websocket.receive_text()
                await upstream.send(message)

        async def deriv_to_browser():
            async for message in upstream:
                if isinstance(message, bytes):
                    await websocket.send_bytes(message)
                else:
                    await websocket.send_text(message)

        tasks = [asyncio.create_task(browser_to_deriv()),
                 asyncio.create_task(deriv_to_browser())]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            error = task.exception()
            if error and not isinstance(error, (WebSocketDisconnect, websockets.exceptions.ConnectionClosed)):
                logger.info("Deriv public relay ended: %s", type(error).__name__)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("Deriv public relay unavailable: %s", type(exc).__name__)
        try:
            if websocket.client_state.name == "CONNECTED":
                await websocket.close(code=1013, reason="Deriv public feed unavailable")
        except Exception:
            pass
    finally:
        if upstream is not None:
            try:
                await upstream.close()
            except Exception:
                pass

@app.post("/api/trades")
def record_trade(request: Request, payload: dict):
    u=require_user(request)
    if u["partnership_status"] != "verified":
        raise HTTPException(403, "Partnership eligibility must be verified by an administrator before using trading features.")
    required={"symbol","contract_type","direction","stake","duration","confidence"}
    if not required.issubset(payload): raise HTTPException(400,"Missing trade fields")
    stake=float(payload["stake"])
    if stake<=0 or stake>float(os.getenv("MAX_PAPER_STAKE","100")): raise HTTPException(400,"Stake outside paper limits")
    # This app is intentionally paper-only until independent validation and explicit live deployment configuration.
    with engine.begin() as c:
        c.execute(text("""INSERT INTO trades(user_id,symbol,contract_type,direction,stake,duration,confidence,
          martingale_level,mode,status,notes,created_at) VALUES(:u,:s,:ct,:d,:st,:du,:cf,:ml,'paper','open',:n,:t)"""),
          {"u":u["id"],"s":payload["symbol"],"ct":payload["contract_type"],"d":payload["direction"],
           "st":stake,"du":int(payload["duration"]),"cf":float(payload["confidence"]),
           "ml":int(payload.get("martingale_level",0)),"n":payload.get("notes",""),"t":now()})
    return {"saved":True,"mode":"paper","message":"Paper trade recorded. No live order was placed."}

@app.post("/api/trades/{trade_id}/close")
def close_trade(request: Request, trade_id:int, payload:dict):
    u=require_user(request)
    with engine.begin() as c:
        row=c.execute(text("SELECT * FROM trades WHERE id=:id AND user_id=:u"),{"id":trade_id,"u":u["id"]}).mappings().first()
        if not row: raise HTTPException(404,"Trade not found")
        payout=float(payload.get("payout",0))
        profit=payout-float(row["stake"])
        c.execute(text("UPDATE trades SET status='closed',sell_price=:sp,payout=:p,profit=:pr,closed_at=:t WHERE id=:id"),
                  {"sp":payload.get("sell_price"),"p":payout,"pr":profit,"t":now(),"id":trade_id})
        category="loss_review" if profit<0 else "win_review"
        review=payload.get("review") or ("Loss recorded; review prediction, entry, market regime, duration and risk. A loss alone does not prove a bad decision." if profit<0 else "Win recorded; verify process quality rather than assuming the strategy was correct.")
        c.execute(text("INSERT INTO learning_notes(trade_id,category,review,created_at) VALUES(:id,:cat,:r,:t)"),
                  {"id":trade_id,"cat":category,"r":review,"t":now()})
    return {"closed":True,"profit":profit,"review_saved":True}

@app.post("/api/research/analyze")
def research_analyze(request: Request, payload: dict):
    require_user(request)
    try:
        result = analyze_candles(payload.get("symbol", ""), payload.get("candles"), payload.get("product", "digital"))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return result


@app.post("/api/research/digital-contract")
def research_digital_contract(request: Request, payload: dict):
    require_user(request)
    try:
        result = analyze_digital_contract(
            payload.get("symbol", ""), payload.get("candles"), payload.get("ticks"),
            payload.get("contract_type", ""), payload.get("expiry_ticks", 5),
            payload.get("digit"), payload.get("barrier"), payload.get("barrier2"),
            payload.get("pip_size", 2)
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc))
    return result


@app.post("/api/research/digit-backtest")
def research_digit_backtest(request: Request, payload: dict):
    require_user(request)
    try:
        result = backtest_digit_strategy(
            payload.get("symbol", ""), payload.get("ticks"),
            payload.get("contract_type", ""), payload.get("expiry_ticks", 5),
            payload.get("digit"), payload.get("pip_size", 2)
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc))
    return result


@app.post("/api/research/digital-backtest")
def research_digital_backtest(request: Request, payload: dict):
    require_user(request)
    try:
        result = backtest_digital_contract(
            payload.get("symbol", ""), payload.get("ticks"),
            payload.get("contract_type", ""), payload.get("expiry_ticks", 5),
            payload.get("digit"), payload.get("barrier"), payload.get("barrier2"),
            payload.get("pip_size", 2)
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc))
    return result


@app.post("/api/research/backtest")
def research_backtest(request: Request, payload: dict):
    require_user(request)
    try:
        result = backtest_directional_proxy(
            payload.get("symbol", ""), payload.get("candles"),
            payload.get("product", "digital"), payload.get("horizon", 5)
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return result


@app.get("/api/stats")
def stats(request: Request):
    u=require_user(request)
    with engine.connect() as c:
        rows=c.execute(text("SELECT status,profit FROM trades WHERE user_id=:u"),{"u":u["id"]}).all()
    closed=[r for r in rows if r[0]=="closed"]
    wins=sum(1 for r in closed if (r[1] or 0)>0)
    return {"total":len(rows),"closed":len(closed),"wins":wins,"losses":len(closed)-wins,
            "win_rate":round(100*wins/len(closed),2) if closed else 0,
            "net_profit":round(sum((r[1] or 0) for r in closed),2),"mode":"paper"}

@app.get("/api/trades")
def trades(request: Request):
    u=require_user(request)
    with engine.connect() as c:
        rows=c.execute(text("SELECT id,symbol,contract_type,direction,stake,confidence,martingale_level,status,profit,created_at FROM trades WHERE user_id=:u ORDER BY id DESC LIMIT 100"),{"u":u["id"]}).mappings().all()
    return [dict(r) for r in rows]

@app.get("/admin")
def admin(request: Request):
    u=require_user(request)
    if not u["is_admin"]: raise HTTPException(403,"Administrator access required")
    with engine.connect() as c:
        rows=c.execute(text("SELECT id,email,partnership_status,deriv_loginid,created_at FROM users ORDER BY id DESC LIMIT 200")).mappings().all()
    return [dict(r) for r in rows]

# Admin bootstrap is intentionally an offline SQL/environment operation, not a public signup flag.

@app.post("/api/research/higher-lower-backtest")
def research_higher_lower_backtest(request: Request, payload: dict):
    require_user(request)
    try:
        result = backtest_higher_lower_strategy(
            payload.get("symbol", ""), payload.get("ticks"),
            payload.get("contract_type", ""), payload.get("expiry_ticks", 5),
            payload.get("barrier_offset", 0.0), payload.get("pip_size", 2)
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc))
    return result





@app.get("/api/bots/{bot_id}/collector")
def get_bot_tick_collector(request: Request, bot_id: int):
    user=require_user(request)
    with engine.connect() as connection:
        bot=connection.execute(text("SELECT market FROM strategy_bots WHERE id=:b AND user_id=:u"),
                               {"b":bot_id,"u":user["id"]}).first()
        if not bot:
            raise HTTPException(404,"Strategy not found.")
        symbol=bot[0]
        state=connection.execute(text("SELECT * FROM tick_collector_state WHERE symbol=:s"),
                                 {"s":symbol}).mappings().first()
        subscriber_count=connection.execute(text("""SELECT COUNT(*) FROM tick_collector_subscriptions
          WHERE symbol=:s AND active=1"""),{"s":symbol}).scalar_one()
        own=connection.execute(text("""SELECT active FROM tick_collector_subscriptions
          WHERE user_id=:u AND bot_id=:b"""),{"u":user["id"],"b":bot_id}).first()
    active=bool(state and state["status"] in {"CONNECTING","RUNNING","RECONNECTING","RESTART_PENDING"})
    return {"symbol":symbol,"active":active,"started_by_this_user":bool(own and own[0]),
        "subscriber_count":int(subscriber_count),"collector":dict(state) if state else None,
        "batch_size":BATCH_SIZE,"source":"Deriv public ticks","account_token_used":False,
        "live_trading_enabled":False}


@app.post("/api/bots/{bot_id}/collector")
async def control_bot_tick_collector(request: Request, bot_id: int, payload: dict):
    user=require_user(request)
    action=payload.get("action")
    if action not in {"start","stop"}:
        raise HTTPException(400,"Action must be start or stop.")
    with engine.begin() as connection:
        bot=connection.execute(text("SELECT market FROM strategy_bots WHERE id=:b AND user_id=:u"),
                               {"b":bot_id,"u":user["id"]}).first()
        if not bot:
            raise HTTPException(404,"Strategy not found.")
        symbol=bot[0]
        if not re.fullmatch(r"[A-Z0-9_]{2,40}",symbol):
            raise HTTPException(422,"Saved strategy has an invalid market symbol.")
        stamp=now()
        if action=="start":
            connection.execute(text("""INSERT INTO tick_collector_subscriptions
              (user_id,bot_id,symbol,active,started_at,updated_at)
              VALUES(:u,:b,:s,1,:t,:t)
              ON CONFLICT(user_id,bot_id) DO UPDATE SET
              symbol=excluded.symbol,active=1,started_at=excluded.started_at,updated_at=excluded.updated_at"""),
              {"u":user["id"],"b":bot_id,"s":symbol,"t":stamp})
        else:
            connection.execute(text("""UPDATE tick_collector_subscriptions SET active=0,updated_at=:t
              WHERE user_id=:u AND bot_id=:b"""),{"t":stamp,"u":user["id"],"b":bot_id})
        subscriber_count=connection.execute(text("""SELECT COUNT(*) FROM tick_collector_subscriptions
          WHERE symbol=:s AND active=1"""),{"s":symbol}).scalar_one()
    if action=="start":
        await start_collector_task(symbol)
        return {"symbol":symbol,"active":True,"action":"started",
          "batch_size":BATCH_SIZE,"source":"Deriv public ticks","account_token_used":False,
          "orders_sent":False,"persistent_subscription":True,
          "message":"Collection started and your opt-in is saved. It will resume after an application restart."}
    if not subscriber_count:
        task=TICK_COLLECTOR_TASKS.get(symbol)
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        update_collector_state(symbol,status="STOPPED")
    return {"symbol":symbol,"active":bool(subscriber_count),"action":"stopped_for_this_user",
      "subscriber_count":int(subscriber_count),"persistent_subscription":False,
      "message":"Your collection subscription is stopped. The stream remains active only while another user is subscribed.",
      "orders_sent":False}


@app.get("/api/research/readiness")
def research_readiness_dashboard(request: Request):
    """Return per-market archive coverage and quality gates for research."""
    require_user(request)
    with engine.connect() as connection:
        metadata = connection.execute(text("""SELECT id,symbol,source,captured_at,start_epoch,end_epoch,
          tick_count,duplicate_rows,pip_size,content_sha256
          FROM market_tick_collections ORDER BY symbol,start_epoch,id""")).mappings().all()
        grouped = {}
        for row in metadata:
            item = dict(row)
            grouped.setdefault(item["symbol"], []).append(item)
        markets = []
        for symbol, captures in grouped.items():
            # Bound per-request tick reads while retaining the newest chronological archive window.
            captures = captures[-100:]
            ticks_by_collection = {}
            for capture in captures:
                rows = connection.execute(text("""SELECT epoch,quote FROM market_archive_ticks
                  WHERE collection_id=:id ORDER BY tick_index"""), {"id":capture["id"]}).mappings().all()
                ticks_by_collection[int(capture["id"])] = [dict(tick) for tick in rows]
            state = connection.execute(text("SELECT * FROM tick_collector_state WHERE symbol=:s"),
                                       {"s":symbol}).mappings().first()
            markets.append(assess_market_readiness(captures,ticks_by_collection,dict(state) if state else None))
    priority = {"CHECK_DATA_QUALITY":0,"INSUFFICIENT_HISTORY":1,"READY_FOR_FURTHER_RESEARCH":2}
    markets.sort(key=lambda item:(priority.get(item["readiness"],3),item["symbol"] or ""))
    return {
        "markets":markets,
        "summary":{
            "markets_tracked":len(markets),
            "ready_for_further_research":sum(1 for item in markets if item["readiness"]=="READY_FOR_FURTHER_RESEARCH"),
            "needs_quality_review":sum(1 for item in markets if item["readiness"]=="CHECK_DATA_QUALITY"),
            "insufficient_history":sum(1 for item in markets if item["readiness"]=="INSUFFICIENT_HISTORY"),
        },
        "criteria":{"minimum_non_overlapping_captures":3,"minimum_non_overlapping_ticks":1500},
        "note":"Readiness means only that minimum archive checks passed. It does not validate an edge, forecast percentage, or independent market sessions.",
        "live_trading_enabled":False,
    }


@app.get("/api/research/archive")
def research_archive_collections(request: Request, symbol: Optional[str] = None):
    """List capture metadata; repeated/overlapping captures are not independent sessions."""
    require_user(request)
    query = """SELECT id,symbol,source,captured_at,start_epoch,end_epoch,tick_count,
               duplicate_rows,pip_size,content_sha256
               FROM market_tick_collections"""
    params = {}
    if symbol:
        if not re.fullmatch(r"[A-Z0-9_]{2,40}", symbol.upper()):
            raise HTTPException(422, "Invalid market symbol.")
        query += " WHERE symbol=:symbol"
        params["symbol"] = symbol.upper()
    query += " ORDER BY captured_at DESC,id DESC LIMIT 100"
    with engine.connect() as c:
        rows = c.execute(text(query), params).mappings().all()
    return {"collections":[dict(row) for row in rows],
            "note":"Each row is a capture, not proof of an independent market session. Overlapping time ranges must be excluded before multi-session validation.",
            "live_trading_enabled":False}





@app.post("/api/bots/{bot_id}/archive-validation")
def bot_archive_validation(bot_id: int, request: Request):
    """Validate a digit strategy against archived, non-overlapping capture windows."""
    user = require_user(request)
    with engine.connect() as c:
        bot = c.execute(text("""SELECT market,contract,expiry_ticks,expiry_unit,barrier_offset,digit FROM strategy_bots
          WHERE id=:b AND user_id=:u"""), {"b":bot_id,"u":user["id"]}).mappings().first()
        if not bot:
            raise HTTPException(404, "Saved strategy not found.")
        if bot["contract"] not in {"DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
            raise HTTPException(422, "Archive validation currently supports Digit Over/Under/Matches/Differs only.")
        metadata = c.execute(text("""SELECT id,symbol,pip_size,start_epoch,end_epoch,tick_count
          FROM market_tick_collections WHERE symbol=:s
          ORDER BY start_epoch ASC,id ASC LIMIT 100"""), {"s":bot["market"]}).mappings().all()
        collections = []
        for row in metadata:
            ticks = c.execute(text("""SELECT epoch,quote FROM market_archive_ticks
              WHERE collection_id=:id ORDER BY tick_index ASC"""), {"id":row["id"]}).mappings().all()
            collections.append({"id":row["id"],"symbol":row["symbol"],"pip_size":row["pip_size"],
                "start_epoch":row["start_epoch"],"end_epoch":row["end_epoch"],
                "ticks":[{"epoch":tick["epoch"],"quote":tick["quote"]} for tick in ticks]})
    try:
        result = backtest_digit_archive_sessions(
            bot["market"], collections, bot["contract"], int(bot["expiry_ticks"]),
            int(bot["digit"]), (max({row["pip_size"] for row in metadata}, key=lambda value: sum(1 for row in metadata if row["pip_size"] == value)) if metadata else 2)
        )
    except (ValueError,TypeError) as exc:
        raise HTTPException(422,str(exc))
    result["strategy_id"] = bot_id
    result["execution_enabled"] = False
    return result



@app.post("/api/bots/{bot_id}/digit-comparison")
def bot_digit_contract_comparison(bot_id: int, request: Request):
    """Compare all six digit contracts on one intact chronological archive capture."""
    user = require_user(request)
    with engine.connect() as c:
        bot = c.execute(text("""SELECT market,expiry_ticks,digit FROM strategy_bots
          WHERE id=:b AND user_id=:u"""), {"b":bot_id,"u":user["id"]}).mappings().first()
        if not bot:
            raise HTTPException(404, "Saved strategy not found.")
        metadata = c.execute(text("""SELECT id,symbol,pip_size,start_epoch,end_epoch,tick_count
          FROM market_tick_collections WHERE symbol=:s
          ORDER BY start_epoch DESC,id DESC LIMIT 100"""), {"s":bot["market"]}).mappings().all()
        capture = None
        ticks = []
        for row in metadata:
            rows = c.execute(text("""SELECT epoch,quote FROM market_archive_ticks
              WHERE collection_id=:id ORDER BY tick_index ASC"""), {"id":row["id"]}).mappings().all()
            if int(row["tick_count"] or len(rows)) != len(rows) or len(rows) < 500:
                continue
            capture = row
            ticks = [{"epoch":float(tick["epoch"]),"quote":str(tick["quote"])} for tick in rows][-5000:]
            break
    if capture is None:
        raise HTTPException(422, "No single intact archive capture contains at least 500 ticks. Collect a complete capture before running this comparison.")
    selected_pip = int(capture["pip_size"])
    contracts = ("DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF", "DIGITODD", "DIGITEVEN")
    results = {}
    for contract in contracts:
        target = int(bot["digit"]) if contract in {"DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"} else None
        try:
            holdout = backtest_digit_strategy(bot["market"], ticks, contract,
                                               int(bot["expiry_ticks"]), target, selected_pip)
            walk = backtest_digit_walk_forward(bot["market"], ticks, contract,
                                               int(bot["expiry_ticks"]), target, selected_pip)
            calibration = backtest_digit_probability_validation(
                bot["market"], ticks, contract, int(bot["expiry_ticks"]), target, selected_pip
            )
            results[contract] = {
                "status": holdout["status"],
                "qualified_signals": holdout["qualified_signals"],
                "holdout_windows": holdout["holdout_windows"],
                "wins": holdout["wins"], "losses": holdout["losses"],
                "historical_win_rate_percent": holdout["historical_win_rate_percent"],
                "baseline_win_rate_percent": holdout["baseline_win_rate_percent"],
                "walk_forward_status": walk["status"],
                "walk_forward_qualified_signals": walk["qualified_signals"],
                "walk_forward_folds": walk["folds"],
                "probability_validation_status": calibration.get("status"),
                "brier_score": calibration.get("model_brier_score"),
                "baseline_brier_score": calibration.get("baseline_brier_score"),
                "log_loss": calibration.get("model_log_loss"),
                "baseline_log_loss": calibration.get("baseline_log_loss"),
                "validated_edge": False,
                "signal": "NO TRADE",
            }
        except (ValueError, TypeError) as exc:
            results[contract] = {"status": "INSUFFICIENT DATA", "reason": str(exc),
                                 "signal": "NO TRADE", "validated_edge": False}
    return {
        "strategy_id": bot_id, "symbol": bot["market"],
        "expiry_ticks": int(bot["expiry_ticks"]), "digit_target": int(bot["digit"]),
        "source": "one intact saved public tick archive capture",
        "archive_captures_used": 1, "capture_id": capture["id"],
        "unique_ticks_used": len(ticks), "pip_size": selected_pip,
        "method": "same chronological 70/30 holdout and expanding walk-forward folds for each contract; no transitions are created across capture gaps",
        "contracts_tested": list(contracts), "results": results,
        "signal": "NO TRADE", "estimated_win_probability": None,
        "execution_enabled": False, "live_trading_enabled": False,
        "limitations": [
            "The six contracts are evaluated separately on the same single archived capture.",
            "Walk-forward folds reuse this capture and are not independent market sessions.",
            "Historical rates are descriptive and may be hidden when the qualified sample is below the minimum.",
            "Proposal prices, payouts, slippage, and execution are not included; no profitability claim is made.",
            "No result from this report unlocks paper entries or live trading."
        ],
    }


@app.post("/api/bots/{bot_id}/digit-payout-evaluation")
async def bot_digit_payout_evaluation(bot_id: int, request: Request):
    """Compare each digit contract's chronological holdout outcomes with a fresh proposal snapshot."""
    user = require_user(request)
    with engine.connect() as c:
        bot = c.execute(text("""SELECT market,expiry_ticks,digit,stake,currency FROM strategy_bots
          WHERE id=:b AND user_id=:u"""), {"b":bot_id,"u":user["id"]}).mappings().first()
        if not bot:
            raise HTTPException(404, "Saved strategy not found.")
        metadata = c.execute(text("""SELECT id,symbol,pip_size,tick_count FROM market_tick_collections
          WHERE symbol=:s ORDER BY start_epoch DESC,id DESC LIMIT 100"""), {"s":bot["market"]}).mappings().all()
        capture, ticks = None, []
        for row in metadata:
            rows = c.execute(text("""SELECT epoch,quote FROM market_archive_ticks
              WHERE collection_id=:id ORDER BY tick_index ASC"""), {"id":row["id"]}).mappings().all()
            if int(row["tick_count"] or len(rows)) != len(rows) or len(rows) < 500:
                continue
            capture = row
            ticks = [{"epoch":float(x["epoch"]),"quote":str(x["quote"])} for x in rows][-5000:]
            break
    if capture is None:
        raise HTTPException(422, "No single intact archive capture contains at least 500 ticks.")
    contracts = ("DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF","DIGITODD","DIGITEVEN")
    results = {}
    for contract in contracts:
        digit = int(bot["digit"]) if contract in {"DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"} else None
        try:
            holdout = backtest_digit_strategy(bot["market"], ticks, contract,
                int(bot["expiry_ticks"]), digit, int(capture["pip_size"]))
            proposal = await fetch_paper_proposal(bot["market"], contract,
                int(bot["expiry_ticks"]), float(bot["stake"]), bot["currency"], digit)
            economics = payout_aware_holdout_evaluation(
                holdout, proposal["ask_price"], proposal["payout"], float(bot["stake"]))
            results[contract] = {
                "holdout_status": holdout["status"],
                "qualified_signals": holdout["qualified_signals"],
                "wins": holdout["wins"], "losses": holdout["losses"],
                "historical_win_rate_percent": holdout["historical_win_rate_percent"],
                "baseline_win_rate_percent": holdout["baseline_win_rate_percent"],
                "validated_edge": holdout["validated_edge"],
                "proposal_snapshot": proposal,
                "payout_evaluation": economics,
                "signal": "NO TRADE",
            }
        except Exception as exc:
            logger.info("Digit payout evaluation unavailable for %s: %s", contract, type(exc).__name__)
            results[contract] = {
                "status": "UNAVAILABLE",
                "reason": str(exc)[:180],
                "signal": "NO TRADE",
                "forward_expected_value": None,
            }
    return {
        "strategy_id": bot_id, "symbol": bot["market"],
        "expiry_ticks": int(bot["expiry_ticks"]), "digit_target": int(bot["digit"]),
        "currency": bot["currency"], "stake": float(bot["stake"]),
        "capture_id": capture["id"], "unique_ticks_used": len(ticks),
        "pip_size": int(capture["pip_size"]), "contracts_tested": list(contracts),
        "results": results, "signal": "NO TRADE",
        "forward_expected_value": None, "execution_enabled": False,
        "live_trading_enabled": False,
        "method": "one intact chronological 70/30 holdout per contract, priced using a fresh proposal snapshot",
        "limitations": [
            "Current proposal snapshots are applied hypothetically to historical holdout outcomes; archived historical payouts are not available.",
            "A positive holdout EV interval is a research candidate only and requires independent non-overlapping capture replication.",
            "No forward expected value or future win probability is inferred.",
            "No result unlocks paper entries or live trading.",
        ],
    }


@app.post("/api/bots/{bot_id}/archive-payout-evaluation")
async def bot_archive_payout_evaluation(bot_id: int, request: Request):
    """Evaluate six digit contracts against expanding non-overlapping archive tests and current quotes."""
    user = require_user(request)
    with engine.connect() as c:
        bot = c.execute(text("""SELECT market,expiry_ticks,digit,stake,currency FROM strategy_bots
          WHERE id=:b AND user_id=:u"""), {"b":bot_id,"u":user["id"]}).mappings().first()
        if not bot:
            raise HTTPException(404, "Saved strategy not found.")
        metadata = c.execute(text("""SELECT id,symbol,pip_size,start_epoch,end_epoch,tick_count
          FROM market_tick_collections WHERE symbol=:s ORDER BY start_epoch ASC,id ASC LIMIT 100"""),
          {"s":bot["market"]}).mappings().all()
        precision_counts = {}
        for row in metadata:
            precision_counts[int(row["pip_size"])] = precision_counts.get(int(row["pip_size"]), 0) + 1
        selected_pip = max(precision_counts, key=precision_counts.get) if precision_counts else None
        collections = []
        for row in metadata:
            if selected_pip is None or int(row["pip_size"]) != selected_pip:
                continue
            rows = c.execute(text("""SELECT epoch,quote FROM market_archive_ticks
              WHERE collection_id=:id ORDER BY tick_index ASC"""), {"id":row["id"]}).mappings().all()
            if len(rows) != int(row["tick_count"] or len(rows)):
                continue
            collections.append({"id":int(row["id"]),"symbol":row["symbol"],"pip_size":int(row["pip_size"]),
                "start_epoch":row["start_epoch"],"end_epoch":row["end_epoch"],
                "ticks":[{"epoch":float(tick["epoch"]),"quote":str(tick["quote"])} for tick in rows]})
    if not collections:
        raise HTTPException(422, "No intact archive captures are available for this market and quote precision.")
    contracts = ("DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF","DIGITODD","DIGITEVEN")
    results = {}
    for contract in contracts:
        target = int(bot["digit"]) if contract in {"DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"} else None
        try:
            archive = backtest_digit_archive_sessions(bot["market"], collections, contract,
                int(bot["expiry_ticks"]), target, int(selected_pip))
            proposal = await fetch_paper_proposal(bot["market"], contract, int(bot["expiry_ticks"]),
                float(bot["stake"]), bot["currency"], target)
            session_results = []
            positive_sessions = 0
            for session in archive["sessions"]:
                interval = wilson_confidence_interval_percent(int(session["wins"]), int(session["losses"]))
                evaluation = payout_aware_holdout_evaluation({
                    "wins":int(session["wins"]), "losses":int(session["losses"]),
                    "confidence_interval_95_percent":interval},
                    proposal["ask_price"], proposal["payout"], float(bot["stake"]))
                if (session["qualified_signals"] >= 100 and
                        evaluation["ev_confidence_interval_per_contract"] and
                        evaluation["ev_confidence_interval_per_contract"][0] > 0):
                    positive_sessions += 1
                session_results.append({
                    "capture_id":session["collection_id"], "training_capture_count":session["training_capture_count"],
                    "qualified_signals":session["qualified_signals"], "wins":session["wins"],
                    "losses":session["losses"], "holdout_rate_percent":session["historical_rate_percent"],
                    "payout_evaluation":evaluation, "status":session["status"]})
            repeated_positive = positive_sessions >= 2 and archive["scored_session_count"] >= 2
            results[contract] = {
                "archive_status":archive["status"], "accepted_capture_count":archive["accepted_capture_count"],
                "excluded_capture_count":archive["excluded_capture_count"],
                "qualified_signals":archive["qualified_signals"], "wins":archive["wins"],
                "losses":archive["losses"], "historical_win_rate_percent":archive["historical_win_rate_percent"],
                "proposal_snapshot":proposal, "positive_payout_sessions":positive_sessions,
                "scored_sessions":archive["scored_session_count"], "sessions":session_results,
                "status":"REPEATED POSITIVE PAYOUT-ADJUSTED CAPTURE EVIDENCE — RESEARCH CANDIDATE ONLY"
                    if repeated_positive else "NO REPEATED PAYOUT-ADJUSTED EDGE",
                "signal":"NO TRADE", "forward_expected_value":None}
        except Exception as exc:
            logger.info("Archive payout evaluation unavailable for %s: %s", contract, type(exc).__name__)
            results[contract] = {"status":"UNAVAILABLE", "reason":str(exc)[:180],
                "signal":"NO TRADE", "forward_expected_value":None}
    return {"strategy_id":bot_id,"symbol":bot["market"],"expiry_ticks":int(bot["expiry_ticks"]),
        "digit_target":int(bot["digit"]),"currency":bot["currency"],"stake":float(bot["stake"]),
        "pip_size":selected_pip,"capture_count_loaded":len(collections),"contracts_tested":list(contracts),
        "results":results,"signal":"NO TRADE","execution_enabled":False,"live_trading_enabled":False,
        "forward_expected_value":None,"method":"expanding chronological archive tests; each capture is scored only against earlier non-overlapping captures; each capture is priced with one fresh proposal snapshot",
        "limitations":[
            "Archived windows are not verified independent market sessions; overlap and precision mismatches are excluded.",
            "A current proposal snapshot is applied hypothetically to each historical capture; historical payouts are unavailable.",
            "Per-capture Wilson intervals assume independent outcomes and do not account for serial dependence or capture clustering.",
            "A repeated positive result is a research candidate only, not a forecast or profitability guarantee.",
            "No result unlocks paper entries or live trading; NO TRADE remains mandatory."
        ]}


@app.post("/api/bots/{bot_id}/digit-scan")
def bot_digit_contract_scan(bot_id: int, request: Request):
    """Run separate read-only diagnostics for all six digit contracts on saved public tick archives."""
    user = require_user(request)
    with engine.connect() as c:
        bot = c.execute(text("""SELECT market,expiry_ticks,digit FROM strategy_bots
          WHERE id=:b AND user_id=:u"""), {"b":bot_id,"u":user["id"]}).mappings().first()
        if not bot:
            raise HTTPException(404, "Saved strategy not found.")
        metadata = c.execute(text("""SELECT id,symbol,pip_size,start_epoch,end_epoch
          FROM market_tick_collections WHERE symbol=:s
          ORDER BY start_epoch DESC,id DESC LIMIT 100"""), {"s":bot["market"]}).mappings().all()
        pip_counts = {}
        for row in metadata:
            pip_counts[int(row["pip_size"])] = pip_counts.get(int(row["pip_size"]), 0) + 1
        selected_pip = max(pip_counts, key=pip_counts.get) if pip_counts else 2
        merged = {}
        used_captures = 0
        for row in metadata:
            if int(row["pip_size"]) != selected_pip:
                continue
            ticks = c.execute(text("""SELECT epoch,quote FROM market_archive_ticks
              WHERE collection_id=:id ORDER BY tick_index ASC"""), {"id":row["id"]}).mappings().all()
            if ticks:
                used_captures += 1
            for tick in ticks:
                merged[float(tick["epoch"])] = str(tick["quote"])
    ticks = [{"epoch": epoch, "quote": quote}
             for epoch, quote in sorted(merged.items())][-5000:]
    try:
        result = scan_digit_contracts(
            bot["market"], ticks, int(bot["expiry_ticks"]), int(bot["digit"]), selected_pip
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc))
    result.update({
        "strategy_id": bot_id,
        "source": "saved public Deriv tick archives",
        "archive_captures_used": used_captures,
        "unique_ticks_used": len(ticks),
        "pip_size": selected_pip,
        "execution_enabled": False,
        "live_trading_enabled": False,
    })
    return result


@app.post("/api/bots/{bot_id}/backtest")
async def bot_strategy_backtest(bot_id: int, request: Request):
    """Run a read-only chronological holdout replay over public Deriv tick history."""
    user = require_user(request)
    with engine.connect() as c:
        bot = c.execute(text("""SELECT market,contract,expiry_ticks,expiry_unit,barrier_offset,digit FROM strategy_bots
          WHERE id=:b AND user_id=:u"""), {"b":bot_id,"u":user["id"]}).mappings().first()
    if not bot:
        raise HTTPException(404, "Saved strategy not found.")
    if bot["contract"] not in {"CALL","PUT","HIGHER","LOWER","DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
        raise HTTPException(422, "This contract is not supported by the current holdout engine.")
    if bot.get("expiry_unit","t")!="t" and bot["contract"] not in {"CALL","PUT"}:
        raise HTTPException(422, "Digit contract holdout currently supports tick expiry only.")
    uri = "wss://api.derivws.com/trading/v1/options/ws/public"
    try:
        async with websockets.connect(uri, open_timeout=12, close_timeout=3, max_size=2**20) as ws:
            await ws.send(json.dumps({"ticks_history":bot["market"],"adjust_start_time":1,
              "count":5000,"end":"latest","style":"ticks","req_id":7771}))
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=20)
                message = json.loads(raw)
                if message.get("error"):
                    raise RuntimeError(str(message["error"].get("message","History unavailable"))[:180])
                if message.get("req_id") not in (None,7771) and message.get("msg_type") != "history":
                    continue
                history = message.get("history")
                if isinstance(history,dict):
                    prices, times = history.get("prices"), history.get("times")
                    if not isinstance(prices,list) or not isinstance(times,list) or len(prices)!=len(times):
                        raise RuntimeError("Deriv returned an incomplete historical tick series.")
                    ticks=[{"quote":q,"epoch":t} for q,t in zip(prices,times)]
                    break
    except Exception as exc:
        logger.warning("Bot holdout history failed for user %s bot %s: %s",user["id"],bot_id,exc)
        raise HTTPException(502, "Could not retrieve public historical ticks from Deriv. Please retry shortly.")
    if len(ticks)<500:
        raise HTTPException(422, f"Only {len(ticks)} historical ticks returned; at least 500 are required.")
    try:
        from decimal import Decimal
        pip_size=max((max(0,-Decimal(str(q)).as_tuple().exponent) for q in (t["quote"] for t in ticks)),default=2)
        pip_size=min(pip_size,10)
        with engine.begin() as archive_connection:
            archive_record=save_tick_collection(
                archive_connection, bot["market"], ticks, pip_size,
                "Deriv public ticks_history", now()
            )
        if bot["contract"] in {"DIGITOVER","DIGITUNDER","DIGITMATCH","DIGITDIFF"}:
            result=backtest_digit_strategy(bot["market"],ticks,bot["contract"],int(bot["expiry_ticks"]),int(bot["digit"]),pip_size)
            result["walk_forward"]=backtest_digit_walk_forward(bot["market"],ticks,bot["contract"],int(bot["expiry_ticks"]),int(bot["digit"]),pip_size)
            result["probability_validation"]=backtest_digit_probability_validation(bot["market"],ticks,bot["contract"],int(bot["expiry_ticks"]),int(bot["digit"]),pip_size)
        else:
            result=backtest_bot_directional_baseline(bot["market"],ticks,bot["contract"],int(bot["expiry_ticks"]),pip_size,
                bot.get("expiry_unit","t"),bot.get("barrier_offset",0))
    except (ValueError,TypeError) as exc:
        raise HTTPException(422,str(exc))
    result["source"]="Deriv public ticks_history"
    result["ticks_received"]=len(ticks)
    result["archive_collection"]=archive_record
    result["strategy_id"]=bot_id
    result["execution_enabled"]=False
    return result
