"""Continuous, opt-in collector for Deriv's public tick stream.

This module never authenticates a trading account and never sends order requests.
"""
import asyncio
import json
import logging
from datetime import datetime, timezone

import websockets

from app.tick_archive import save_tick_collection

logger = logging.getLogger("godmode.tick_collector")
PUBLIC_TICK_URI = "wss://api.derivws.com/trading/v1/options/ws/public"
BATCH_SIZE = 5000


def complete_batch_prefix(buffer, next_epoch, batch_size=BATCH_SIZE):
    """Return a safe full batch only when the next tick starts a later second.

    This keeps adjacent archived batches non-overlapping even though Deriv tick
    timestamps have one-second resolution and many ticks can share a timestamp.
    """
    if len(buffer) < batch_size:
        return [], buffer
    boundary_epoch = buffer[batch_size - 1]["epoch"]
    if int(next_epoch) <= int(boundary_epoch):
        return [], buffer
    return buffer[:batch_size], buffer[batch_size:]


def persist_batch(database_engine, symbol, batch, pip_size):
    if not batch:
        return None
    with database_engine.begin() as connection:
        return save_tick_collection(
            connection, symbol, batch, pip_size, "deriv-public-stream",
            datetime.now(timezone.utc).isoformat()
        )


async def run_public_tick_collector(database_engine, symbol):
    """Stream one symbol, archive bounded batches, and reconnect until cancelled."""
    buffer = []
    current_pip_size = None
    reconnect_delay = 2
    try:
        while True:
            try:
                async with websockets.connect(
                    PUBLIC_TICK_URI, open_timeout=12, close_timeout=3,
                    ping_interval=20, max_size=2**20
                ) as websocket:
                    await websocket.send(json.dumps({"ticks": symbol, "subscribe": 1}))
                    reconnect_delay = 2
                    async for raw in websocket:
                        message = json.loads(raw)
                        if message.get("error"):
                            raise RuntimeError(str(message["error"].get("message", "Tick feed error"))[:180])
                        tick = message.get("tick")
                        if not isinstance(tick, dict):
                            continue
                        if tick.get("symbol") and tick["symbol"] != symbol:
                            continue
                        quote, epoch, pip_size = tick.get("quote"), tick.get("epoch"), tick.get("pip_size")
                        if quote is None or epoch is None or pip_size is None:
                            continue
                        epoch, pip_size = int(epoch), int(pip_size)
                        if current_pip_size is not None and pip_size != current_pip_size:
                            raise RuntimeError("Market quote precision changed during collection")
                        current_pip_size = pip_size
                        row = {"quote": str(quote), "epoch": epoch}
                        if buffer and epoch < buffer[-1]["epoch"]:
                            # Ignore stale ticks replayed after a reconnect; never reorder archive rows.
                            continue
                        if len(buffer) >= BATCH_SIZE:
                            batch, remainder = complete_batch_prefix(buffer, epoch)
                            if batch:
                                persist_batch(database_engine, symbol, batch, current_pip_size)
                                buffer = remainder
                        buffer.append(row)
                    await asyncio.sleep(reconnect_delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Public tick collector for %s reconnecting: %s", symbol, type(exc).__name__)
                await asyncio.sleep(reconnect_delay)
                reconnect_delay = min(reconnect_delay * 2, 30)
    finally:
        # Preserve the last partial capture on stop/restart/disconnect cancellation.
        if buffer and current_pip_size is not None:
            try:
                persist_batch(database_engine, symbol, buffer, current_pip_size)
            except Exception:
                logger.exception("Could not persist final tick batch for %s", symbol)
