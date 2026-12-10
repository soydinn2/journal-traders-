"""
quant.py
Quantitative Analytics, TradingView Snapshot Resolver & Exhaustive Multi-Format Trade Parser
for DCT Performance Summary & Trading Journal.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None  # type: ignore


# Complete ICT / SMC Setup Confluence Matrix synchronized with index.html
SETUP_CONFLUENCE_TAGS = [
    # Bias & Narrative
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
    # Timeframes (including 30m Entry Multi Timeframe)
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
    # Reason & Confirmation Models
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
    "TAKE LIQUIDITY",
    # Order Entry Types
    "Market",
    "Buy Limit",
    "Sell Limit",
]


def resolve_tradingview_image_url(url_or_id: str) -> str:
    """Convert a TradingView /x/ snapshot link into its direct S3 PNG image URL."""
    if not url_or_id:
        return ""
    cleaned = url_or_id.strip().rstrip("/")
    match = re.search(r"tradingview\.com/x/([a-zA-Z0-9]{7,8})", cleaned, re.IGNORECASE)
    if match:
        snap_id = match.group(1)
        return f"https://s3.tradingview.com/snapshots/{snap_id[0].lower()}/{snap_id}.png"
    if re.fullmatch(r"[a-zA-Z0-9]{7,8}", cleaned):
        return f"https://s3.tradingview.com/snapshots/{cleaned[0].lower()}/{cleaned}.png"
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    return ""


def normalize_date_str(raw_date: str) -> Optional[str]:
    """Normalize YYYY-MM-DD, DD/MM/YYYY, or MM/DD/YYYY into ISO YYYY-MM-DD."""
    s = raw_date.strip()
    iso_m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if iso_m:
        y, m, d = int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3))
        if 1 <= m <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{m:02d}-{d:02d}"

    dmy_m = re.fullmatch(r"(?:tgl\s*)?(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})", s, re.IGNORECASE)
    if dmy_m:
        a, b, y = int(dmy_m.group(1)), int(dmy_m.group(2)), int(dmy_m.group(3))
        if y < 100:
            y += 2000
        if y == 2011:
            y = 2022
        if b > 12 and a <= 12:
            m, d = a, b
        else:
            d, m = a, b
        if 1 <= m <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{m:02d}-{d:02d}"
    return None


def normalize_market_class(raw_market: str) -> str:
    """Normalize legacy or custom market names into the 3 standard DCT market classes."""
    val = (raw_market or "Forex / CFD / Futures").strip()
    if val in {"Exchange Market", "Global Stocks", "Stock Market"}:
        return "Stock Market"
    if val == "Crypto":
        return "Crypto"
    return "Forex / CFD / Futures"


def infer_session_from_text(text: str) -> str:
    """Detect ICT killzone session (Asia, London, NY AM, NY PM) from notes."""
    lower = text.lower()
    if "london" in lower or re.search(r"\b[2-7]\s*am\b", lower):
        return "London"
    if "asia" in lower or re.search(r"\b(?:19|20|21|22|23)\s*:\s*\d{2}\b", lower):
        return "Asia"
    if "ny pm" in lower or re.search(r"\b[1-4]\s*pm\b", lower):
        return "NY PM"
    return "NY AM"


def infer_pair_from_text(text: str, default_pair: str = "NAS100") -> str:
    """Detect Forex, Index, Crypto, or Stock ticker symbol from text."""
    known_pairs = [
        "NAS100",
        "XAUUSD",
        "EURUSD",
        "GBPUSD",
        "US30",
        "SPX500",
        "USDJPY",
        "GBPJPY",
        "AUDUSD",
        "USDCAD",
        "NZDUSD",
        "EURGBP",
        "EURJPY",
        "XAGUSD",
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "XRPUSDT",
        "BNBUSDT",
        "DOGEUSDT",
        "ADAUSDT",
        "AVAXUSDT",
        "LINKUSDT",
        "BTCUSD",
        "ETHUSD",
        "NVDA",
        "AAPL",
        "TSLA",
        "MSFT",
        "AMZN",
        "GOOGL",
        "META",
        "AMD",
        "SPY",
        "QQQ",
        "BBCA",
        "BBRI",
        "BMRI",
        "TLKM",
        "ASII",
        "NDX",
        "NQ1!",
        "ES1!",
        "MNQ1!",
        "GC1!",
        "CL1!",
    ]
    upper = text.upper()
    for pair in known_pairs:
        if re.search(rf"\b{re.escape(pair)}\b", upper):
            return pair
    return default_pair


def infer_market_from_pair(pair: str, fallback_market: str = "Forex / CFD / Futures") -> str:
    """Classify symbol into Forex / CFD / Futures, Crypto, or Stock Market."""
    sym = pair.upper().strip()
    crypto_set = {
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT",
        "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "BTCUSD", "ETHUSD",
    }
    stock_set = {
        "NVDA", "AAPL", "TSLA", "MSFT", "AMZN", "GOOGL", "META",
        "AMD", "SPY", "QQQ", "BBCA", "BBRI", "BMRI", "TLKM", "ASII",
    }
    if sym in crypto_set:
        return "Crypto"
    if sym in stock_set:
        return "Stock Market"
    return normalize_market_class(fallback_market)


def extract_money_pnl_from_text(text: str, is_loss: bool = False) -> Optional[float]:
    """Extract explicit profit/loss currency amount (IDR, $, £, €) from text if present."""
    signed_match = re.search(
        r"([+-])\s*(?:Rp\.?|IDR|\$|£|€)\s*(\d+(?:[.,]\d+)?)",
        text,
        re.IGNORECASE,
    )
    if signed_match:
        sign = -1.0 if signed_match.group(1) == "-" else 1.0
        val_str = re.sub(r"\.(?=\d{3}\b)", "", signed_match.group(2)).replace(",", ".")
        try:
            return round(sign * abs(float(val_str)), 2)
        except ValueError:
            pass

    curr_match = re.search(
        r"(?:Rp\.?|IDR|\$|£|€)\s*([+-]?\d+(?:[.,]\d+)?)",
        text,
        re.IGNORECASE,
    )
    if curr_match:
        val_str = re.sub(r"\.(?=\d{3}\b)", "", curr_match.group(1)).replace(",", ".")
        try:
            num = float(val_str)
            return round(-abs(num) if is_loss else num, 2)
        except ValueError:
            pass
    return None


def extract_fee_from_text(text: str) -> float:
    """Extract optional commission or fee amount from trade text."""
    fee_match = re.search(
        r"(?:fee|komisi|commission)\s*[:=]?\s*(?:Rp\.?|IDR|\$|£|€)?\s*(\d+(?:[.,]\d+)?)",
        text,
        re.IGNORECASE,
    )
    if fee_match:
        val_str = re.sub(r"\.(?=\d{3}\b)", "", fee_match.group(1)).replace(",", ".")
        try:
            return round(abs(float(val_str)), 2)
        except ValueError:
            pass
    return 0.0


def extract_setup_tags(text: str) -> List[str]:
    """Match ICT / SMC confluence keywords inside trade notes."""
    found: List[str] = []
    for tag in SETUP_CONFLUENCE_TAGS:
        if re.search(rf"\b{re.escape(tag)}\b", text, re.IGNORECASE):
            normalized_tag = "TAKE LIQUIDTY" if tag.upper() == "TAKE LIQUIDITY" else tag
            if normalized_tag not in found:
                found.append(normalized_tag)
    return found


def parse_rr_and_outcome(text: str) -> Tuple[str, float]:
    """Extract Realized R:R and WIN/LOSS/BE outcome from trade note."""
    lower = text.lower()
    is_loss = bool(re.search(r"-\s*1\s*r?\b|\bloss\b|\bsl\b|kurang lebar", lower))
    is_be = bool(re.search(r"\bbreakeven\b|\bbe\b|\b0r\b", lower))
    rr_match = re.search(r"(?:rr\s*)?1\s*:\s*(\d+(?:\.\d+)?)", lower)

    if is_loss:
        return "LOSS", -1.0
    if is_be:
        return "BE", 0.0
    if rr_match:
        return "WIN", float(rr_match.group(1))
    return "WIN", 2.0


def parse_trade_text(
    raw_text: str,
    default_pair: str = "NAS100",
    account_id: str = "acc_primary",
    account_balance: float = 0.0,
    risk_pct: float = 1.0,
    default_market: str = "Forex / CFD / Futures",
) -> List[Dict[str, Any]]:
    """
    Exhaustively parse 100% of trades from raw journal text (including dense multi-trade
    files across Forex / CFD / Futures, Crypto, and Stock Market).
    """
    if not raw_text or not raw_text.strip():
        return []

    detected_pair = infer_pair_from_text(raw_text[:300], default_pair)
    normalized_default_mkt = normalize_market_class(default_market)

    normalized = raw_text.replace("\r\n", "\n")
    normalized = re.sub(
        r"https?://(?:www\.)?tradingview\.com/x/([a-zA-Z0-9]{2,6})(reversal\s+[^\n]+?)([a-zA-Z0-9]{2,6})(?=\s|$)",
        lambda m: (
            f"\nhttps://www.tradingview.com/x/{m.group(1)}{m.group(3)}\n{m.group(2).strip()}\n"
            if re.fullmatch(r"[a-zA-Z0-9]{7,8}", m.group(1) + m.group(3))
            else f"\n{m.group(2).strip()}\n"
        ),
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(
        r"https?://(?:www\.)?tradingview\.com/x/([a-zA-Z0-9]{8})(?:iew\.com)?",
        r"\nhttps://www.tradingview.com/x/\1\n",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(
        r"https?://(?:www\.)?tradingview\.com/x/([a-zA-Z0-9]{7})(?![a-zA-Z0-9])",
        r"\nhttps://www.tradingview.com/x/\1\n",
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(r"\b(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})(?=[a-zA-Z])", r"\1\n", normalized)
    normalized = re.sub(r"\b(\d{4}[/.-]\d{1,2}[/.-]\d{1,2})(?=[a-zA-Z])", r"\1\n", normalized)

    lines: List[str] = []
    for raw_line in normalized.split("\n"):
        cleaned = re.sub(r"^-+(?=https?://)", "", raw_line.strip(), flags=re.IGNORECASE)
        if cleaned and cleaned.lower() not in {"like this", "iew.com"}:
            lines.append(cleaned)

    trades: List[Dict[str, Any]] = []
    current_date = datetime.now().strftime("%Y-%m-%d")
    current_trade: Optional[Dict[str, Any]] = None
    pending_slot = ""

    def finalize_current() -> None:
        nonlocal current_trade, pending_slot
        if current_trade is None:
            pending_slot = ""
            return
        if not current_trade["notes"].strip() and not current_trade["images"]:
            current_trade = None
            pending_slot = ""
            return

        outcome, rr = parse_rr_and_outcome(current_trade["notes"])
        fee = extract_fee_from_text(current_trade["notes"])
        current_trade["outcome"] = outcome
        current_trade["rr"] = rr
        current_trade["fee"] = fee
        current_trade["session"] = infer_session_from_text(current_trade["notes"])
        current_trade["setupTags"] = extract_setup_tags(current_trade["notes"])
        current_trade["marketClass"] = infer_market_from_pair(current_trade["pair"], normalized_default_mkt)

        explicit_money = extract_money_pnl_from_text(current_trade["notes"], is_loss=(outcome == "LOSS"))
        if explicit_money is not None:
            current_trade["pnl"] = explicit_money
        else:
            risk_amount = (account_balance * (risk_pct / 100.0)) if account_balance > 0 else 0.0
            current_trade["pnl"] = round((risk_amount * rr) - fee, 2) if risk_amount > 0 else round(-fee, 2)

        trade_pair_label = current_trade["pair"] or detected_pair
        current_trade["notes"] = re.sub(r"\s+", " ", current_trade["notes"]).strip() or f"{trade_pair_label} Execution"

        trades.append(current_trade)
        current_trade = None
        pending_slot = ""

    for line in lines:
        if line.upper() == detected_pair:
            continue

        norm_d = normalize_date_str(line)
        if norm_d:
            finalize_current()
            current_date = norm_d
            continue

        inline_date_match = re.match(r"^((?:tgl\s*)?\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})\s+(.+)$", line, re.IGNORECASE)
        if inline_date_match:
            maybe_d = normalize_date_str(inline_date_match.group(1))
            if maybe_d:
                finalize_current()
                current_date = maybe_d
                line = inline_date_match.group(2).strip()

        if re.fullmatch(r"(before|after)\s*:?-?", line, re.IGNORECASE):
            pending_slot = "after" if line.lower().startswith("after") else "before"
            continue

        tv_match = re.search(r"https?://(?:www\.)?tradingview\.com/x/([a-zA-Z0-9]{7,8})", line, re.IGNORECASE)
        if tv_match:
            if current_trade is None:
                current_trade = {
                    "id": f"trd_{len(trades) + 1:03d}_{tv_match.group(1)}",
                    "accountId": account_id,
                    "marketClass": infer_market_from_pair(detected_pair, normalized_default_mkt),
                    "pair": detected_pair,
                    "date": current_date,
                    "time": "09:30",
                    "direction": "LONG",
                    "session": "NY AM",
                    "outcome": "WIN",
                    "rr": 2.0,
                    "fee": 0.0,
                    "pnl": 0.0,
                    "setupTags": [],
                    "beforeUrl": "",
                    "beforeImage": "",
                    "afterUrl": "",
                    "afterImage": "",
                    "images": [],
                    "notes": "",
                }
            full_tv_url = f"https://www.tradingview.com/x/{tv_match.group(1)}"
            img_url = resolve_tradingview_image_url(tv_match.group(1))
            is_explicit_after = bool(re.match(r"^after\b", line, re.IGNORECASE)) or pending_slot == "after"
            is_explicit_before = bool(re.match(r"^before\b", line, re.IGNORECASE)) or pending_slot == "before"

            if is_explicit_after:
                current_trade["afterUrl"] = full_tv_url
                current_trade["afterImage"] = img_url
            elif is_explicit_before:
                current_trade["beforeUrl"] = full_tv_url
                current_trade["beforeImage"] = img_url
            elif not current_trade["beforeImage"]:
                current_trade["beforeUrl"] = full_tv_url
                current_trade["beforeImage"] = img_url
            elif not current_trade["afterImage"] and current_trade["beforeUrl"] != full_tv_url:
                current_trade["afterUrl"] = full_tv_url
                current_trade["afterImage"] = img_url

            pending_slot = ""
            if img_url and img_url not in current_trade["images"]:
                current_trade["images"].append(img_url)
            leftover = re.sub(r"^(before|after)\s*:?-?", "", line.replace(tv_match.group(0), ""), flags=re.IGNORECASE).strip()
            if len(leftover) > 2:
                current_trade["notes"] += (" " if current_trade["notes"] else "") + leftover
            continue

        if current_trade is not None and current_trade["afterImage"]:
            finalize_current()

        if current_trade is None:
            pair_in_line = infer_pair_from_text(line, detected_pair)
            current_trade = {
                "id": f"trd_{len(trades) + 1:03d}_{abs(hash(line)) % 100000}",
                "accountId": account_id,
                "marketClass": infer_market_from_pair(pair_in_line, normalized_default_mkt),
                "pair": pair_in_line,
                "date": current_date,
                "time": "09:30",
                "direction": "SHORT" if re.search(r"\bshort\b|\bsell\b", line, re.IGNORECASE) else "LONG",
                "session": "NY AM",
                "outcome": "WIN",
                "rr": 2.0,
                "fee": 0.0,
                "pnl": 0.0,
                "setupTags": [],
                "beforeUrl": "",
                "beforeImage": "",
                "afterUrl": "",
                "afterImage": "",
                "images": [],
                "notes": "",
            }

        if line.lower() not in current_trade["notes"].lower():
            current_trade["notes"] += (" " if current_trade["notes"] else "") + line

    finalize_current()
    return trades


def extract_text_from_file(filename: str, raw_bytes: bytes) -> str:
    """Extract clean line-separated text + hyperlinks from DOCX, XLSX, CSV, PDF, TXT, or JSON."""
    lower = filename.lower()

    if lower.endswith(".json"):
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="ignore"))
            if isinstance(data, dict) and isinstance(data.get("trades"), list):
                lines = []
                for t in data["trades"]:
                    lines.append(str(t.get("date", "")))
                    lines.append(f"{t.get('pair', 'NAS100')} {t.get('notes', '')} 1:{t.get('rr', 2)}")
                    if t.get("beforeUrl"):
                        lines.append(str(t["beforeUrl"]))
                    if t.get("afterUrl"):
                        lines.append(str(t["afterUrl"]))
                return "\n".join(lines)
        except Exception:
            pass
        return raw_bytes.decode("utf-8", errors="ignore")

    if lower.endswith(".docx"):
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            rel_map: Dict[str, str] = {}
            if "word/_rels/document.xml.rels" in zf.namelist():
                rel_xml = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
                for rel in rel_xml.iter():
                    if rel.tag.endswith("Relationship"):
                        rid = rel.attrib.get("Id", "")
                        target = rel.attrib.get("Target", "")
                        if rid and target:
                            rel_map[rid] = target

            doc_xml = ET.fromstring(zf.read("word/document.xml"))
            paragraphs: List[str] = []

            def walk_node(node: ET.Element, buf: List[str]) -> None:
                tag = node.tag.split("}")[-1]
                if tag in ("br", "cr"):
                    buf.append("\n")
                    return
                if tag == "tab":
                    buf.append(" ")
                    return
                if tag == "instrText" and node.text and "tradingview.com/x/" in node.text.lower():
                    url_m = re.search(r"https?://(?:www\.)?tradingview\.com/x/[a-zA-Z0-9]{7,8}", node.text, re.IGNORECASE)
                    if url_m:
                        buf.append(f"\n{url_m.group(0)}\n")
                    return
                if tag == "hyperlink":
                    rid = ""
                    for attr_k, attr_v in node.attrib.items():
                        if attr_k.endswith("}id") or attr_k == "r:id":
                            rid = attr_v
                            break
                    target = rel_map.get(rid, "")
                    if "tradingview.com/x/" in target:
                        buf.append(f"\n{target}\n")
                        return
                if tag == "t" and node.text:
                    buf.append(node.text)
                    return
                for child in node:
                    walk_node(child, buf)

            for p in doc_xml.iter():
                if p.tag.endswith("}p"):
                    buf: List[str] = []
                    walk_node(p, buf)
                    line = "".join(buf).strip()
                    if line:
                        paragraphs.append(line)
            return "\n".join(paragraphs)

    if lower.endswith(".xlsx") or (lower.endswith(".xls") and zipfile.is_zipfile(io.BytesIO(raw_bytes))):
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                ss_xml = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_xml.iter():
                    if si.tag.endswith("}si"):
                        txt = "".join(t.text or "" for t in si.iter() if t.tag.endswith("}t"))
                        shared_strings.append(txt)
            rows_out: List[str] = []
            for sheet_name in sorted(zf.namelist()):
                if sheet_name.startswith("xl/worksheets/sheet") and sheet_name.endswith(".xml"):
                    s_xml = ET.fromstring(zf.read(sheet_name))
                    for row in s_xml.iter():
                        if row.tag.endswith("}row"):
                            vals: List[str] = []
                            for cell in row:
                                if cell.tag.endswith("}c"):
                                    c_type = cell.attrib.get("t", "")
                                    v_node = next((c for c in cell if c.tag.endswith("}v")), None)
                                    is_node = next((c for c in cell if c.tag.endswith("}is")), None)
                                    if v_node is not None and v_node.text:
                                        if c_type == "s":
                                            idx = int(v_node.text)
                                            vals.append(shared_strings[idx] if 0 <= idx < len(shared_strings) else "")
                                        else:
                                            vals.append(v_node.text)
                                    elif is_node is not None:
                                        inline_txt = "".join(t.text or "" for t in is_node.iter() if t.tag.endswith("}t"))
                                        if inline_txt:
                                            vals.append(inline_txt)
                            line = " ".join(v for v in vals if v).strip()
                            if line:
                                rows_out.append(line)
            return "\n".join(rows_out)

    if lower.endswith(".csv"):
        decoded = raw_bytes.decode("utf-8", errors="ignore")
        delimiter = ";" if decoded.count(";") > decoded.count(",") else ","
        reader = csv.reader(io.StringIO(decoded), delimiter=delimiter)
        return "\n".join(" ".join(row).strip() for row in reader if any(row))

    if lower.endswith(".pdf") and PdfReader is not None:
        reader = PdfReader(io.BytesIO(raw_bytes))
        return "\n".join((page.extract_text() or "") for page in reader.pages)

    return raw_bytes.decode("utf-8", errors="ignore")


def compute_performance_metrics(
    trades: List[Dict[str, Any]],
    starting_capital: float = 0.0,
    risk_pct: float = 1.0,
) -> Dict[str, Any]:
    """
    Compute comprehensive institutional performance analytics, equity curve,
    drawdown profile, session killzone breakdown, and market class summary.
    """
    sorted_trades = sorted(trades, key=lambda t: f"{t.get('date', '')} {t.get('time', '')}")
    running_equity = float(starting_capital)
    peak_equity = float(starting_capital)
    max_dd_pct = 0.0
    net_pnl = 0.0
    total_fees = 0.0
    total_r = 0.0
    gross_win_r = 0.0
    gross_loss_r = 0.0
    wins = 0
    losses = 0
    breakevens = 0
    best_win_r = 0.0
    worst_loss_r = 0.0
    daily_pos_r: Dict[str, float] = {}
    equity_curve: List[float] = [round(running_equity, 2)]
    drawdown_curve: List[float] = [0.0]

    session_names = ["Asia", "London", "NY AM", "NY PM"]
    sessions: Dict[str, Dict[str, Any]] = {
        s: {"name": s, "count": 0, "wins": 0, "losses": 0, "netR": 0.0, "fees": 0.0, "netPnl": 0.0, "winRate": 0.0}
        for s in session_names
    }

    market_names = ["Forex / CFD / Futures", "Crypto", "Stock Market"]
    markets: Dict[str, Dict[str, Any]] = {
        m: {"name": m, "count": 0, "wins": 0, "losses": 0, "netR": 0.0, "fees": 0.0, "netPnl": 0.0, "winRate": 0.0}
        for m in market_names
    }

    for t in sorted_trades:
        outcome = str(t.get("outcome", "WIN")).upper()
        rr = float(t.get("rr", 0.0) or 0.0)
        if outcome == "LOSS" and rr > 0:
            rr = -abs(rr)
        elif outcome == "WIN" and rr < 0:
            rr = abs(rr)
        elif outcome == "BE":
            rr = 0.0

        fee = abs(float(t.get("fee", 0.0) or 0.0))
        explicit_pnl = float(t.get("pnl", 0.0) or 0.0)
        if explicit_pnl != 0.0:
            pnl = explicit_pnl
        elif starting_capital > 0 and rr != 0.0:
            pnl = round((starting_capital * (risk_pct / 100.0) * rr) - fee, 2)
        else:
            pnl = round(-fee, 2) if fee > 0 else 0.0

        if outcome == "WIN":
            wins += 1
            if rr > best_win_r:
                best_win_r = rr
        elif outcome == "LOSS":
            losses += 1
            if rr < worst_loss_r:
                worst_loss_r = rr
        else:
            breakevens += 1

        total_r += rr
        if rr > 0:
            gross_win_r += rr
        elif rr < 0:
            gross_loss_r += abs(rr)

        total_fees += fee
        net_pnl += pnl
        running_equity += pnl
        if running_equity > peak_equity:
            peak_equity = running_equity

        dd_pct = 0.0
        if peak_equity > 0:
            dd_pct = ((peak_equity - running_equity) / peak_equity) * 100.0
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

        equity_curve.append(round(running_equity, 2))
        drawdown_curve.append(round(dd_pct, 2))

        d_str = str(t.get("date", ""))
        if d_str and rr > 0:
            daily_pos_r[d_str] = daily_pos_r.get(d_str, 0.0) + rr

        sess = str(t.get("session", "NY AM"))
        if sess not in sessions:
            sessions[sess] = {"name": sess, "count": 0, "wins": 0, "losses": 0, "netR": 0.0, "fees": 0.0, "netPnl": 0.0, "winRate": 0.0}
        sessions[sess]["count"] += 1
        if outcome == "WIN":
            sessions[sess]["wins"] += 1
        elif outcome == "LOSS":
            sessions[sess]["losses"] += 1
        sessions[sess]["netR"] = round(sessions[sess]["netR"] + rr, 2)
        sessions[sess]["fees"] = round(sessions[sess]["fees"] + fee, 2)
        sessions[sess]["netPnl"] = round(sessions[sess]["netPnl"] + pnl, 2)

        mkt = normalize_market_class(str(t.get("marketClass", "Forex / CFD / Futures")))
        markets[mkt]["count"] += 1
        if outcome == "WIN":
            markets[mkt]["wins"] += 1
        elif outcome == "LOSS":
            markets[mkt]["losses"] += 1
        markets[mkt]["netR"] = round(markets[mkt]["netR"] + rr, 2)
        markets[mkt]["fees"] = round(markets[mkt]["fees"] + fee, 2)
        markets[mkt]["netPnl"] = round(markets[mkt]["netPnl"] + pnl, 2)

    for s_obj in sessions.values():
        cnt = s_obj["count"]
        s_obj["winRate"] = round((s_obj["wins"] / cnt) * 100.0, 1) if cnt > 0 else 0.0

    for m_obj in markets.values():
        cnt = m_obj["count"]
        m_obj["winRate"] = round((m_obj["wins"] / cnt) * 100.0, 1) if cnt > 0 else 0.0

    total_trades = len(sorted_trades)
    win_rate = (wins / total_trades) * 100.0 if total_trades > 0 else 0.0
    loss_rate = (losses / total_trades) * 100.0 if total_trades > 0 else 0.0
    profit_factor = (gross_win_r / gross_loss_r) if gross_loss_r > 0 else gross_win_r
    expectancy = (total_r / total_trades) if total_trades > 0 else 0.0
    avg_win_r = (gross_win_r / wins) if wins > 0 else 0.0
    avg_loss_r = -(gross_loss_r / losses) if losses > 0 else 0.0
    net_return_pct = ((net_pnl / starting_capital) * 100.0) if starting_capital > 0 else 0.0

    total_pos_r = sum(daily_pos_r.values())
    consistency_pct = 0.0
    if total_pos_r > 0 and len(daily_pos_r) > 1:
        consistency_pct = max(0.0, (1.0 - (max(daily_pos_r.values()) / total_pos_r)) * 100.0)
    elif total_pos_r > 0:
        consistency_pct = 100.0

    return {
        "startingCapital": round(starting_capital, 2),
        "currentCapital": round(starting_capital + net_pnl, 2),
        "netPnl": round(net_pnl, 2),
        "netReturnPct": round(net_return_pct, 2),
        "totalFees": round(total_fees, 2),
        "totalTrades": total_trades,
        "wins": wins,
        "losses": losses,
        "breakevens": breakevens,
        "winRate": round(win_rate, 1),
        "lossRate": round(loss_rate, 1),
        "totalNetR": round(total_r, 2),
        "grossWinR": round(gross_win_r, 2),
        "grossLossR": round(gross_loss_r, 2),
        "profitFactor": round(profit_factor, 2),
        "expectancy": round(expectancy, 2),
        "avgWinR": round(avg_win_r, 2),
        "avgLossR": round(avg_loss_r, 2),
        "bestWinR": round(best_win_r, 2),
        "worstLossR": round(worst_loss_r, 2),
        "consistencyPct": round(consistency_pct, 1),
        "maxDrawdownPct": round(max_dd_pct, 2),
        "equityCurve": equity_curve,
        "drawdownCurve": drawdown_curve,
        "sessions": sessions,
        "sessionChartSeries": [sessions[s] for s in session_names if s in sessions],
        "markets": markets,
        "marketSeries": [markets[m] for m in market_names],
    }
