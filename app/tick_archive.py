"""Persistent, provenance-aware archive for public Deriv tick-history captures."""
import hashlib
import json
import math
from decimal import Decimal, InvalidOperation

from sqlalchemy import text


def create_tick_archive_tables(connection, id_type):
    connection.execute(text(f"""
        CREATE TABLE IF NOT EXISTS market_tick_collections (
            id {id_type},
            symbol TEXT NOT NULL,
            source TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            start_epoch BIGINT NOT NULL,
            end_epoch BIGINT NOT NULL,
            tick_count INTEGER NOT NULL,
            duplicate_rows INTEGER NOT NULL DEFAULT 0,
            pip_size INTEGER NOT NULL,
            content_sha256 TEXT NOT NULL
        )
    """))
    connection.execute(text("""
        CREATE TABLE IF NOT EXISTS market_archive_ticks (
            collection_id INTEGER NOT NULL,
            tick_index INTEGER NOT NULL,
            epoch BIGINT NOT NULL,
            quote TEXT NOT NULL,
            pip_size INTEGER NOT NULL,
            PRIMARY KEY (collection_id, tick_index)
        )
    """))
    connection.execute(text("""
        CREATE INDEX IF NOT EXISTS ix_market_tick_collections_symbol_time
        ON market_tick_collections(symbol, start_epoch, end_epoch)
    """))
    connection.execute(text("""
        CREATE INDEX IF NOT EXISTS ix_market_archive_ticks_epoch
        ON market_archive_ticks(collection_id, epoch)
    """))


def save_tick_collection(connection, symbol, ticks, pip_size, source, captured_at):
    """Persist one immutable capture; never assume separate captures are independent."""
    if not isinstance(symbol, str) or not symbol or len(symbol) > 40:
        raise ValueError("Invalid market symbol.")
    if not isinstance(source, str) or not source or len(source) > 80:
        raise ValueError("Invalid archive source.")
    if not isinstance(pip_size, int) or isinstance(pip_size, bool) or not 0 <= pip_size <= 10:
        raise ValueError("Invalid pip precision.")
    if not isinstance(ticks, list) or not 1 <= len(ticks) <= 5000:
        raise ValueError("A collection must contain between 1 and 5000 ticks.")

    normalized = []
    previous_epoch = -math.inf
    duplicate_rows = 0
    previous_pair = None
    for index, item in enumerate(ticks):
        if not isinstance(item, dict) or "quote" not in item or "epoch" not in item:
            raise ValueError(f"Tick {index + 1} is missing quote or epoch.")
        try:
            quote = Decimal(str(item["quote"]))
            epoch_raw = float(item["epoch"])
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError(f"Tick {index + 1} has invalid quote or epoch.")
        if not quote.is_finite() or quote <= 0 or not math.isfinite(epoch_raw):
            raise ValueError(f"Tick {index + 1} contains an invalid numeric value.")
        if epoch_raw < previous_epoch:
            raise ValueError("Ticks must be ordered by non-decreasing epoch.")
        epoch = int(epoch_raw)
        if epoch_raw != epoch:
            raise ValueError("Tick epochs must be whole Unix seconds.")
        quote_text = str(item["quote"])
        pair = (epoch, quote_text)
        if pair == previous_pair:
            duplicate_rows += 1
        normalized.append({"index": index, "epoch": epoch, "quote": quote_text})
        previous_epoch = epoch_raw
        previous_pair = pair

    canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    params = {
        "symbol": symbol, "source": source, "captured_at": captured_at,
        "start_epoch": normalized[0]["epoch"], "end_epoch": normalized[-1]["epoch"],
        "tick_count": len(normalized), "duplicate_rows": duplicate_rows,
        "pip_size": pip_size, "digest": digest,
    }
    insert_sql = """
        INSERT INTO market_tick_collections
        (symbol,source,captured_at,start_epoch,end_epoch,tick_count,duplicate_rows,pip_size,content_sha256)
        VALUES (:symbol,:source,:captured_at,:start_epoch,:end_epoch,:tick_count,:duplicate_rows,:pip_size,:digest)
    """
    if connection.dialect.name == "postgresql":
        # TextClause has no .returning(); put RETURNING in the SQL statement.
        collection_id = connection.execute(
            text(insert_sql + " RETURNING id"), params
        ).scalar_one()
    else:
        collection_id = connection.execute(text(insert_sql), params).lastrowid
    connection.execute(text("""
        INSERT INTO market_archive_ticks (collection_id,tick_index,epoch,quote,pip_size)
        VALUES (:collection_id,:tick_index,:epoch,:quote,:pip_size)
    """), [
        {"collection_id": collection_id, "tick_index": row["index"],
         "epoch": row["epoch"], "quote": row["quote"], "pip_size": pip_size}
        for row in normalized
    ])
    return {"collection_id": int(collection_id), "symbol": symbol, "source": source,
            "captured_at": captured_at, "tick_count": len(normalized),
            "duplicate_rows": duplicate_rows, "start_epoch": normalized[0]["epoch"],
            "end_epoch": normalized[-1]["epoch"], "pip_size": pip_size,
            "content_sha256": digest, "independent_session_verified": False}
