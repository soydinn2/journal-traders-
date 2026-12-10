"""
D Capital Traders (DCT) — Quantitative Analytics & Multi-Format Trade Parser
Handles:
  - Equity curve, drawdown profile, profit factor, expectancy & consistency calculations
  - TradingView snapshot URL resolution (/x/ID, /snapshot/ID, S3 PNGs across subdomains)
  - DOCX, XLSX, CSV, TXT, and JSON trade extraction
"""

from __future__ import annotations

import io
import json
import re
import time
import zipfile
from datetime import datetime
from typing import Any, Dict, List

TV_LINK_PATTERN = re.compile(
    r"https?://(?:[a-z0-9-]+\.)?tradingview\.com/(?:x|snapshot|snapshots/[a-zA-Z0-9])/([a-zA-Z0-9]{6,14})/?(?:\?[^\s\"'<>]*)?",
    re.IGNORECASE,
)

SETUP_CONFLUENCES = [
    "IRL ERL", "ERL IRL", "LIQUIDITY TO LIQUIDITY",
    "PDH", "PDL", "PWH", "PWL", "PMH", "PML", "OLHC", "OHLC",
    "3M", "1M", "1W", "1D", "6h", "4h", "1h", "30m", "15m", "10m", "5m", "3m", "1m", "30s", "15s",
    "CISD", "FVG", "IFVG", "BB", "OB", "RDRB", "TPD", "PSP", "SMT",
    "Daily.C", "Monthly.C", "TAKE LIQUIDTY", "Market", "Buy Limit", "Sell Limit",
    "90M.c", "Micro.c",
]


def resolve_tradingview_image_url(url_or_id: str) -> str:
    """Convert any TradingView snapshot URL or ID into its canonical S3 PNG URL."""
    cleaned = str(url_or_id or "").strip()
    if not cleaned:
        return ""

    match = TV_LINK_PATTERN.search(cleaned)
    if match:
        snap_id = match.group(1)
        return f"https://s3.tradingview.com/snapshots/{snap_id[0].lower()}/{snap_id}.png"

    if re.fullmatch(r"[a-zA-Z0-9]{7,12}", cleaned):
        return f"https://s3.tradingview.com/snapshots/{cleaned[0].lower()}/{cleaned}.png"

    if cleaned.startswith(("http://", "https://", "data:image/")):
        return cleaned

    return ""


def normalize_tradingview_page_url(url_or_id: str) -> str:
    """Normalize any TradingView snapshot link into https://www.tradingview.com/x/{id}/."""
    cleaned = str(url_or_id or "").strip()
    if not cleaned:
        return ""

    match = TV_LINK_PATTERN.search(cleaned)
    if match:
        return f"https://www.tradingview.com/x/{match.group(1)}/"

    if re.fullmatch(r"[a-zA-Z0-9]{7,12}", cleaned):
        return f"https://www.tradingview.com/x/{cleaned}/"

    return cleaned


def normalize_trade_record(
    raw: Dict[str, Any],
    default_account_id: str = "acc_primary",
) -> Dict[str, Any]:
    outcome = str(raw.get("outcome", "WIN")).upper()
    if outcome not in ("WIN", "LOSS", "BE"):
        outcome = "WIN"

    rr = float(raw.get("rr", 0.0) or 0.0)
    if outcome == "LOSS" and rr > 0:
        rr = -abs(rr)
    elif outcome == "BE":
        rr = 0.0

    before_page = normalize_tradingview_page_url(str(raw.get("beforeUrl", "")))
    after_page = normalize_tradingview_page_url(str(raw.get("afterUrl", "")))
    before_img = resolve_tradingview_image_url(before_page)
    after_img = resolve_tradingview_image_url(after_page)

    existing_imgs = [
        resolve_tradingview_image_url(str(u))
        for u in (raw.get("images") or [])
        if resolve_tradingview_image_url(str(u))
    ]
    merged_imgs: List[str] = []
    for img in [after_img, before_img, *existing_imgs]:
        if img and img not in merged_imgs:
            merged_imgs.append(img)

    direction = "SHORT" if str(raw.get("direction", "LONG")).upper() == "SHORT" else "LONG"
    session = str(raw.get("session", "NY AM"))
    if session not in ("Asia", "London", "NY AM", "NY PM"):
        session = "NY AM"

    return {
        "id": str(raw.get("id") or f"trd_{int(time.time() * 1000)}"),
        "accountId": str(raw.get("accountId") or default_account_id),
        "marketClass": str(raw.get("marketClass") or "Forex / CFD / Futures"),
        "region": str(raw.get("region") or "CME / Index Futures"),
        "pair": str(raw.get("pair") or "NAS100").upper(),
        "date": str(raw.get("date") or datetime.utcnow().strftime("%Y-%m-%d")),
        "time": str(raw.get("time") or "09:30 AM"),
        "direction": direction,
        "session": session,
        "outcome": outcome,
        "rr": round(rr, 2),
        "fee": max(0.0, float(raw.get("fee", 0.0) or 0.0)),
        "netPnl": round(float(raw.get("netPnl", 0.0) or 0.0), 2),
        "setupTags": [str(t) for t in (raw.get("setupTags") or [])],
        "beforeUrl": before_page,
        "afterUrl": after_page,
        "images": merged_imgs,
        "notes": str(raw.get("notes") or ""),
    }


def compute_quantitative_metrics(
    trades_list: List[Dict[str, Any]],
    starting_capital: float = 0.0,
) -> Dict[str, Any]:
    sorted_trades = sorted(
        trades_list,
        key=lambda t: f"{t.get('date', '')}{t.get('time', '')}",
    )

    equity = float(starting_capital or 0.0)
    peak = equity
    max_drawdown_pct = 0.0

    wins = 0
    losses = 0
    gross_win_r = 0.0
    gross_loss_r = 0.0
    total_net_r = 0.0
    total_net_pnl = 0.0

    equity_series = [{"label": "Start", "value": round(equity, 2)}]
    drawdown_series = [{"label": "Start", "value": 0.0}]
    daily_pos_map: Dict[str, float] = {}

    for idx, t in enumerate(sorted_trades):
        pnl = float(t.get("netPnl", 0.0) or 0.0)
        r_val = float(t.get("rr", 0.0) or 0.0)
        outcome = str(t.get("outcome", "WIN")).upper()

        equity += pnl
        total_net_pnl += pnl
        total_net_r += r_val

        if outcome == "WIN":
            wins += 1
            gross_win_r += max(0.0, r_val)
        elif outcome == "LOSS":
            losses += 1
            gross_loss_r += abs(r_val)

        if pnl > 0:
            d_key = str(t.get("date", ""))
            daily_pos_map[d_key] = daily_pos_map.get(d_key, 0.0) + pnl

        if equity > peak:
            peak = equity
        dd_pct = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
        if dd_pct > max_drawdown_pct:
            max_drawdown_pct = dd_pct

        equity_series.append({"label": f"#{idx + 1}", "value": round(equity, 2)})
        drawdown_series.append({"label": f"#{idx + 1}", "value": round(-dd_pct, 2)})

    total_trades = len(sorted_trades)
    win_rate = (wins / total_trades) * 100.0 if total_trades > 0 else 0.0
    profit_factor = (
        gross_win_r / gross_loss_r
        if gross_loss_r > 0
        else (9.99 if gross_win_r > 0 else 0.0)
    )
    expectancy = total_net_r / total_trades if total_trades > 0 else 0.0

    consistency = 0.0
    if daily_pos_map:
        pos_days = list(daily_pos_map.values())
        sum_pos = sum(pos_days)
        max_day = max(pos_days)
        if sum_pos > 0:
            bonus = 25.0 if len(pos_days) > 1 else 0.0
            consistency = max(0.0, min(100.0, 100.0 - (max_day / sum_pos) * 100.0 + bonus))

    return {
        "currentEquity": round(equity, 2),
        "totalNetPnl": round(total_net_pnl, 2),
        "returnPct": round((total_net_pnl / starting_capital) * 100.0, 2) if starting_capital > 0 else 0.0,
        "wins": wins,
        "losses": losses,
        "totalTrades": total_trades,
        "winRate": round(win_rate, 2),
        "totalNetR": round(total_net_r, 2),
        "profitFactor": round(profit_factor, 2),
        "expectancy": round(expectancy, 2),
        "maxDrawdownPct": round(max_drawdown_pct, 2),
        "consistency": round(consistency, 2),
        "equitySeries": equity_series,
        "drawdownSeries": drawdown_series,
    }


def parse_multi_format_bytes(filename: str, content: bytes) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"
    if ext in ("json", "txt", "csv"):
        return content.decode("utf-8", errors="ignore")

    if ext in ("docx", "xlsx", "xls"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                parts: List[str] = []
                for name in zf.namelist():
                    if name.endswith((".xml", ".rels")):
                        raw_xml = zf.read(name).decode("utf-8", errors="ignore")
                        parts.append(re.sub(r"<[^>]+>", " ", raw_xml))
                        for link in re.findall(r"https?://[^\s\"'<>]+", raw_xml):
                            parts.append(link)
                return "\n".join(parts)
        except Exception:
            return content.decode("utf-8", errors="ignore")

    return content.decode("utf-8", errors="ignore")


def parse_raw_journal_text(
    raw_text: str,
    default_account_id: str = "acc_primary",
    starting_capital: float = 0.0,
    risk_percent: float = 1.0,
) -> List[Dict[str, Any]]:
    text = str(raw_text or "").strip()
    if not text:
        return []

    if text.startswith(("{", "[")):
        try:
            parsed = json.loads(text)
            items = parsed if isinstance(parsed, list) else parsed.get("trades", [])
            return [normalize_trade_record({**it, "accountId": default_account_id}, default_account_id) for it in items]
        except Exception:
            pass

    all_tv_links = [f"https://www.tradingview.com/x/{m.group(1)}/" for m in TV_LINK_PATTERN.finditer(text)]
    blocks = [
        b.strip()
        for b in re.split(r"(?=\b20\d{2}[-/]\d{1,2}[-/]\d{1,2}\b|\b\d{1,2}[-/]\d{1,2}[-/]20\d{2}\b)", text)
        if len(b.strip()) > 4
    ]
    chunks = blocks if blocks else [text]

    results: List[Dict[str, Any]] = []
    risk_amount = float(starting_capital or 0.0) * (float(risk_percent or 1.0) / 100.0)

    for idx, chunk in enumerate(chunks):
        pair_m = re.search(
            r"\b(NAS100|XAUUSD|EURUSD|GBPUSD|US30|SPX500|USDJPY|GBPJPY|BTCUSDT|ETHUSDT|SOLUSDT|NVDA|AAPL|TSLA)\b",
            chunk,
            re.IGNORECASE,
        )
        date_m = re.search(r"\b(20\d{2}[-/]\d{1,2}[-/]\d{1,2})\b", chunk)
        rr_m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*R\b", chunk, re.IGNORECASE)
        is_loss = bool(re.search(r"\b(loss|sl|stop\s*loss|lose)\b", chunk, re.IGNORECASE))
        is_short = bool(re.search(r"\b(short|sell)\b", chunk, re.IGNORECASE))
        sess_m = re.search(r"\b(Asia|London|NY\s*AM|NY\s*PM)\b", chunk, re.IGNORECASE)
        chunk_links = [f"https://www.tradingview.com/x/{m.group(1)}/" for m in TV_LINK_PATTERN.finditer(chunk)]

        tags = [
            tag
            for tag in SETUP_CONFLUENCES
            if re.search(rf"\b{re.escape(tag)}\b", chunk, re.IGNORECASE)
        ]

        rr = float(rr_m.group(1)) if rr_m else (-1.0 if is_loss else 2.0)
        outcome = "LOSS" if (is_loss or rr < 0) else ("BE" if rr == 0 else "WIN")
        net_pnl = (
            risk_amount * abs(rr)
            if outcome == "WIN"
            else (-risk_amount * (abs(rr) or 1.0) if outcome == "LOSS" else 0.0)
        )

        before_url = chunk_links[0] if len(chunk_links) >= 1 else (all_tv_links[idx * 2] if len(all_tv_links) > idx * 2 else "")
        after_url = (
            chunk_links[1]
            if len(chunk_links) >= 2
            else (chunk_links[0] if len(chunk_links) == 1 else (all_tv_links[idx * 2 + 1] if len(all_tv_links) > idx * 2 + 1 else ""))
        )

        results.append(
            normalize_trade_record(
                {
                    "id": f"imp_{int(time.time() * 1000)}_{idx}",
                    "accountId": default_account_id,
                    "pair": pair_m.group(1).upper() if pair_m else "NAS100",
                    "date": date_m.group(1).replace("/", "-") if date_m else datetime.utcnow().strftime("%Y-%m-%d"),
                    "direction": "SHORT" if is_short else "LONG",
                    "session": sess_m.group(1).upper().replace("NYAM", "NY AM").replace("NYPM", "NY PM") if sess_m else "NY AM",
                    "outcome": outcome,
                    "rr": rr,
                    "netPnl": round(net_pnl, 2),
                    "setupTags": tags,
                    "beforeUrl": before_url,
                    "afterUrl": after_url,
                    "notes": chunk[:500],
                },
                default_account_id=default_account_id,
            )
        )

    return results
