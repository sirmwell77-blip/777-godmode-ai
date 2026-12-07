"""Deterministic paper-only contract outcome helpers.

Results are normalized R-units, not broker payout or currency estimates.
"""
from decimal import Decimal, InvalidOperation


SUPPORTED_PAPER_CONTRACTS = {"CALL", "PUT", "HIGHER", "LOWER", "DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF"}


def last_digit(quote, pip_size):
    try:
        value = Decimal(str(quote))
        precision = int(pip_size)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Tick quote and pip_size must be valid numbers.")
    if not value.is_finite() or precision < 0 or precision > 10:
        raise ValueError("Tick quote or pip_size is outside supported bounds.")
    scaled = value * (Decimal(10) ** precision)
    integer = int(scaled.to_integral_value())
    return abs(integer) % 10


def evaluate_contract(contract_type, entry_quote, exit_quote, entry_digit=None, target_digit=5, pip_size=2, barrier_offset=0.0):
    contract = str(contract_type).upper()
    if contract not in SUPPORTED_PAPER_CONTRACTS:
        raise ValueError("This paper runner supports CALL, PUT and four digit contracts only; UPORDOWN has no direction configured.")
    try:
        entry = Decimal(str(entry_quote))
        exit_ = Decimal(str(exit_quote))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Entry and exit quotes must be valid numbers.")
    if not entry.is_finite() or not exit_.is_finite():
        raise ValueError("Entry and exit quotes must be finite.")
    try:
        offset = Decimal(str(barrier_offset))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Barrier offset must be a finite number.")
    if not offset.is_finite():
        raise ValueError("Barrier offset must be a finite number.")
    if contract in {"DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF"} and offset != 0:
        raise ValueError("Barrier offsets are not supported for digit contracts.")
    if contract in {"HIGHER","LOWER"} and offset == 0:
        raise ValueError("HIGHER/LOWER contracts require a non-zero barrier offset.")
    threshold = entry + offset
    if contract in {"CALL","HIGHER"}:
        won = exit_ > threshold
    elif contract in {"PUT","LOWER"}:
        won = exit_ < threshold
    else:
        digit = last_digit(exit_quote, pip_size)
        target = int(target_digit)
        if target < 0 or target > 9:
            raise ValueError("Target digit must be from 0 to 9.")
        won = {
            "DIGITOVER": digit > target,
            "DIGITUNDER": digit < target,
            "DIGITMATCH": digit == target,
            "DIGITDIFF": digit != target,
        }[contract]
    return {"outcome": "WIN" if won else "LOSS", "result_r": 1.0 if won else -1.0}


def session_stop_reason(total_r, rounds_completed, loss_limit_r, take_profit_r, max_rounds):
    """Return a stop reason when a normalized paper-session boundary is reached."""
    total = float(total_r)
    rounds = int(rounds_completed)
    if total >= float(take_profit_r):
        return "Take-profit reached in stake-normalized net result"
    if total <= -float(loss_limit_r):
        return "Session loss limit reached in stake-normalized net result"
    if rounds >= int(max_rounds):
        return "Maximum paper rounds reached"
    return None


def payout_aware_result(outcome, ask_price, payout, stake):
    """Calculate hypothetical net result from a proposal snapshot."""
    try:
        ask, paid, amount = Decimal(str(ask_price)), Decimal(str(payout)), Decimal(str(stake))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Proposal prices and stake must be valid numbers.")
    if not all(x.is_finite() for x in (ask,paid,amount)) or ask<=0 or paid<0 or amount<=0 or paid<ask:
        raise ValueError("Proposal prices and stake are outside valid bounds.")
    if outcome not in {"WIN","LOSS"}:
        raise ValueError("Outcome must be WIN or LOSS.")
    net=paid-ask if outcome=="WIN" else -ask
    return {"net_profit":float(net),"result_r":float(net/amount)}


def backtest_bot_directional_baseline(symbol, raw_ticks, contract_type, expiry_ticks,
                                      pip_size=2, expiry_unit="t", barrier_offset=0.0):
    """Chronological 70/30 holdout baseline using tick or elapsed-time expiry.

    Time expiries resolve to the first observed tick at or after the target epoch.
    Windows are non-overlapping and use the same entry-relative barrier rule as
    the paper runner. This remains an unconditional baseline, not a signal.
    """
    import math
    from bisect import bisect_left
    from decimal import Decimal, InvalidOperation
    if contract_type not in {"CALL", "PUT", "HIGHER", "LOWER"}:
        raise ValueError("Directional baseline supports CALL, PUT, HIGHER and LOWER.")
    if not isinstance(symbol, str) or not symbol.strip() or len(symbol)>40:
        raise ValueError("A valid market symbol is required.")
    if not isinstance(expiry_ticks,int) or isinstance(expiry_ticks,bool) or expiry_ticks<1:
        raise ValueError("Expiry value must be a positive whole number.")
    unit=str(expiry_unit or "t").lower()
    limits={"t":1000,"s":86400,"m":1440,"h":24,"d":7}
    if unit not in limits or expiry_ticks>limits[unit]:
        raise ValueError("Expiry must use ticks, seconds, minutes, hours or days within supported limits.")
    if unit=="t" and expiry_ticks<1:
        raise ValueError("Tick expiry must be positive.")
    if not isinstance(pip_size,int) or isinstance(pip_size,bool) or not 0<=pip_size<=10:
        raise ValueError("Invalid market pip precision.")
    try:
        offset=Decimal(str(barrier_offset))
    except (InvalidOperation,TypeError,ValueError):
        raise ValueError("Barrier offset must be a finite number.")
    if not offset.is_finite() or abs(offset)>Decimal("1000000000"):
        raise ValueError("Barrier offset must be finite and within safe numeric bounds.")
    if contract_type in {"HIGHER","LOWER"} and offset == 0:
        raise ValueError("HIGHER/LOWER contracts require a non-zero barrier offset.")
    if not isinstance(raw_ticks,list) or len(raw_ticks)>5000:
        raise ValueError("Supply between 1 and 5000 historical ticks.")
    ticks=[]; previous=-math.inf
    for i,row in enumerate(raw_ticks):
        if not isinstance(row,dict): raise ValueError(f"Tick {i+1} is invalid.")
        try: q=Decimal(str(row["quote"])); epoch=float(row.get("epoch",i))
        except (KeyError,InvalidOperation,TypeError,ValueError): raise ValueError(f"Tick {i+1} has invalid quote or epoch.")
        if not q.is_finite() or q<=0 or not math.isfinite(epoch) or epoch<previous:
            raise ValueError("Ticks must have finite positive quotes and non-decreasing timestamps.")
        ticks.append((q,epoch)); previous=epoch
    if len(ticks)<10:
        raise ValueError("Not enough timestamped ticks for a chronological holdout.")
    epochs=[x[1] for x in ticks]
    split=int(len(ticks)*0.70)
    seconds={"s":1,"m":60,"h":3600,"d":86400}.get(unit)
    def expiry_index(index, boundary):
        if unit=="t":
            target=index+expiry_ticks
            return target if target<boundary else None
        target_epoch=epochs[index]+expiry_ticks*seconds
        found=bisect_left(epochs,target_epoch,index+1,boundary)
        return found if found<boundary else None
    def outcome_rate(start,end):
        wins=losses=0; cursor=start
        while cursor<end:
            exit_index=expiry_index(cursor,end)
            if exit_index is None: break
            threshold=ticks[cursor][0]+offset
            exit_quote=ticks[exit_index][0]
            won=exit_quote>threshold if contract_type in {"CALL","HIGHER"} else exit_quote<threshold
            if won: wins+=1
            else: losses+=1
            cursor=exit_index
        n=wins+losses
        if not n:return wins,losses,None,None
        z=1.96; p=wins/n; den=1+z*z/n
        centre=(p+z*z/(2*n))/den
        margin=z*math.sqrt((p*(1-p)+z*z/(4*n))/n)/den
        return wins,losses,round(100*p,2),[round(100*max(0,centre-margin),2),round(100*min(1,centre+margin),2)]
    tw,tl,tr,tci=outcome_rate(0,split)
    hw,hl,hr,hci=outcome_rate(split,len(ticks))
    n=hw+hl
    unit_label={"t":"ticks","s":"seconds","m":"minutes","h":"hours","d":"days"}[unit]
    return {"symbol":symbol.strip(),"contract_type":contract_type,
      "expiry_ticks":expiry_ticks if unit=="t" else None,
      "expiry_value":expiry_ticks,"expiry_unit":unit,"expiry_unit_label":unit_label,
      "barrier_offset":float(offset),
      "method":"70% chronological training / 30% unseen holdout; non-overlapping "+unit_label+" expiry windows",
      "training_ticks":split,"holdout_ticks":len(ticks)-split,"training_windows":tw+tl,
      "holdout_windows":n,"wins":hw,"losses":hl,
      "historical_win_rate_percent":hr if n>=100 else None,
      "confidence_interval_95_percent":hci if n>=100 else None,
      "training_baseline_percent":tr,"training_confidence_interval_95_percent":tci,
      "minimum_holdout_windows_for_rate":100,
      "status":"HISTORICAL HOLDOUT BASELINE ONLY" if n>=100 else "INSUFFICIENT HOLDOUT SAMPLE — RATE HIDDEN",
      "signal":"NO TRADE","strategy_edge_validated":False,"mode":"research_only",
      "limitations":["This is an unconditional directional/barrier outcome baseline, not a predictive entry signal.",
       "Time expiry is resolved to the first available market tick at or after the target epoch; sparse feeds can extend observed expiry.",
       "A current proposal must validate the exact expiry unit and barrier offset before strategy save or paper use.",
       "No entry-rule notes are interpreted or tested.",
       "No proposal payout, stake, fees, slippage or expected value is included.",
       "One holdout period does not establish a durable edge; repeated walk-forward validation is required."]}

def payout_economics(ask_price, payout, stake):
    """Derive break-even probability and hypothetical EV from one proposal snapshot.

    No forecast probability is inferred here. Expected value remains unavailable
    until an independently validated probability estimate is supplied.
    """
    from decimal import Decimal, InvalidOperation
    try:
        ask, paid, amount = Decimal(str(ask_price)), Decimal(str(payout)), Decimal(str(stake))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Proposal prices and stake must be valid numbers.")
    if not all(x.is_finite() for x in (ask, paid, amount)) or ask <= 0 or paid <= ask or amount <= 0:
        raise ValueError("A valid proposal requires positive stake and payout greater than ask price.")
    break_even = ask / paid
    win_net = paid - ask
    loss_net = -ask
    return {
        "ask_price": float(ask), "payout": float(paid), "stake": float(amount),
        "currency_break_even_probability": round(float(break_even), 8),
        "currency_break_even_percent": round(float(break_even * 100), 4),
        "net_profit_if_win": float(win_net), "net_profit_if_loss": float(loss_net),
        "net_win_to_loss_ratio": round(float(win_net / ask), 8),
        "expected_value": None, "expected_value_per_stake": None,
        "validated_probability_available": False,
        "status": "BREAK-EVEN THRESHOLD ONLY — FORECAST PROBABILITY NOT VALIDATED",
        "formula": "EV = probability_of_win × payout − ask_price; break-even probability = ask_price ÷ payout",
        "limitations": [
            "This is one live proposal snapshot, not a historical payout series.",
            "No independently validated forecast probability is currently available, so expected value is not calculated.",
            "Proposal prices can change; fees, execution, slippage and real fills are not represented.",
            "This calculation does not place or recommend a trade.",
        ],
    }


def wilson_confidence_interval_percent(wins, losses, z=1.959963984540054):
    """Return a two-sided Wilson interval in percent for a binomial sample."""
    if (not isinstance(wins, int) or isinstance(wins, bool) or wins < 0 or
            not isinstance(losses, int) or isinstance(losses, bool) or losses < 0):
        raise ValueError("Wins and losses must be non-negative integers.")
    n = wins + losses
    if n == 0:
        return None
    p = wins / n
    z2 = z * z
    denominator = 1 + z2 / n
    center = (p + z2 / (2*n)) / denominator
    margin = z * ((p*(1-p)/n + z2/(4*n*n)) ** 0.5) / denominator
    return [round(100 * max(0.0, center-margin), 4),
            round(100 * min(1.0, center+margin), 4)]


def payout_aware_holdout_evaluation(holdout, ask_price, payout, stake, minimum_sample=100):
    """Apply one current proposal snapshot to a contract-specific holdout outcome sample.

    This is a pricing scenario on historical holdout outcomes, not a historical
    payout replay or forward expected-value forecast.
    """
    from decimal import Decimal, InvalidOperation
    try:
        ask, paid, amount = Decimal(str(ask_price)), Decimal(str(payout)), Decimal(str(stake))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Proposal prices and stake must be valid numbers.")
    if not all(x.is_finite() for x in (ask, paid, amount)) or ask <= 0 or paid <= ask or amount <= 0:
        raise ValueError("A valid proposal requires positive stake and payout greater than ask price.")
    if not isinstance(minimum_sample, int) or isinstance(minimum_sample, bool) or minimum_sample < 1:
        raise ValueError("minimum_sample must be a positive integer.")
    wins, losses = int(holdout.get("wins", 0)), int(holdout.get("losses", 0))
    n = wins + losses
    if wins < 0 or losses < 0 or n < 0:
        raise ValueError("Holdout outcomes must be non-negative.")
    break_even = ask / paid
    result = {
        "sample_count": n,
        "wins": wins,
        "losses": losses,
        "ask_price": float(ask),
        "gross_payout_if_win": float(paid),
        "net_profit_if_win": float(paid - ask),
        "net_profit_if_loss": float(-ask),
        "break_even_win_rate_percent": round(float(break_even * 100), 4),
        "observed_holdout_win_rate_percent": None,
        "holdout_net_profit_at_current_quote": None,
        "holdout_roi_percent_at_current_quote": None,
        "holdout_ev_per_contract_at_current_quote": None,
        "ev_confidence_interval_per_contract": None,
        "pricing_basis": "one current Deriv proposal snapshot applied hypothetically to historical holdout outcomes",
        "forward_expected_value": None,
        "status": "INSUFFICIENT HOLDOUT SAMPLE",
        "signal": "NO TRADE",
        "mode": "research_only",
    }
    if n < minimum_sample:
        return result
    p = Decimal(wins) / Decimal(n)
    net_win, net_loss = paid - ask, -ask
    ev = p * net_win + (Decimal(1) - p) * net_loss
    total_net = Decimal(wins) * net_win + Decimal(losses) * net_loss
    interval = holdout.get("confidence_interval_95_percent")
    ev_interval = None
    if isinstance(interval, (list, tuple)) and len(interval) == 2:
        try:
            low, high = Decimal(str(interval[0])) / 100, Decimal(str(interval[1])) / 100
            ev_interval = [float(low * paid - ask), float(high * paid - ask)]
        except (InvalidOperation, TypeError, ValueError):
            ev_interval = None
    result.update({
        "observed_holdout_win_rate_percent": round(float(p * 100), 4),
        "holdout_net_profit_at_current_quote": round(float(total_net), 8),
        "holdout_roi_percent_at_current_quote": round(float(total_net / (ask * n) * 100), 4),
        "holdout_ev_per_contract_at_current_quote": round(float(ev), 8),
        "ev_confidence_interval_per_contract": [round(x, 8) for x in ev_interval] if ev_interval else None,
    })
    if ev_interval and ev_interval[0] > 0:
        result["status"] = "POSITIVE HOLDOUT EV AT CURRENT QUOTE — REQUIRES INDEPENDENT REPLICATION"
    elif ev_interval and ev_interval[1] < 0:
        result["status"] = "NEGATIVE HOLDOUT EV AT CURRENT QUOTE"
    else:
        result["status"] = "NO CLEAR PAYOUT-ADJUSTED EDGE"
    result["limitations"] = [
        "The current proposal snapshot is applied hypothetically to historical holdout outcomes; historical prices and payouts were not archived for each outcome.",
        "The confidence interval reflects the holdout win-rate interval transformed by this payout snapshot; it does not account for serial dependence or market regime changes.",
        "This is not forward expected value, a live-fill estimate, or a profitability guarantee.",
        "No signal is activated; NO TRADE remains mandatory.",
    ]
    return result


def summarize_payout_history(rounds, minimum_sample=100):
    """Summarize stored proposal snapshots paired with paper outcomes.

    Only completed rows with valid ask/payout/net values are included. This is
    realized paper replay accounting, not a forward expected-value forecast.
    """
    from decimal import Decimal, InvalidOperation
    if not isinstance(minimum_sample, int) or isinstance(minimum_sample, bool) or minimum_sample < 1:
        raise ValueError("minimum_sample must be a positive integer")
    valid=[]
    for row in rounds:
        try:
            ask=Decimal(str(row["ask_price"]))
            payout=Decimal(str(row["payout"]))
            net=Decimal(str(row["net_profit"]))
            stake=Decimal(str(row["stake"]))
            outcome=str(row["outcome"]).upper()
            if not all(x.is_finite() for x in (ask,payout,net,stake)) or ask<=0 or payout<=ask or stake<=0:
                continue
            if outcome not in {"WIN","LOSS"}: continue
            valid.append((ask,payout,net,stake,outcome))
        except (KeyError,InvalidOperation,TypeError,ValueError):
            continue
    n=len(valid)
    if not n:
        return {"sample_count":0,"status":"NO COMPLETED PRICED PAPER ROUNDS",
                "observed_win_rate":None,"break_even_probability":None,
                "realized_net_profit":None,"realized_roi_percent":None,
                "historical_ev_per_stake":None,"forward_expected_value":None,
                "historical_result":"NOT ASSESSED"}
    total_ask=sum((x[0] for x in valid),Decimal(0))
    total_payout=sum((x[1] for x in valid),Decimal(0))
    total_net=sum((x[2] for x in valid),Decimal(0))
    total_stake=sum((x[3] for x in valid),Decimal(0))
    wins=sum(1 for x in valid if x[4]=="WIN")
    break_even=total_ask/total_payout
    win_rate=Decimal(wins)/Decimal(n)
    roi=total_net/total_stake*100
    sufficient=n>=minimum_sample
    return {
        "sample_count":n,"wins":wins,"losses":n-wins,
        "observed_win_rate_percent":round(float(win_rate*100),4) if sufficient else None,
        "break_even_probability_percent":round(float(break_even*100),4),
        "realized_net_profit":round(float(total_net),8),
        "realized_roi_percent":round(float(roi),4) if sufficient else None,
        "historical_ev_per_stake":round(float(total_net/total_stake),8) if sufficient else None,
        "forward_expected_value":None,
        "historical_result":("POSITIVE PAPER REPLAY RESULT" if total_net>0 else "NEGATIVE PAPER REPLAY RESULT" if total_net<0 else "BREAKEVEN PAPER REPLAY RESULT") if sufficient else "INSUFFICIENT SAMPLE — RESULT NOT QUALIFIED",
        "status":"SUFFICIENT PAPER SAMPLE — NOT A LIVE OR FUTURE PROFITABILITY CLAIM" if sufficient else "INSUFFICIENT PAPER SAMPLE",
        "limitations":[
            "Uses stored proposal ask/payout snapshots paired with simulated paper outcomes only.",
            "Historical paper replay performance is not a forward expected-value estimate.",
            "The minimum sample threshold does not establish independent market sessions.",
            "Proposal timing, execution, slippage and real fills may differ from the replay.",
            "No live orders are placed; this result is not a trading recommendation.",
        ],
    }

def compare_strategy_histories(records, minimum_sample=100):
    """Compare strategies only within matching market/expiry-unit/barrier/currency cohorts."""
    from collections import defaultdict
    cohorts=defaultdict(lambda: defaultdict(list))
    metadata={}
    for record in records:
        try:
            bot_id=int(record["bot_id"])
            market=str(record["market"])
            contract=str(record["contract"])
            expiry=int(record.get("expiry_value",record["expiry_ticks"]))
            unit=str(record.get("expiry_unit") or "t").lower()
            offset=float(record.get("barrier_offset") or 0)
            currency=str(record["currency"])
            stake=record["stake"]
            if unit not in {"t","s","m","h","d"}:
                continue
            cohort=(market,expiry,unit,offset,currency)
            metadata[(cohort,bot_id)]={"bot_id":bot_id,"name":str(record.get("name") or f"Strategy {bot_id}"),
                "market":market,"contract":contract,"expiry_ticks":expiry if unit=="t" else None,
                "expiry_value":expiry,"expiry_unit":unit,"barrier_offset":offset,"currency":currency}
            cohorts[cohort][bot_id].append({"ask_price":record.get("ask_price"),
                "payout":record.get("payout"),"net_profit":record.get("net_profit"),
                "outcome":record.get("outcome"),"stake":stake})
        except (KeyError,TypeError,ValueError):
            continue
    output=[]
    for (market,expiry,unit,offset,currency), strategies in sorted(cohorts.items()):
        comparisons=[]
        for bot_id, rounds in strategies.items():
            summary=summarize_payout_history(rounds,minimum_sample=minimum_sample)
            comparisons.append({**metadata[((market,expiry,unit,offset,currency),bot_id)],**summary,
                "rank":None,"comparison_basis":"same market, expiry value/unit, barrier offset and currency"})
        qualified=[x for x in comparisons if x["sample_count"]>=minimum_sample and x.get("realized_roi_percent") is not None]
        qualified.sort(key=lambda x:(x["realized_roi_percent"],x["realized_net_profit"]),reverse=True)
        for rank,item in enumerate(qualified,1): item["rank"]=rank
        output.append({"market":market,"expiry_ticks":expiry if unit=="t" else None,
            "expiry_value":expiry,"expiry_unit":unit,"barrier_offset":offset,"currency":currency,
            "strategy_count":len(comparisons),"qualified_strategy_count":len(qualified),
            "ranking_status":"DESCRIPTIVE PAPER RESULTS ONLY" if qualified else "NO STRATEGY HAS THE MINIMUM SAMPLE",
            "strategies":sorted(comparisons,key=lambda x:(x["rank"] is None,x["rank"] or 999,x["name"]))})
    return {"cohorts":output,"minimum_rounds_per_strategy":minimum_sample,
        "forward_expected_value":None,"signal":"NO TRADE",
        "status":"HISTORICAL COMPARISON — NOT A FUTURE PERFORMANCE RANKING",
        "limitations":[
            "Strategies are compared only when market, expiry value and unit, barrier offset and currency match.",
            "Ranking uses realized paper replay ROI from contemporaneous proposal snapshots.",
            "Different cohorts are not directly ranked against one another.",
            "At least the minimum completed priced rounds are required per strategy.",
            "Paper outcomes do not establish independent sessions, future probabilities, real fills or profitability.",
            "No forecast probability, forward expected value or trading recommendation is produced.",
        ],"execution_enabled":False,"live_trading_enabled":False}


def paper_entry_gate():
    """Fail closed until a contract-specific entry signal is validated.

    The current runner has no executable entry-rule evaluator. It must not
    open simulated positions on every tick and label those outcomes strategy
    performance. This gate is intentionally closed for all contracts.
    """
    return {
        "allowed": False,
        "signal": "NO TRADE",
        "status": "ENTRY SIGNAL NOT VALIDATED",
        "reason": (
            "Saved entry-rule notes are descriptive only. No executable "
            "contract-specific signal has passed chronological holdout and "
            "non-overlapping archive validation."
        ),
        "execution_enabled": False,
        "live_trading_enabled": False,
    }
