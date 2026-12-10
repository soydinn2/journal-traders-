"""
D Capital Traders (DCT) — Quantitative Analytics & Multi-Format Trade Parser
Handles portfolio calculations (Equity Curve, Drawdown, Profit Factor, Expectancy,
Consistency) and extracts trade logs + TradingView /x/ snapshot image URLs from
DOCX, XLSX, CSV, PDF, JSON, and raw text across regional and standard links.
"""

from __future__ import annotations

import csv
import datetime
import io
import json
import re
import time
import zipfile
from typing import Any, Dict, List


KNOWN_CONFLUENCES = [
    "IRL ERL",
    "ERL IRL",
    "LIQUIDITY TO LIQUIDITY",
    "PDH",
    "PDL",
    "PWH",
    "PWL",
    "PMH",
    "PML",
    "OLHC",
    "OHLC",
    "CISD",
    "FVG",
    "IFVG",
    "BB",
    "OB",
    "RDRB",
    "TPD",
    "PSP",
    "SMT",
    "Daily.C",
    "Monthly.C",
    "90M.c",
    "Micro.c",
    "TAKE LIQUIDTY",
    "Market",
    "Buy Limit",
    "Sell Limit",
    "3M",
    "1M",
    "1W",
    "1D",
    "6h",
    "4h",
    "1h",
    "30m",
    "15m",
    "10m",
    "5m",
    "3m",
    "1m",
    "30s",
    "15s",
]


def extract_tradingview_snapshot_id(url_or_id: str) -> str:
    """Extracts the exact case-sensitive 6-16 char snapshot ID from any TradingView URL."""
    if not url_or_id:
        return ""
    cleaned = str(url_or_id).strip().strip("\"'<>()[].,;")
    if not cleaned:
        return ""

    if re.match(r"^[a-zA-Z0-9]{6,16}$", cleaned):
        return cleaned

    share_match = re.search(
        r"(?:https?://)?(?:[a-z0-9-]+\.)?tradingview\.com/x/([a-zA-Z0-9]{6,16})(?:[/?#]|$)",
        cleaned,
        re.IGNORECASE,
    )
    if share_match:
        return share_match.group(1)

    chart_snap_match = re.search(
        r"(?:https?://)?(?:[a-z0-9-]+\.)?tradingview\.com/chart/[^/?#]+/snapshot/([a-zA-Z0-9]{6,16})(?:[/?#]|$)",
        cleaned,
        re.IGNORECASE,
    )
    if chart_snap_match:
        return chart_snap_match.group(1)

    s3_match = re.search(
        r"s3\.tradingview\.com/snapshots/[a-zA-Z0-9]/([a-zA-Z0-9]{6,16})\.(?:png|jpg|jpeg|webp)",
        cleaned,
        re.IGNORECASE,
    )
    if s3_match:
        return s3_match.group(1)

    return ""


def resolve_tradingview_image_url(url_or_id: str) -> str:
    """Converts any regional or standard TradingView snapshot link into its direct S3 PNG image URL."""
    if not url_or_id:
        return ""
    cleaned = str(url_or_id).strip().strip("\"'<>()[].,;")
    if not cleaned:
        return ""

    snap_id = extract_tradingview_snapshot_id(cleaned)
    if snap_id:
        return f"https://s3.tradingview.com/snapshots/{snap_id[0].lower()}/{snap_id}.png"

    if re.match(r"^https?://.+\.(?:png|jpg|jpeg|webp|gif)(?:[?#].*)?$", cleaned, re.IGNORECASE):
        return cleaned

    return ""


def extract_text_from_file(filename: str, content_bytes: bytes) -> str:
    """Extracts plain text and embedded TradingView hyperlinks from DOCX, XLSX, CSV, PDF, JSON, TXT."""
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()

    if ext in {"txt", "json"}:
        return content_bytes.decode("utf-8", errors="ignore")

    if ext == "csv":
        decoded = content_bytes.decode("utf-8", errors="ignore")
        reader = csv.reader(io.StringIO(decoded))
        return "\n".join([" | ".join(row) for row in reader if any(row)])

    if ext in {"docx", "xlsx", "xls"}:
        parts: List[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(content_bytes)) as zf:
                for member in zf.namelist():
                    if member.endswith(".xml") or member.endswith(".rels"):
                        xml_data = zf.read(member).decode("utf-8", errors="ignore")
                        for target in re.findall(r'Target="([^"]+)"', xml_data):
                            parts.append(target)
                        for instr in re.findall(r"HYPERLINK\s+&quot;([^&]+)&quot;", xml_data):
                            parts.append(instr)
                        stripped = re.sub(r"<[^>]+>", " ", xml_data)
                        stripped = re.sub(r"\s+", " ", stripped).strip()
                        if stripped:
                            parts.append(stripped)
        except Exception:
            parts.append(content_bytes.decode("utf-8", errors="ignore"))
        return "\n".join(parts)

    if ext == "pdf":
        raw_str = content_bytes.decode("latin-1", errors="ignore")
        urls = re.findall(
            r"https?://(?:(?:[a-z0-9-]+\.)?tradingview\.com/x/[a-zA-Z0-9]{6,16}(?:/[^\s)\"']*)?|s3\.tradingview\.com/snapshots/[a-zA-Z0-9]/[a-zA-Z0-9]{6,16}\.(?:png|jpg|jpeg|webp))",
            raw_str,
            re.IGNORECASE,
        )
        printable = re.sub(r"[^\x20-\x7E\r\n]+", " ", raw_str)
        return "\n".join(urls) + "\n" + printable

    return content_bytes.decode("utf-8", errors="ignore")


def parse_trade_text(
    raw_text: str,
    starting_capital: float = 0.0,
    risk_percent: float = 1.0,
    account_id: str = "acc_primary",
) -> List[Dict[str, Any]]:
    """Parses raw journal logs or JSON payloads into normalized trade records."""
    trimmed = (raw_text or "").strip()
    if not trimmed:
        return []

    if trimmed.startswith("[") or trimmed.startswith("{"):
        try:
            data = json.loads(trimmed)
            items = data if isinstance(data, list) else data.get("trades", [])
            parsed_json: List[Dict[str, Any]] = []
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                rr_val = float(item.get("rr", 1.0))
                b_url = str(item.get("beforeUrl") or item.get("beforeImage") or "")
                a_url = str(item.get("afterUrl") or item.get("afterImage") or "")
                b_img = resolve_tradingview_image_url(b_url)
                a_img = resolve_tradingview_image_url(a_url)
                parsed_json.append(
                    {
                        "id": str(item.get("id") or f"srv_imp_{int(time.time() * 1000)}_{idx}"),
                        "accountId": str(item.get("accountId") or account_id),
                        "date": str(item.get("date") or datetime.date.today().isoformat()),
                        "time": str(item.get("time") or "09:30 AM"),
                        "marketClass": str(item.get("marketClass") or "Forex / CFD / Futures"),
                        "region": str(item.get("region") or "CME / Index Futures"),
                        "pair": str(item.get("pair") or "NAS100").upper(),
                        "direction": "SHORT" if str(item.get("direction", "")).upper() == "SHORT" else "LONG",
                        "session": str(item.get("session") or "NY AM"),
                        "outcome": str(item.get("outcome") or ("WIN" if rr_val >= 0 else "LOSS")),
                        "rr": rr_val,
                        "pnl": float(item.get("pnl", 0.0)),
                        "setupTags": item.get("setupTags") or ["CISD", "FVG"],
                        "notes": str(item.get("notes") or ""),
                        "beforeUrl": b_url,
                        "beforeImage": b_img,
                        "afterUrl": a_url,
                        "afterImage": a_img,
                        "images": [u for u in [b_img, a_img] if u],
                    }
                )
            return parsed_json
        except Exception:
            pass

    lines = [line.strip() for line in trimmed.splitlines() if line.strip()]
    chunks: List[str] = []
    buffer: List[str] = []

    for line in lines:
        if re.search(r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})", line) and buffer:
            chunks.append(" | ".join(buffer))
            buffer = [line]
        else:
            buffer.append(line)
    if buffer:
        chunks.append(" | ".join(buffer))

    results: List[Dict[str, Any]] = []
    today_iso = datetime.date.today().isoformat()

    for idx, block in enumerate(chunks):
        iso_m = re.search(r"(\d{4}-\d{2}-\d{2})", block)
        slash_m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", block)
        date_iso = today_iso
        if iso_m:
            date_iso = iso_m.group(1)
        elif slash_m:
            date_iso = f"{slash_m.group(3)}-{slash_m.group(1).zfill(2)}-{slash_m.group(2).zfill(2)}"

        pair_m = re.search(
            r"\b(NAS100|NQ|XAUUSD|GOLD|EURUSD|GBPUSD|USDJPY|GBPJPY|US30|SPX500|ES|BTCUSDT|BTC|ETHUSDT|ETH|SOLUSDT|NVDA|AAPL|TSLA|BBCA)\b",
            block,
            re.IGNORECASE,
        )
        pair = pair_m.group(1).upper() if pair_m else "NAS100"

        direction = "SHORT" if re.search(r"\b(SHORT|SELL)\b", block, re.IGNORECASE) else "LONG"

        session = "NY AM"
        if re.search(r"\bASIA\b", block, re.IGNORECASE):
            session = "Asia"
        elif re.search(r"\bLONDON\b", block, re.IGNORECASE):
            session = "London"
        elif re.search(r"\bNY\s*PM\b", block, re.IGNORECASE):
            session = "NY PM"

        rr_m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*R\b", block, re.IGNORECASE)
        rr = float(rr_m.group(1)) if rr_m else 2.0
        if re.search(r"\bLOSS\b", block, re.IGNORECASE) and rr > 0:
            rr = -abs(rr)

        outcome = "WIN" if rr > 0 else ("LOSS" if rr < 0 else "BE")
        pnl = round(rr * (starting_capital * (risk_percent / 100.0)), 2) if starting_capital > 0 else 0.0

        tv_links = list(
            dict.fromkeys(
                re.findall(
                    r"https?://(?:(?:[a-z0-9-]+\.)?tradingview\.com/x/[a-zA-Z0-9]{6,16}(?:/[^\s)\"']*)?|s3\.tradingview\.com/snapshots/[a-zA-Z0-9]/[a-zA-Z0-9]{6,16}\.(?:png|jpg|jpeg|webp))",
                    block,
                    re.IGNORECASE,
                )
            )
        )
        before_url = tv_links[0] if len(tv_links) >= 1 else ""
        after_url = tv_links[1] if len(tv_links) >= 2 else ""
        before_img = resolve_tradingview_image_url(before_url)
        after_img = resolve_tradingview_image_url(after_url)

        tags = [
            tag
            for tag in KNOWN_CONFLUENCES
            if re.search(rf"\b{re.escape(tag)}\b", block, re.IGNORECASE)
        ]

        results.append(
            {
                "id": f"srv_imp_{int(time.time() * 1000)}_{idx}",
                "accountId": account_id,
                "date": date_iso,
                "time": "09:30 AM",
                "marketClass": "Forex / CFD / Futures",
                "region": "CME / Index Futures",
                "pair": pair,
                "direction": direction,
                "session": session,
                "outcome": outcome,
                "rr": rr,
                "pnl": pnl,
                "setupTags": tags or ["CISD", "FVG"],
                "notes": block[:280],
                "beforeUrl": before_url,
                "beforeImage": before_img,
                "afterUrl": after_url,
                "afterImage": after_img,
                "images": [u for u in [before_img, after_img] if u],
            }
        )

    return results


def compute_portfolio_metrics(
    trades: List[Dict[str, Any]],
    starting_capital: float = 0.0,
    risk_percent: float = 1.0,
    growth_target: float = 1000.0,
    max_drawdown_guard: float = 10.0,
) -> Dict[str, Any]:
    """Computes complete portfolio analytics starting from initial capital."""
    sorted_trades = sorted(
        trades,
        key=lambda t: f"{t.get('date', '')} {t.get('time', '')}",
    )

    balance = float(starting_capital)
    peak = float(starting_capital)
    max_dd_pct = 0.0

    wins = 0
    losses = 0
    total_r = 0.0
    gross_win_r = 0.0
    gross_loss_r = 0.0
    net_pnl = 0.0

    daily_pnl: Dict[str, float] = {}
    equity_curve: List[Dict[str, Any]] = [
        {"label": "Start", "balance": round(balance, 2), "ddPct": 0.0, "pnl": 0.0, "rr": 0.0}
    ]

    for tr in sorted_trades:
        rr = float(tr.get("rr", 0.0))
        if tr.get("pnl") is not None:
            pnl = float(tr.get("pnl", 0.0))
        else:
            pnl = rr * (starting_capital * (risk_percent / 100.0)) if starting_capital > 0 else 0.0

        total_r += rr
        net_pnl += pnl

        if tr.get("outcome") == "WIN" or rr > 0:
            wins += 1
            gross_win_r += abs(rr)
        elif tr.get("outcome") == "LOSS" or rr < 0:
            losses += 1
            gross_loss_r += abs(rr)

        balance += pnl
        if balance > peak:
            peak = balance

        dd_pct = ((peak - balance) / peak) * 100.0 if peak > 0 and balance < peak else 0.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

        d_key = str(tr.get("date", ""))
        daily_pnl[d_key] = daily_pnl.get(d_key, 0.0) + pnl

        equity_curve.append(
            {
                "label": f"{tr.get('pair', 'PAIR')} ({d_key[5:]})",
                "balance": round(balance, 2),
                "ddPct": round(dd_pct, 2),
                "pnl": round(pnl, 2),
                "rr": rr,
            }
        )

    total_trades = len(sorted_trades)
    win_rate = (wins / total_trades) * 100.0 if total_trades > 0 else 0.0
    profit_factor = (gross_win_r / gross_loss_r) if gross_loss_r > 0 else gross_win_r
    expectancy = (total_r / total_trades) if total_trades > 0 else 0.0
    return_pct = (net_pnl / starting_capital) * 100.0 if starting_capital > 0 else 0.0

    pos_days = [v for v in daily_pnl.values() if v > 0]
    total_pos = sum(pos_days)
    best_day = max(pos_days) if pos_days else 0.0
    consistency = 0.0
    if total_pos > 0:
        consistency = 100.0 if len(pos_days) == 1 else max(0.0, min(100.0, (1.0 - best_day / total_pos) * 100.0))

    goal_pct = max(0.0, min(100.0, (net_pnl / growth_target) * 100.0)) if growth_target > 0 else 0.0
    dd_guard_pct = max(0.0, min(100.0, (max_dd_pct / max_drawdown_guard) * 100.0)) if max_drawdown_guard > 0 else 0.0

    return {
        "startingCapital": round(starting_capital, 2),
        "currentBalance": round(balance, 2),
        "netPnl": round(net_pnl, 2),
        "returnPct": round(return_pct, 2),
        "totalTrades": total_trades,
        "wins": wins,
        "losses": losses,
        "winRate": round(win_rate, 2),
        "totalR": round(total_r, 2),
        "profitFactor": round(profit_factor, 2),
        "expectancy": round(expectancy, 2),
        "maxDrawdownPct": round(max_dd_pct, 2),
        "consistencyScore": round(consistency, 2),
        "goalProgressPct": round(goal_pct, 2),
        "ddGuardUsagePct": round(dd_guard_pct, 2),
        "equityCurve": equity_curve,
    }
