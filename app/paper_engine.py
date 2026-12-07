"""Deterministic paper-only contract outcome helpers.

Results are normalized R-units, not broker payout or currency estimates.
"""
from decimal import Decimal, InvalidOperation


SUPPORTED_PAPER_CONTRACTS = {"CALL", "PUT", "DIGITOVER", "DIGITUNDER", "DIGITMATCH", "DIGITDIFF"}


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


def evaluate_contract(contract_type, entry_quote, exit_quote, entry_digit=None, target_digit=5, pip_size=2):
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
    if contract == "CALL":
        won = exit_ > entry
    elif contract == "PUT":
        won = exit_ < entry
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
