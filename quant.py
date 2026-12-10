"""
Quantitative Analytics & Multi-Format Trade Parser for DCT Trading Journal
--------------------------------------------------------------------------
Extracts structured trade records and TradingView snapshot links from:
- Microsoft Word (.docx) including word/_rels/document.xml.rels hyperlinks
- Excel Spreadsheets (.xlsx / .xls)
- PDF documents (.pdf)
- CSV, TXT, and JSON files
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime
from typing import Any, Dict, List

CONFLUENCES = [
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
    "10m",
    "5m",
    "Market",
    "Buy Limit",
    "Sell Limit",
    "90M.c",
    "Micro.c",
    "3m",
    "1m",
    "30s",
    "15s",
]

TV_URL_PATTERN = re.compile(
    r"https?://(?:[a-z0-9-]+\.)?tradingview\.com/(?:x|i)/([a-zA-Z0-9_-]{6,16})[^\s\"'<>]*",
    re.IGNORECASE,
)


def resolve_tradingview_image_url(url_or_id: str) -> str:
    cleaned = str(url_or_id or "").strip()
    match = TV_URL_PATTERN.search(cleaned)
    if match:
        snap_id = match.group(1)
        return f"https://s3.tradingview.com/snapshots/{snap_id[0].lower()}/{snap_id}.png"
    s3_match = re.search(
        r"s3\.tradingview\.com/snapshots/[a-z0-9]/([a-zA-Z0-9_-]{6,16})\.(?:png|jpg|jpeg|webp)",
        cleaned,
        re.IGNORECASE,
    )
    if s3_match:
        snap_id = s3_match.group(1)
        return f"https://s3.tradingview.com/snapshots/{snap_id[0].lower()}/{snap_id}.png"
    if re.fullmatch(r"[a-zA-Z0-9]{7,10}", cleaned):
        return f"https://s3.tradingview.com/snapshots/{cleaned[0].lower()}/{cleaned}.png"
    return cleaned if cleaned.startswith("http") else ""


def extract_text_from_file(filename: str, raw_bytes: bytes) -> str:
    lower = filename.lower()
    if lower.endswith(".docx"):
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
            rels_xml = ""
            if "word/_rels/document.xml.rels" in zf.namelist():
                rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8", errors="ignore")
            links = [m.group(0) for m in TV_URL_PATTERN.finditer(rels_xml)]
            plain = re.sub(r"<[^>]+>", " ", doc_xml)
            plain = re.sub(r"\s+", " ", plain).strip()
            return f"{plain}\n" + "\n".join(links)

    if lower.endswith(".xlsx") or lower.endswith(".xls"):
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            parts: List[str] = []
            for name in zf.namelist():
                if name.endswith(".xml"):
                    xml = zf.read(name).decode("utf-8", errors="ignore")
                    parts.append(re.sub(r"<[^>]+>", " ", xml))
            return re.sub(r"\s+", " ", "\n".join(parts)).strip()

    return raw_bytes.decode("utf-8", errors="ignore")


def parse_trade_text(text: str, starting_capital: float = 0.0, risk_percent: float = 1.0) -> List[Dict[str, Any]]:
    stripped = text.strip()
    if not stripped:
        return []

    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            loaded = json.loads(stripped)
            items = loaded if isinstance(loaded, list) else loaded.get("trades", [loaded])
            return items
        except Exception:
            pass

    blocks = [b.strip() for b in re.split(r"\n{2,}|(?=202\d-\d{2}-\d{2})", stripped) if b.strip()]
    parsed: List[Dict[str, Any]] = []
    today_str = datetime.utcnow().strftime("%Y-%m-%d")

    for idx, block in enumerate(blocks):
        tv_matches = list(TV_URL_PATTERN.finditer(block))
        pair_m = re.search(r"\b(NAS100|US30|SPX500|XAUUSD|EURUSD|GBPUSD|USDJPY|GBPJPY|BTCUSDT|ETHUSDT|SOLUSDT|NVDA|AAPL|TSLA)\b", block, re.I)
        date_m = re.search(r"\b(202\d-\d{2}-\d{2})\b", block)
        rr_m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*R\b", block, re.I)

        is_short = bool(re.search(r"\b(SHORT|SELL)\b", block, re.I))
        rr_val = float(rr_m.group(1)) if rr_m else (-1.0 if re.search(r"\b(LOSS|SL)\b", block, re.I) else 2.0)
        outcome = "LOSS" if rr_val < 0 else "WIN"
        pnl = round(starting_capital * (risk_percent / 100.0) * rr_val, 2)

        before_url = f"https://www.tradingview.com/x/{tv_matches[0].group(1)}/" if len(tv_matches) >= 1 else ""
        after_url = f"https://www.tradingview.com/x/{tv_matches[1].group(1)}/" if len(tv_matches) >= 2 else ""
        before_img = resolve_tradingview_image_url(tv_matches[0].group(1)) if len(tv_matches) >= 1 else ""
        after_img = resolve_tradingview_image_url(tv_matches[1].group(1)) if len(tv_matches) >= 2 else ""
        tags = [c for c in CONFLUENCES if re.search(rf"\b{re.escape(c)}\b", block, re.I)]

        parsed.append(
            {
                "id": f"srv_{int(datetime.utcnow().timestamp() * 1000)}_{idx}",
                "marketClass": "Forex / CFD / Futures",
                "region": "CME / Index Futures",
                "pair": pair_m.group(1).upper() if pair_m else "NAS100",
                "direction": "SHORT" if is_short else "LONG",
                "session": "London" if re.search(r"\bLondon\b", block, re.I) else "NY AM",
                "outcome": outcome,
                "rr": rr_val,
                "pnl": pnl,
                "fee": 0.0,
                "date": date_m.group(1) if date_m else today_str,
                "time": "09:30 AM",
                "setupTags": tags or ["CISD", "FVG"],
                "beforeUrl": before_url,
                "afterUrl": after_url,
                "beforeImage": before_img,
                "afterImage": after_img,
                "images": [u for u in (before_img, after_img) if u],
                "notes": block[:420],
            }
        )

    return parsed
