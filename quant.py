"""
D Capital Traders (DCT) — Quantitative Analytics & Multi-Format Trade Parser
Extracts structured trade records and TradingView /x/ snapshot links from DOCX, XLSX,
CSV, PDF, TXT, and JSON documents, and computes equity & drawdown curves.
"""

from __future__ import annotations

import io
import json
import re
import time
import zipfile
from typing import Any, Dict, List


SETUP_CONFLUENCES = [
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
    "TAKE LIQUIDTY",
    "Market",
    "Buy Limit",
    "Sell Limit",
    "90M.c",
    "Micro.c",
]


def extract_tradingview_snap_id(url: str) -> str:
    """Extracts the 7-12 char snapshot ID from any TradingView /x/, /i/, or S3 URL."""
    if not url:
        return ""
    cleaned = url.strip().strip("'\"()<>.,;")
    tv_match = re.search(
        r"tradingview\.com/(?:x|i|chart/[^/]+/snapshot)/([a-zA-Z0-9]{7,12})",
        cleaned,
        re.IGNORECASE,
    )
    if tv_match:
        return tv_match.group(1)

    s3_match = re.search(
        r"s3\.tradingview\.com/snapshots/[a-zA-Z0-9]/([a-zA-Z0-9]{7,12})(?:\.png|\.jpg|\.webp)?",
        cleaned,
        re.IGNORECASE,
    )
    if s3_match:
        return s3_match.group(1)

    if re.fullmatch(r"[a-zA-Z0-9]{7,12}", cleaned):
        return cleaned
    return ""


def normalize_tradingview_original_url(url: str) -> str:
    """Normalizes any TradingView snapshot URL or ID to https://www.tradingview.com/x/<id>/."""
    if not url:
        return ""
    cleaned = url.strip().strip("'\"()<>.,;")
    snap_id = extract_tradingview_snap_id(cleaned)
    if snap_id:
        return f"https://www.tradingview.com/x/{snap_id}/"
    if re.match(r"^https?://", cleaned, re.IGNORECASE):
        return cleaned
    if re.match(r"^www\.", cleaned, re.IGNORECASE):
        return f"https://{cleaned}"
    return ""


def resolve_tradingview_image_url(url: str) -> str:
    """Converts a TradingView /x/ snapshot link into its direct S3 PNG image URL."""
    if not url:
        return ""
    cleaned = url.strip().strip("'\"()<>.,;")
    snap_id = extract_tradingview_snap_id(cleaned)
    if snap_id:
        return f"https://s3.tradingview.com/snapshots/{snap_id[0].lower()}/{snap_id}.png"
    if re.match(r"^https?://", cleaned, re.IGNORECASE):
        return cleaned
    return ""


def extract_text_from_docx_bytes(raw_bytes: bytes) -> str:
    """Extracts paragraph text and hyperlink targets from a .docx archive."""
    parts: List[str] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        if "word/document.xml" in zf.namelist():
            doc_xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
            plain = re.sub(r"<w:p[^>]*>", "\n", doc_xml)
            plain = re.sub(r"<[^>]+>", " ", plain)
            parts.append(plain)
        if "word/_rels/document.xml.rels" in zf.namelist():
            rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8", errors="ignore")
            links = re.findall(r'https?://[^\s"\'<>]+', rels_xml)
            if links:
                parts.append("\n".join(links))
    return "\n".join(parts)


def extract_text_from_xlsx_bytes(raw_bytes: bytes) -> str:
    """Extracts cell strings and hyperlink targets from an .xlsx archive."""
    parts: List[str] = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        for name in zf.namelist():
            if name.endswith(".xml") or name.endswith(".rels"):
                content = zf.read(name).decode("utf-8", errors="ignore")
                parts.append(re.sub(r"<[^>]+>", " ", content))
    return "\n".join(parts)


def parse_journal_text_blocks(
    raw_text: str,
    starting_capital: float = 0.0,
    risk_percent: float = 1.0,
) -> List[Dict[str, Any]]:
    """Parses structured trade logs and TradingView URLs from raw text or JSON."""
    clean = raw_text.replace("\r", "\n").strip()
    if not clean:
        return []

    try:
        parsed_json = json.loads(clean)
        records = parsed_json if isinstance(parsed_json, list) else parsed_json.get("trades", [])
        if isinstance(records, list) and records:
            normalized: List[Dict[str, Any]] = []
            for idx, item in enumerate(records):
                before_url = normalize_tradingview_original_url(str(item.get("beforeUrl", "")))
                after_url = normalize_tradingview_original_url(str(item.get("afterUrl", "")))
                before_img = resolve_tradingview_image_url(before_url)
                after_img = resolve_tradingview_image_url(after_url)
                normalized.append(
                    {
                        "id": f"imp_{int(time.time() * 1000)}_{idx}",
                        "marketClass": item.get("marketClass", "Forex / CFD / Futures"),
                        "region": item.get("region", "CME / Index Futures"),
                        "pair": str(item.get("pair", "NAS100")).upper(),
                        "date": str(item.get("date", "2026-12-10")),
                        "time": str(item.get("time", "09:30")),
                        "direction": str(item.get("direction", "LONG")).upper(),
                        "session": item.get("session", "NY AM"),
                        "outcome": str(item.get("outcome", "WIN")).upper(),
                        "rr": float(item.get("rr", 2.0)),
                        "pnl": float(item.get("pnl", 0.0)),
                        "setupTags": item.get("setupTags", ["CISD", "FVG"]),
                        "beforeUrl": before_url,
                        "beforeImage": before_img,
                        "afterUrl": after_url,
                        "afterImage": after_img,
                        "images": [u for u in (before_img, after_img) if u],
                        "notes": str(item.get("notes", "")),
                    }
                )
            return normalized
    except Exception:
        pass

    blocks = [b.strip() for b in re.split(r"\n{2,}", clean) if len(b.strip()) > 4]
    risk_amount = starting_capital * (risk_percent / 100.0)
    results: List[Dict[str, Any]] = []

    for idx, block in enumerate(blocks):
        pair_m = re.search(
            r"\b(NAS100|XAUUSD|EURUSD|GBPUSD|US30|SPX500|USDJPY|GBPJPY|BTCUSDT|ETHUSDT|SOLUSDT|NVDA|AAPL|TSLA)\b",
            block,
            re.IGNORECASE,
        )
        date_m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", block)
        time_m = re.search(r"\b([01]?\d|2[0-3]):[0-5]\d\b", block)
        rr_m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*R\b", block, re.IGNORECASE)
        is_loss = bool(re.search(r"\b(LOSS|SL|STOP LOSS)\b", block, re.IGNORECASE))
        is_short = bool(re.search(r"\b(SHORT|SELL)\b", block, re.IGNORECASE))

        raw_tv_matches = re.findall(
            r"(?:https?://)?(?:[a-z0-9-]+\.)?tradingview\.com/(?:x|i)/[a-zA-Z0-9]{7,12}/?(?:\?[^\s\"'<>)]*)?",
            block,
            re.IGNORECASE,
        )
        tv_links = list(
            dict.fromkeys(
                norm for norm in (normalize_tradingview_original_url(u) for u in raw_tv_matches) if norm
            )
        )

        rr_val = float(rr_m.group(1)) if rr_m else (-1.0 if is_loss else 2.0)
        outcome = "LOSS" if (rr_val < 0 or is_loss) else ("BE" if rr_val == 0 else "WIN")
        tags = [
            tag
            for tag in SETUP_CONFLUENCES
            if re.search(rf"\b{re.escape(tag)}\b", block, re.IGNORECASE)
        ]

        session = "NY AM"
        if re.search(r"\blondon\b", block, re.IGNORECASE):
            session = "London"
        elif re.search(r"\basia\b", block, re.IGNORECASE):
            session = "Asia"
        elif re.search(r"\bny pm\b", block, re.IGNORECASE):
            session = "NY PM"

        before_url = tv_links[0] if len(tv_links) >= 1 else ""
        after_url = tv_links[1] if len(tv_links) >= 2 else before_url
        before_img = resolve_tradingview_image_url(before_url)
        after_img = resolve_tradingview_image_url(after_url)

        results.append(
            {
                "id": f"imp_{int(time.time() * 1000)}_{idx}",
                "marketClass": "Forex / CFD / Futures",
                "region": "CME / Index Futures",
                "pair": pair_m.group(1).upper() if pair_m else "NAS100",
                "date": date_m.group(1) if date_m else "2026-12-10",
                "time": time_m.group(0) if time_m else "09:30",
                "direction": "SHORT" if is_short else "LONG",
                "session": session,
                "outcome": outcome,
                "rr": rr_val,
                "pnl": round(risk_amount * rr_val, 2),
                "setupTags": tags or ["CISD", "FVG"],
                "beforeUrl": before_url,
                "beforeImage": before_img,
                "afterUrl": after_url,
                "afterImage": after_img,
                "images": [u for u in (before_img, after_img) if u],
                "notes": block[:320],
            }
        )

    return results


def parse_uploaded_journal_bytes(
    raw_bytes: bytes,
    filename: str,
    starting_capital: float = 0.0,
    risk_percent: float = 1.0,
) -> List[Dict[str, Any]]:
    """Dispatches file bytes to the appropriate parser based on extension."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "txt"
    if ext == "docx":
        text = extract_text_from_docx_bytes(raw_bytes)
    elif ext in ("xlsx", "xls"):
        text = extract_text_from_xlsx_bytes(raw_bytes)
    else:
        text = raw_bytes.decode("utf-8", errors="ignore")
    return parse_journal_text_blocks(
        raw_text=text,
        starting_capital=starting_capital,
        risk_percent=risk_percent,
    )


def compute_portfolio_analytics(
    trades: List[Dict[str, Any]],
    starting_capital: float = 0.0,
) -> Dict[str, Any]:
    """Computes win rate, profit factor, expectancy, equity curve, and max drawdown."""
    sorted_trades = sorted(
        trades,
        key=lambda t: f"{t.get('date', '')} {t.get('time', '')}",
    )
    total = len(sorted_trades)
    wins = [t for t in sorted_trades if t.get("outcome") == "WIN"]
    losses = [t for t in sorted_trades if t.get("outcome") == "LOSS"]

    gross_profit_r = sum(max(0.0, float(t.get("rr", 0.0))) for t in wins)
    gross_loss_r = sum(abs(float(t.get("rr", 0.0))) for t in losses)
    total_net_r = sum(float(t.get("rr", 0.0)) for t in sorted_trades)
    net_pnl = sum(float(t.get("pnl", 0.0)) for t in sorted_trades)

    win_rate = (len(wins) / total * 100.0) if total > 0 else 0.0
    profit_factor = (
        gross_profit_r / gross_loss_r
        if gross_loss_r > 0
        else (9.99 if gross_profit_r > 0 else 0.0)
    )
    expectancy_r = (total_net_r / total) if total > 0 else 0.0

    running = starting_capital
    peak = running
    max_dd_pct = 0.0
    equity_curve = [{"label": "Start", "balance": running, "ddPct": 0.0}]

    for t in sorted_trades:
        running += float(t.get("pnl", 0.0))
        if running > peak:
            peak = running
        dd_pct = ((peak - running) / peak * 100.0) if peak > 0 else 0.0
        max_dd_pct = max(max_dd_pct, dd_pct)
        equity_curve.append(
            {
                "label": str(t.get("date", ""))[5:],
                "balance": round(running, 2),
                "ddPct": round(dd_pct, 2),
            }
        )

    return {
        "totalTrades": total,
        "winCount": len(wins),
        "lossCount": len(losses),
        "winRate": round(win_rate, 2),
        "totalNetR": round(total_net_r, 2),
        "profitFactor": round(profit_factor, 2),
        "expectancyR": round(expectancy_r, 2),
        "netPnl": round(net_pnl, 2),
        "currentBalance": round(running, 2),
        "maxDrawdownPct": round(max_dd_pct, 2),
        "equityCurve": equity_curve,
    }
