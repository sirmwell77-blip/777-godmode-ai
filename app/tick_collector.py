"""Continuous, opt-in collector for Deriv's public tick stream.

This module never authenticates a trading account and never sends order requests.
"""
import asyncio
import json
import logging
import time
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


async def run_public_tick_collector(database_engine, symbol, on_event=None):
    """Stream public ticks, persist bounded batches, and reconnect until cancelled."""
    buffer=[]
    current_pip_size=None
    reconnect_delay=2
    total_ticks=0
    batches_saved=0
    reconnects=0
    last_progress=time.monotonic()

    def emit(event):
        if on_event:
            try:
                on_event(event)
            except Exception:
                logger.exception("Collector status callback failed for %s",symbol)

    def save(batch):
        nonlocal batches_saved
        if not batch:
            return None
        quality=assess_tick_quality(batch)
        result=persist_batch(database_engine,symbol,batch,current_pip_size)
        batches_saved+=1
        emit({"type":"batch_saved","at":datetime.now(timezone.utc).isoformat(),
              "batches_saved":batches_saved,"collection_id":result["collection_id"],
              "quality_status":quality["status"],"quality_detail":quality["detail"],
              "tick_count":len(batch)})
        return result

    try:
        while True:
            try:
                async with websockets.connect(PUBLIC_TICK_URI,open_timeout=12,close_timeout=3,ping_interval=20,max_size=2**20) as websocket:
                    await websocket.send(json.dumps({"ticks":symbol,"subscribe":1}))
                    reconnect_delay=2
                    emit({"type":"connected"})
                    async for raw in websocket:
                        message=json.loads(raw)
                        if message.get("error"):
                            raise RuntimeError(str(message["error"].get("message","Tick feed error"))[:180])
                        tick=message.get("tick")
                        if not isinstance(tick,dict):
                            continue
                        if tick.get("symbol") and tick["symbol"]!=symbol:
                            continue
                        quote,epoch,pip_size=tick.get("quote"),tick.get("epoch"),tick.get("pip_size")
                        if quote is None or epoch is None or pip_size is None:
                            continue
                        epoch,pip_size=int(epoch),int(pip_size)
                        if current_pip_size is not None and pip_size!=current_pip_size:
                            raise RuntimeError("Market quote precision changed during collection")
                        current_pip_size=pip_size
                        row={"quote":str(quote),"epoch":epoch}
                        if buffer and epoch<buffer[-1]["epoch"]:
                            continue
                        if len(buffer)>=BATCH_SIZE:
                            batch,remainder=complete_batch_prefix(buffer,epoch)
                            if batch:
                                save(batch)
                                buffer=remainder
                        buffer.append(row)
                        total_ticks+=1
                        if time.monotonic()-last_progress>=10:
                            emit({"type":"tick","at":datetime.now(timezone.utc).isoformat(),"ticks_received":total_ticks})
                            last_progress=time.monotonic()
                    reconnects+=1
                    emit({"type":"reconnect","reconnects":reconnects,"reason":"Feed closed; reconnecting"})
                    await asyncio.sleep(reconnect_delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                reconnects+=1
                emit({"type":"reconnect","reconnects":reconnects,"reason":type(exc).__name__})
                logger.warning("Public tick collector for %s reconnecting: %s",symbol,type(exc).__name__)
                await asyncio.sleep(reconnect_delay)
                reconnect_delay=min(reconnect_delay*2,30)
    finally:
        if buffer and current_pip_size is not None:
            try:
                save(buffer)
            except Exception:
                logger.exception("Could not persist final tick batch for %s",symbol)
        emit({"type":"stopped"})


def assess_tick_quality(ticks):
    """Summarize archive integrity without claiming statistical independence."""
    if not ticks:
        return {"status":"EMPTY","detail":"No ticks in batch.","duplicate_pairs":0,
                "max_gap_seconds":0,"gap_count":0}
    duplicate_pairs=0
    gaps=[]
    previous=None
    for row in ticks:
        current=(int(row["epoch"]),str(row["quote"]))
        if current==previous:
            duplicate_pairs+=1
        if previous is not None:
            gap=current[0]-previous[0]
            if gap>1:
                gaps.append(gap)
        previous=current
    max_gap=max(gaps,default=0)
    warnings=[]
    if duplicate_pairs:
        warnings.append(f"{duplicate_pairs} adjacent identical tick rows")
    if gaps:
        warnings.append(f"{len(gaps)} timestamp gaps; largest {max_gap}s")
    return {"status":"CHECK" if warnings else "OK",
            "detail":"; ".join(warnings) if warnings else "No adjacent duplicate pairs or timestamp gaps detected.",
            "duplicate_pairs":duplicate_pairs,"max_gap_seconds":max_gap,"gap_count":len(gaps)}
