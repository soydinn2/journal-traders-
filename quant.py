"""
DCT Journal — Quantitative Trading Analytics Engine (quant.py)
================================================================
Institutional-grade performance, risk, expectancy, drawdown, consistency,
and session analytics engine designed for multi-portfolio trading ledgers
(Forex / CFD / Futures, Crypto, and Global Equities).
"""

import math
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


@dataclass
class NormalizedTrade:
    """Strongly typed representation of a single trade execution."""

    id: str
    date: str
    asset_class: str
    pair: str
    direction: str
    result: str
    session: str
    setup: str
    bias: str
    reason_entry: str
    rr: float
    fee: float
    net_pnl: float
    notes: str


def _to_list(raw: Any) -> List[Any]:
    """Convert Firebase object-maps or lists into a clean Python list."""
    if isinstance(raw, list):
        return [item for item in raw if item is not None]
    if isinstance(raw, dict):
        try:
            ordered_keys = sorted(raw.keys(), key=lambda k: int(k))
        except ValueError:
            ordered_keys = sorted(raw.keys())
        return [raw[k] for k in ordered_keys if raw[k] is not None]
    return []


def normalize_trade(raw: Dict[str, Any], index: int = 0) -> NormalizedTrade:
    """Sanitize and normalize a raw trade dictionary into a NormalizedTrade."""
    net_pnl = float(raw.get("netPnl") or 0.0)
    raw_res = str(raw.get("result") or "").upper()
    if raw_res in {"WIN", "LOSS", "BE"}:
        result = raw_res
    elif net_pnl > 0:
        result = "WIN"
    elif net_pnl < 0:
        result = "LOSS"
    else:
        result = "BE"

    asset_cls = str(raw.get("assetClass") or "FOREX").upper()
    if asset_cls not in {"FOREX", "CRYPTO", "STOCK"}:
        asset_cls = "FOREX"

    direction = "SHORT" if str(raw.get("direction") or "").upper() == "SHORT" else "LONG"
    default_now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")

    return NormalizedTrade(
        id=str(raw.get("id") or f"tr_{index}"),
        date=str(raw.get("date") or default_now),
        asset_class=asset_cls,
        pair=str(raw.get("pair") or "XAUUSD").upper(),
        direction=direction,
        result=result,
        session=str(raw.get("session") or "NY AM"),
        setup=str(raw.get("setup") or ""),
        bias=str(raw.get("bias") or ""),
        reason_entry=str(raw.get("reasonEntry") or raw.get("reason") or ""),
        rr=float(raw.get("rr") or 0.0),
        fee=float(raw.get("fee") or 0.0),
        net_pnl=net_pnl,
        notes=str(raw.get("notes") or ""),
    )


def calculate_kelly_criterion(win_rate_prob: float, payoff_ratio: float) -> float:
    """
    Compute Kelly Criterion optimal risk percentage:
    f* = p - (1 - p) / b
    Clamped to [0, 100] percentage scale.
    """
    if payoff_ratio <= 0.0 or win_rate_prob <= 0.0:
        return 0.0
    kelly_fraction = win_rate_prob - ((1.0 - win_rate_prob) / payoff_ratio)
    return round(max(0.0, min(100.0, kelly_fraction * 100.0)), 2)


def calculate_sharpe_and_sortino(returns: List[float], risk_free_rate: float = 0.0) -> Dict[str, float]:
    """
    Compute per-trade annualized-style Sharpe and Sortino ratios from trade returns.
    """
    n = len(returns)
    if n < 2:
        return {"sharpeRatio": 0.0, "sortinoRatio": 0.0}

    excess = [r - risk_free_rate for r in returns]
    mean_excess = statistics.mean(excess)
    std_dev = statistics.stdev(excess)
    sharpe = (mean_excess / std_dev) * math.sqrt(n) if std_dev > 1e-9 else 0.0

    downside = [min(0.0, r) ** 2 for r in excess]
    downside_dev = math.sqrt(sum(downside) / n)
    sortino = (mean_excess / downside_dev) * math.sqrt(n) if downside_dev > 1e-9 else 0.0

    return {
        "sharpeRatio": round(sharpe, 2),
        "sortinoRatio": round(sortino, 2),
    }


def calculate_consistency_score(trades: List[NormalizedTrade]) -> float:
    """
    Calculate prop-firm style Consistency Score (%):
    100% * (1 - (Best Positive Day P&L / Sum of All Positive Days P&L)).
    """
    daily_pnl: Dict[str, float] = defaultdict(float)
    for tr in trades:
        day_key = tr.date[:10]
        if day_key:
            daily_pnl[day_key] += tr.net_pnl

    positive_days = [val for val in daily_pnl.values() if val > 0]
    total_positive = sum(positive_days)
    if total_positive <= 0:
        return 100.0 if trades else 0.0

    best_day = max(positive_days)
    score = (1.0 - (best_day / total_positive)) * 100.0
    return round(max(0.0, min(100.0, score)), 1)


def analyze_account_performance(account: Dict[str, Any], market_filter: str = "ALL") -> Dict[str, Any]:
    """
    Perform comprehensive quantitative portfolio analysis matching the DCT Journal
    dashboard, drawdown engine, session breakdown, and daily P&L calendar.
    """
    initial_balance = float(account.get("initialBalance") or 0.0)
    raw_trades = _to_list(account.get("trades", []))
    all_trades = [normalize_trade(tr, idx) for idx, tr in enumerate(raw_trades)]
    all_trades.sort(key=lambda t: t.date)

    overall_pnl = 0.0
    overall_running = initial_balance
    overall_peak = initial_balance
    overall_max_dd = 0.0

    for tr in all_trades:
        overall_pnl += tr.net_pnl
        overall_running += tr.net_pnl
        if overall_running > overall_peak:
            overall_peak = overall_running
        if overall_peak > 0:
            dd = max(0.0, ((overall_peak - overall_running) / overall_peak) * 100.0)
            if dd > overall_max_dd:
                overall_max_dd = dd

    filtered_trades = (
        all_trades
        if market_filter == "ALL"
        else [tr for tr in all_trades if tr.asset_class == market_filter]
    )

    total_net_pnl = 0.0
    gross_profit = 0.0
    gross_loss = 0.0
    wins = 0
    losses = 0
    be_count = 0
    net_r = 0.0
    best_trade: Optional[float] = None
    worst_trade: Optional[float] = None

    equity_curve = [round(initial_balance, 2)]
    equity_labels = ["Start"]
    drawdown_curve = [0.0]
    trade_returns: List[float] = []

    running_equity = initial_balance
    peak_equity = initial_balance
    max_dd_pct = 0.0

    for idx, tr in enumerate(filtered_trades):
        prev_eq = running_equity
        total_net_pnl += tr.net_pnl
        net_r += tr.rr

        if tr.net_pnl > 0 or tr.result == "WIN":
            wins += 1
            gross_profit += max(0.0, tr.net_pnl)
        elif tr.net_pnl < 0 or tr.result == "LOSS":
            losses += 1
            gross_loss += abs(min(0.0, tr.net_pnl))
        else:
            be_count += 1

        if best_trade is None or tr.net_pnl > best_trade:
            best_trade = tr.net_pnl
        if worst_trade is None or tr.net_pnl < worst_trade:
            worst_trade = tr.net_pnl

        running_equity += tr.net_pnl
        if prev_eq > 0:
            trade_returns.append(tr.net_pnl / prev_eq)

        if running_equity > peak_equity:
            peak_equity = running_equity

        dd_pct = max(0.0, ((peak_equity - running_equity) / peak_equity) * 100.0) if peak_equity > 0 else 0.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

        equity_curve.append(round(running_equity, 2))
        equity_labels.append(f"#{idx + 1} {tr.pair}")
        drawdown_curve.append(round(dd_pct, 2))

    total_trades = len(filtered_trades)
    win_rate = (wins / total_trades) * 100.0 if total_trades > 0 else 0.0
    avg_r = (net_r / total_trades) if total_trades > 0 else 0.0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.99 if gross_profit > 0 else 0.0)
    avg_win = (gross_profit / wins) if wins > 0 else 0.0
    avg_loss = (gross_loss / losses) if losses > 0 else 0.0
    expectancy = (total_net_pnl / total_trades) if total_trades > 0 else 0.0
    payoff = (avg_win / avg_loss) if avg_loss > 0 else 0.0
    win_prob = (wins / total_trades) if total_trades > 0 else 0.0
    kelly_pct = calculate_kelly_criterion(win_prob, payoff)
    ratios = calculate_sharpe_and_sortino(trade_returns)

    streak = 0
    for tr in reversed(filtered_trades):
        if tr.net_pnl > 0:
            if streak < 0:
                break
            streak += 1
        elif tr.net_pnl < 0:
            if streak > 0:
                break
            streak -= 1
        else:
            break

    sessions = ["Asia", "London", "NY AM", "NY PM"]
    session_breakdown = []
    for sess in sessions:
        s_trades = [t for t in filtered_trades if t.session.lower() == sess.lower()]
        s_pnl = sum(t.net_pnl for t in s_trades)
        s_rr = sum(t.rr for t in s_trades)
        s_wins = sum(1 for t in s_trades if t.net_pnl > 0 or t.result == "WIN")
        s_wr = (s_wins / len(s_trades)) * 100.0 if s_trades else 0.0
        session_breakdown.append(
            {
                "session": sess,
                "trades": len(s_trades),
                "netPnl": round(s_pnl, 2),
                "netR": round(s_rr, 2),
                "winRate": round(s_wr, 1),
            }
        )

    daily_pnl_map: Dict[str, Dict[str, Any]] = {}
    for tr in filtered_trades:
        day_key = tr.date[:10]
        if not day_key:
            continue
        if day_key not in daily_pnl_map:
            daily_pnl_map[day_key] = {"netPnl": 0.0, "trades": 0}
        daily_pnl_map[day_key]["netPnl"] = round(daily_pnl_map[day_key]["netPnl"] + tr.net_pnl, 2)
        daily_pnl_map[day_key]["trades"] += 1

    market_return_pct = (total_net_pnl / initial_balance) * 100.0 if initial_balance > 0 else 0.0
    overall_return_pct = (overall_pnl / initial_balance) * 100.0 if initial_balance > 0 else 0.0

    return {
        "marketFilter": market_filter,
        "initialBalance": round(initial_balance, 2),
        "overallBalance": round(initial_balance + overall_pnl, 2),
        "overallPnl": round(overall_pnl, 2),
        "overallReturnPct": round(overall_return_pct, 2),
        "overallMaxDD": round(overall_max_dd, 2),
        "totalNetPnl": round(total_net_pnl, 2),
        "marketReturnPct": round(market_return_pct, 2),
        "totalTrades": total_trades,
        "wins": wins,
        "losses": losses,
        "beCount": be_count,
        "winRate": round(win_rate, 1),
        "netR": round(net_r, 2),
        "avgR": round(avg_r, 2),
        "profitFactor": round(profit_factor, 2),
        "avgWin": round(avg_win, 2),
        "avgLoss": round(avg_loss, 2),
        "expectancy": round(expectancy, 2),
        "payoff": round(payoff, 2),
        "kellyPct": kelly_pct,
        "sharpeRatio": ratios["sharpeRatio"],
        "sortinoRatio": ratios["sortinoRatio"],
        "bestTrade": round(best_trade or 0.0, 2),
        "worstTrade": round(worst_trade or 0.0, 2),
        "streak": streak,
        "consistency": calculate_consistency_score(filtered_trades),
        "maxDrawdownPct": round(max_dd_pct, 2),
        "equityCurve": equity_curve,
        "equityLabels": equity_labels,
        "drawdownCurve": drawdown_curve,
        "sessionBreakdown": session_breakdown,
        "dailyPnlMap": daily_pnl_map,
        "normalizedTrades": [asdict(t) for t in filtered_trades],
    }


def calculate_position_size(
    account_balance: float,
    risk_percent: float,
    stop_loss_pips_or_points: float,
    pip_value_per_unit: float = 10.0,
) -> Dict[str, float]:
    """Calculate exact position sizing based on account balance and risk percentage."""
    if account_balance <= 0 or risk_percent <= 0 or stop_loss_pips_or_points <= 0 or pip_value_per_unit <= 0:
        return {"riskAmount": 0.0, "positionSize": 0.0}

    risk_amount = account_balance * (risk_percent / 100.0)
    units = risk_amount / (stop_loss_pips_or_points * pip_value_per_unit)
    return {
        "riskAmount": round(risk_amount, 2),
        "positionSize": round(units, 4),
    }


if __name__ == "__main__":
    sample_account = {
        "initialBalance": 10000,
        "trades": [
            {"id": "1", "date": "2026-12-07T14:30", "assetClass": "FOREX", "pair": "XAUUSD", "direction": "LONG", "result": "WIN", "session": "NY AM", "rr": 2.5, "netPnl": 250},
            {"id": "2", "date": "2026-12-08T09:15", "assetClass": "FOREX", "pair": "NAS100", "direction": "SHORT", "result": "LOSS", "session": "London", "rr": -1.0, "netPnl": -100},
        ],
    }
    print(analyze_account_performance(sample_account))
