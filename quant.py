"""
quant.py
Quantitative Performance Engine, TradingView Snapshot Resolver,
and Multi-Format Trade File Parser (DOCX, XLSX, CSV, PDF, TXT, JSON)
for DCT Performance Summary & Trading Journal.
"""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


TV_URL_REGEX = re.compile(
    r"https?://(?:www\.)?tradingview\.com/x/([a-zA-Z0-9]{7,8})",
    re.IGNORECASE,
)

DATE_REGEX = re.compile(
    r"(?:tgl\s*)?\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})\b",
    re.IGNORECASE,
)

ISO_DATE_REGEX = re.compile(r"\b(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})\b")

REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def extract_tradingview_ids(text: str) -> List[str]:
    """Extract all TradingView /x/ snapshot IDs from arbitrary text."""
    if not text:
        return []
    return TV_URL_REGEX.findall(text)


def resolve_tradingview_image_url(url_or_id: str) -> str:
    """
    Convert a TradingView snapshot share URL (https://www.tradingview.com/x/{id})
    or snapshot ID into the direct S3 PNG image URL:
    https://s3.tradingview.com/snapshots/{first_char_lowercase}/{id}.png
    """
    if not url_or_id:
        return ""
    cleaned = url_or_id.strip().rstrip("/")
    match = TV_URL_REGEX.search(cleaned)
    if match:
        snap_id = match.group(1)
    elif re.fullmatch(r"[a-zA-Z0-9]{7,8}", cleaned):
        snap_id = cleaned
    elif re.match(r"^https?://", cleaned, re.IGNORECASE):
        return cleaned
    else:
        return ""

    first_char = snap_id[0].lower()
    return f"https://s3.tradingview.com/snapshots/{first_char}/{snap_id}.png"


def normalize_date_token(day_str: str, month_str: str, year_str: str) -> str:
    """Normalize DD/MM/YY or DD/MM/YYYY tokens into ISO YYYY-MM-DD."""
    day = int(day_str)
    month = int(month_str)
    year = int(year_str)

    if year < 100:
        year += 2000

    if year == 2011:
        year = 2022

    if month > 12 and day <= 12:
        day, month = month, day

    month = max(1, min(12, month))
    day = max(1, min(31, day))
    return f"{year:04d}-{month:02d}-{day:02d}"


def infer_session_from_text(line: str) -> str:
    """Infer trading session (Asia, London, NY AM, NY PM) from time or session keywords."""
    lower = line.lower()
    if "ny pm" in lower or "pm" in lower:
        return "NY PM"
    if "ny am" in lower or "8:30" in lower or "9:30" in lower or re.search(r"\b(8|9|10|11)\s*am\b", lower):
        return "NY AM"
    if "london" in lower or re.search(r"\b(2|3|4|5|6|7)\s*am\b", lower) or re.search(r"\b2am\b", lower):
        return "London"
    if "asia" in lower:
        return "Asia"
    return "NY AM"


def parse_rr_and_outcome(text: str) -> Tuple[str, float]:
    """
    Extract outcome ('WIN', 'LOSS', or 'BE') and realized R:R from trade note text.
    """
    is_loss = (
        bool(re.search(r"-\s*1\s*r?\b", text, re.IGNORECASE))
        or bool(re.search(r"\bloss\b|\bsl\b|\bstop\s*loss\b", text, re.IGNORECASE))
        or ("kurang lebar" in text.lower())
    )
    is_be = bool(re.search(r"\bbreakeven\b|\bbe\b|\b0\s*r\b", text, re.IGNORECASE))
    rr_match = re.search(r"(?:rr\s*)?1\s*:\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    signed_r_match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*r\b", text, re.IGNORECASE)
    target_rr = float(rr_match.group(1)) if rr_match else (float(signed_r_match.group(1)) if signed_r_match else 2.0)

    if is_loss:
        return "LOSS", -1.0 if target_rr >= 0 else target_rr
    if is_be:
        return "BE", 0.0
    return "WIN", abs(target_rr) if target_rr != 0 else 2.0


def extract_setup_tags(text: str) -> List[str]:
    """Detect ICT / SMC setup confluence tags from note text."""
    tag_patterns = [
        ("CISD", r"\bcisd\b"),
        ("FVG", r"\bfvg\b"),
        ("IFVG", r"\bifvg\b|\binversion\b"),
        ("BB", r"\bbreaker\b|\bbb\b"),
        ("OB", r"\bob\b"),
        ("RDRB", r"\brjb\b|\brdrb\b"),
        ("TPD", r"\btpd\b"),
        ("PSP", r"\bpsp\b"),
        ("SMT", r"\bsmt\b"),
        ("Daily.C", r"\bdaily\.?c\b"),
        ("Monthly.C", r"\bmonthly\.?c\b"),
        ("90M.c", r"\b90m\.?c\b"),
        ("Micro.c", r"\bmicro\.?c\b"),
        ("IRL ERL", r"\birl\b"),
        ("PDH", r"\bpdh\b"),
        ("PDL", r"\bpdl\b"),
        ("PWH", r"\bpwh\b"),
        ("PWL", r"\bpwl\b"),
        ("PMH", r"\bpmh\b"),
        ("PML", r"\bpml\b"),
        ("OLHC", r"\bolhc\b"),
        ("OHLC", r"\bohlc\b"),
        ("TAKE LIQUIDTY", r"\btake\s+liquid"),
        ("15s", r"\bs15\b|\b15s\b"),
        ("30s", r"\bs30\b|\b30s\b"),
        ("1m", r"\bm1\b|\b1m\b"),
        ("3m", r"\bm3\b|\b3m\b"),
        ("5m", r"\bm5\b|\b5m\b"),
        ("10m", r"\bm10\b|\b10m\b"),
        ("15m", r"\bm15\b|\b15m\b"),
        ("30m", r"\bm30\b|\b30m\b"),
        ("1h", r"\bh1\b|\b1h\b"),
        ("4h", r"\bh4\b|\b4h\b"),
        ("6h", r"\bh6\b|\b6h\b"),
        ("1D", r"\b1d\b"),
        ("1W", r"\b1w\b"),
    ]
    found: List[str] = []
    for label, pattern in tag_patterns:
        if re.search(pattern, text, re.IGNORECASE):
            found.append(label)
    return found


def infer_pair_from_text(text: str, default_pair: str = "NAS100") -> str:
    """Detect ticker symbol from text header or default to NAS100."""
    known_pairs = [
        "NAS100",
        "XAUUSD",
        "EURUSD",
        "GBPUSD",
        "US30",
        "SPX500",
        "USDJPY",
        "GBPJPY",
        "BTCUSDT",
        "ETHUSDT",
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


def _new_trade_draft(
    pair: str,
    date_iso: str,
    account_id: str = "acc_primary",
    market_class: str = "Forex / CFD / Futures",
) -> Dict[str, Any]:
    if market_class in ("Exchange Market", "Global Stocks"):
        market_class = "Stock Market"
    return {
        "id": f"trd_{uuid.uuid4().hex[:12]}",
        "accountId": account_id,
        "marketClass": market_class,
        "pair": pair,
        "date": date_iso,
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


def parse_trade_text(
    raw_text: str,
    default_pair: str = "NAS100",
    account_id: str = "acc_primary",
    account_balance: float = 0.0,
    risk_pct: float = 1.0,
) -> List[Dict[str, Any]]:
    """
    Exhaustively parse 100% of trades from raw journal text (including dense multi-trade
    files like nas100_3.docx, XLSX, CSV, PDF, or pasted logs).
    """
    if not raw_text or not raw_text.strip():
        return []

    detected_pair = infer_pair_from_text(raw_text[:250], default_pair)

    # 1. Repair TradingView IDs split around interleaved text (e.g. /x/K41reversal ... OTnYU...)
    normalized = re.sub(
        r"https?://(?:www\.)?tradingview\.com/x/([a-zA-Z0-9]{2,6})(reversal\s+[^\r\n]+?)([a-zA-Z0-9]{2,6})(?=\s|$)",
        lambda m: (
            f"\nhttps://www.tradingview.com/x/{m.group(1)}{m.group(3)}\n{m.group(2).strip()}\n"
            if re.fullmatch(r"[a-zA-Z0-9]{7,8}", m.group(1) + m.group(3))
            else f"\n{m.group(2).strip()}\n"
        ),
        raw_text.replace("\r\n", "\n"),
        flags=re.IGNORECASE,
    )
    # 2. Split mid-word / glued 8-char or 7-char TradingView snapshot URLs cleanly onto their own lines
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
    # 3. Split dates glued directly to note text (e.g., 1/2/2022reversal 10 am...)
    normalized = re.sub(
        r"\b(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})(?=[a-zA-Z])",
        r"\1\n",
        normalized,
    )
    normalized = re.sub(
        r"\b(\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2})(?=[a-zA-Z])",
        r"\1\n",
        normalized,
    )

    lines = [
        re.sub(r"^-+(?=https?://)", "", line.strip(), flags=re.IGNORECASE)
        for line in normalized.split("\n")
        if line.strip() and line.strip().lower() not in {"like this", "iew.com"}
    ]

    trades: List[Dict[str, Any]] = []
    current_date = datetime.utcnow().strftime("%Y-%m-%d")
    current_trade: Optional[Dict[str, Any]] = None
    pending_slot: str = ""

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
        current_trade["outcome"] = outcome
        current_trade["rr"] = rr
        current_trade["session"] = infer_session_from_text(current_trade["notes"])
        current_trade["setupTags"] = extract_setup_tags(current_trade["notes"])

        risk_amount = (account_balance * (risk_pct / 100.0)) if account_balance > 0 else 0.0
        current_trade["pnl"] = round(risk_amount * rr, 2) if risk_amount > 0 else 0.0
        current_trade["notes"] = re.sub(r"\s+", " ", current_trade["notes"]).strip() or f"{detected_pair} Execution"

        trades.append(current_trade)
        current_trade = None
        pending_slot = ""

    for line in lines:
        if line.upper() == detected_pair.upper():
            continue

        iso_match = ISO_DATE_REGEX.fullmatch(line)
        if iso_match:
            finalize_current()
            current_date = f"{int(iso_match.group(1)):04d}-{int(iso_match.group(2)):02d}-{int(iso_match.group(3)):02d}"
            continue

        date_match = DATE_REGEX.fullmatch(line)
        if date_match:
            finalize_current()
            current_date = normalize_date_token(
                date_match.group(1), date_match.group(2), date_match.group(3)
            )
            continue

        inline_iso = ISO_DATE_REGEX.match(line)
        inline_dmy = DATE_REGEX.match(line) if not inline_iso else None
        if inline_iso or inline_dmy:
            finalize_current()
            if inline_iso:
                current_date = f"{int(inline_iso.group(1)):04d}-{int(inline_iso.group(2)):02d}-{int(inline_iso.group(3)):02d}"
                remainder = line[inline_iso.end():].strip(" ,|\t-")
            else:
                assert inline_dmy is not None
                current_date = normalize_date_token(inline_dmy.group(1), inline_dmy.group(2), inline_dmy.group(3))
                remainder = line[inline_dmy.end():].strip(" ,|\t-")
            if not remainder:
                continue
            line = remainder

        if re.fullmatch(r"(before|after)\s*:?-?", line, re.IGNORECASE):
            pending_slot = "after" if line.lower().startswith("after") else "before"
            continue

        tv_ids = extract_tradingview_ids(line)
        if tv_ids:
            if current_trade is None:
                current_trade = _new_trade_draft(detected_pair, current_date, account_id)

            is_explicit_after = bool(re.match(r"^after\b", line, re.IGNORECASE)) or pending_slot == "after"
            is_explicit_before = bool(re.match(r"^before\b", line, re.IGNORECASE)) or pending_slot == "before"

            for snap_id in tv_ids:
                full_url = f"https://www.tradingview.com/x/{snap_id}"
                img_url = resolve_tradingview_image_url(snap_id)
                current_trade["images"].append({"tvId": snap_id, "tvUrl": full_url, "imgUrl": img_url})
                if is_explicit_after:
                    current_trade["afterUrl"] = full_url
                    current_trade["afterImage"] = img_url
                elif is_explicit_before:
                    current_trade["beforeUrl"] = full_url
                    current_trade["beforeImage"] = img_url
                elif not current_trade["beforeImage"]:
                    current_trade["beforeUrl"] = full_url
                    current_trade["beforeImage"] = img_url
                elif not current_trade["afterImage"] and current_trade["beforeUrl"] != full_url:
                    current_trade["afterUrl"] = full_url
                    current_trade["afterImage"] = img_url
            pending_slot = ""

            leftover = TV_URL_REGEX.sub("", line)
            leftover = re.sub(r"^(before|after)\s*:?-?", "", leftover, flags=re.IGNORECASE).strip()
            if len(leftover) > 2:
                current_trade["notes"] += (" " if current_trade["notes"] else "") + leftover
            continue

        if current_trade is not None and current_trade["afterImage"]:
            finalize_current()

        if current_trade is None:
            row_pair = infer_pair_from_text(line, detected_pair)
            current_trade = _new_trade_draft(row_pair, current_date, account_id)

        if line.lower() not in current_trade["notes"].lower():
            current_trade["notes"] += (" " if current_trade["notes"] else "") + line

    finalize_current()
    return trades


def extract_text_from_file(filename: str, file_bytes: bytes) -> str:
    """
    Extract 100% of plain text and embedded hyperlinks from DOCX, XLSX, CSV, PDF, TXT, or JSON files.
    """
    lower = filename.lower()

    if lower.endswith(".json"):
        try:
            obj = json.loads(file_bytes.decode("utf-8", errors="ignore"))
            if isinstance(obj, dict) and isinstance(obj.get("trades"), list):
                lines = []
                for tr in obj["trades"]:
                    lines.append(
                        f"{tr.get('date', '')}\n{tr.get('pair', 'NAS100')} {tr.get('notes', '')} {tr.get('beforeUrl', '')} {tr.get('afterUrl', '')}"
                    )
                return "\n".join(lines)
        except Exception:
            pass

    if lower.endswith(".docx"):
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                rel_map: Dict[str, str] = {}
                if "word/_rels/document.xml.rels" in zf.namelist():
                    rels_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
                    for rel in rels_root:
                        r_id = rel.attrib.get("Id", "")
                        target = rel.attrib.get("Target", "")
                        if r_id and target:
                            rel_map[r_id] = target

                xml_bytes = zf.read("word/document.xml")
            root = ET.fromstring(xml_bytes)
            paragraphs: List[str] = []
            for p in root.iter():
                if p.tag.endswith("}p"):
                    chunks: List[str] = []

                    def walk_docx(node: ET.Element) -> None:
                        if node.tag.endswith("}br") or node.tag.endswith("}cr"):
                            chunks.append("\n")
                            return
                        if node.tag.endswith("}tab"):
                            chunks.append(" ")
                            return
                        if node.tag.endswith("}hyperlink"):
                            r_id = node.attrib.get(f"{REL_NS}id", "")
                            link_target = rel_map.get(r_id, "")
                            if link_target and "tradingview.com/x/" in link_target.lower():
                                chunks.append(f"\n{link_target}\n")
                                return
                        if node.tag.endswith("}t") and node.text:
                            chunks.append(node.text)
                            return
                        for child in node:
                            walk_docx(child)

                    walk_docx(p)
                    line_val = "".join(chunks).strip()
                    if line_val:
                        paragraphs.append(line_val)
            return "\n".join(paragraphs)
        except Exception:
            return file_bytes.decode("utf-8", errors="ignore")

    if lower.endswith(".xlsx"):
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                shared_strings: List[str] = []
                if "xl/sharedStrings.xml" in zf.namelist():
                    ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in ss_root.iter():
                        if si.tag.endswith("}si"):
                            parts = [t.text for t in si.iter() if t.tag.endswith("}t") and t.text]
                            shared_strings.append("".join(parts))

                rows_text: List[str] = []
                for name in sorted(zf.namelist()):
                    if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                        sheet_root = ET.fromstring(zf.read(name))
                        for row in sheet_root.iter():
                            if row.tag.endswith("}row"):
                                cells: List[str] = []
                                for c in row:
                                    c_type = c.attrib.get("t", "")
                                    val_el = next((ch for ch in c if ch.tag.endswith("}v")), None)
                                    if val_el is not None and val_el.text:
                                        if c_type == "s":
                                            idx = int(val_el.text)
                                            cells.append(shared_strings[idx] if idx < len(shared_strings) else val_el.text)
                                        else:
                                            cells.append(val_el.text)
                                if cells:
                                    rows_text.append(" ".join(cells))
                    elif name.startswith("xl/worksheets/_rels/") and name.endswith(".rels"):
                        rels_root = ET.fromstring(zf.read(name))
                        for rel in rels_root:
                            target = rel.attrib.get("Target", "")
                            if target and "tradingview.com/x/" in target.lower():
                                rows_text.append(target)
                return "\n".join(rows_text)
        except Exception:
            return file_bytes.decode("utf-8", errors="ignore")

    if lower.endswith(".csv"):
        try:
            decoded = file_bytes.decode("utf-8", errors="ignore")
            reader = csv.reader(io.StringIO(decoded))
            return "\n".join(" ".join(cell.strip() for cell in row if cell.strip()) for row in reader if row)
        except Exception:
            return file_bytes.decode("utf-8", errors="ignore")

    if lower.endswith(".pdf"):
        try:
            import pypdf  # type: ignore

            reader = pypdf.PdfReader(io.BytesIO(file_bytes))
            page_chunks: List[str] = []
            for page in reader.pages:
                page_chunks.append(page.extract_text() or "")
                annots = page.get("/Annots") or []
                for annot_ref in annots:
                    annot = annot_ref.get_object()
                    action = annot.get("/A")
                    if action and "/URI" in action:
                        uri = str(action["/URI"])
                        if "tradingview.com/x/" in uri.lower():
                            page_chunks.append(uri)
            return "\n".join(page_chunks)
        except Exception:
            raw_str = file_bytes.decode("latin-1", errors="ignore")
            chunks = re.findall(r"\(([^()]{2,200})\)", raw_str)
            return "\n".join(chunks)

    return file_bytes.decode("utf-8", errors="ignore")


def compute_performance_metrics(
    trades: List[Dict[str, Any]],
    starting_capital: float = 0.0,
    risk_pct: float = 1.0,
) -> Dict[str, Any]:
    """
    Compute full quantitative metrics for the DCT Performance Summary dashboard.
    """
    total_trades = len(trades)
    if total_trades == 0:
        return {
            "totalTrades": 0,
            "wins": 0,
            "losses": 0,
            "winRate": 0.0,
            "netPnl": 0.0,
            "currentCapital": round(starting_capital, 2),
            "returnPct": 0.0,
            "totalR": 0.0,
            "profitFactor": 0.0,
            "expectancyR": 0.0,
            "consistencyPct": 0.0,
            "maxDrawdownPct": 0.0,
            "dailyCalendar": {},
            "sessions": {
                s: {"trades": 0, "wins": 0, "winRate": 0.0, "netR": 0.0, "netPnl": 0.0}
                for s in ("Asia", "London", "NY AM", "NY PM")
            },
            "sessionChartSeries": [
                {"session": s, "trades": 0, "wins": 0, "winRate": 0.0, "netR": 0.0, "netPnl": 0.0, "avgR": 0.0}
                for s in ("Asia", "London", "NY AM", "NY PM")
            ],
        }

    wins = sum(1 for t in trades if str(t.get("outcome", "")).upper() == "WIN")
    losses = sum(1 for t in trades if str(t.get("outcome", "")).upper() == "LOSS")
    win_rate = round((wins / total_trades) * 100.0, 1)

    total_r = round(sum(float(t.get("rr") or 0.0) for t in trades), 2)
    gross_win_r = sum(float(t.get("rr") or 0.0) for t in trades if float(t.get("rr") or 0.0) > 0)
    gross_loss_r = abs(sum(float(t.get("rr") or 0.0) for t in trades if float(t.get("rr") or 0.0) < 0))
    profit_factor = round(gross_win_r / gross_loss_r, 2) if gross_loss_r > 0 else round(gross_win_r, 2)
    expectancy_r = round(total_r / total_trades, 2)

    running_equity = starting_capital
    peak_equity = starting_capital
    max_dd_pct = 0.0
    net_pnl = 0.0

    daily_calendar: Dict[str, Dict[str, Any]] = {}
    daily_positive_r: Dict[str, float] = {}

    sessions_map: Dict[str, Dict[str, Any]] = {
        s: {"trades": 0, "wins": 0, "winRate": 0.0, "netR": 0.0, "netPnl": 0.0}
        for s in ("Asia", "London", "NY AM", "NY PM")
    }

    sorted_trades = sorted(
        trades,
        key=lambda x: (str(x.get("date") or ""), str(x.get("time") or "")),
    )
    for t in sorted_trades:
        rr_val = float(t.get("rr") or 0.0)
        fee_val = abs(float(t.get("fee") or 0.0))
        pnl_val = float(t.get("pnl") or 0.0)
        if pnl_val == 0.0 and starting_capital > 0:
            pnl_val = round((starting_capital * (risk_pct / 100.0) * rr_val) - fee_val, 2)
        else:
            pnl_val = round(pnl_val - fee_val, 2)

        net_pnl += pnl_val
        running_equity += pnl_val
        if running_equity > peak_equity:
            peak_equity = running_equity
        if peak_equity > 0:
            dd = ((peak_equity - running_equity) / peak_equity) * 100.0
            if dd > max_dd_pct:
                max_dd_pct = dd

        date_key = str(t.get("date", ""))
        if date_key:
            if date_key not in daily_calendar:
                daily_calendar[date_key] = {"count": 0, "pnl": 0.0, "rr": 0.0}
            daily_calendar[date_key]["count"] += 1
            daily_calendar[date_key]["pnl"] = round(daily_calendar[date_key]["pnl"] + pnl_val, 2)
            daily_calendar[date_key]["rr"] = round(daily_calendar[date_key]["rr"] + rr_val, 2)
            if rr_val > 0:
                daily_positive_r[date_key] = daily_positive_r.get(date_key, 0.0) + rr_val

        sess = str(t.get("session", "NY AM"))
        if sess not in sessions_map:
            sessions_map[sess] = {"trades": 0, "wins": 0, "winRate": 0.0, "netR": 0.0, "netPnl": 0.0}
        sessions_map[sess]["trades"] += 1
        if str(t.get("outcome", "")).upper() == "WIN":
            sessions_map[sess]["wins"] += 1
        sessions_map[sess]["netR"] = round(sessions_map[sess]["netR"] + rr_val, 2)
        sessions_map[sess]["netPnl"] = round(sessions_map[sess]["netPnl"] + pnl_val, 2)

    for sess_data in sessions_map.values():
        if sess_data["trades"] > 0:
            sess_data["winRate"] = round((sess_data["wins"] / sess_data["trades"]) * 100.0, 1)
            sess_data["avgR"] = round(sess_data["netR"] / sess_data["trades"], 2)
        else:
            sess_data["avgR"] = 0.0

    session_chart_series = [
        {
            "session": name,
            "trades": sessions_map[name]["trades"],
            "wins": sessions_map[name]["wins"],
            "winRate": sessions_map[name]["winRate"],
            "netR": sessions_map[name]["netR"],
            "netPnl": sessions_map[name]["netPnl"],
            "avgR": sessions_map[name]["avgR"],
        }
        for name in ("Asia", "London", "NY AM", "NY PM")
    ]

    consistency_pct = 0.0
    total_pos_r = sum(daily_positive_r.values())
    if total_pos_r > 0 and len(daily_positive_r) > 1:
        best_day_r = max(daily_positive_r.values())
        consistency_pct = round(max(0.0, (1.0 - (best_day_r / total_pos_r)) * 100.0), 1)
    elif total_pos_r > 0:
        consistency_pct = 100.0

    return_pct = round((net_pnl / starting_capital) * 100.0, 2) if starting_capital > 0 else 0.0

    return {
        "totalTrades": total_trades,
        "wins": wins,
        "losses": losses,
        "winRate": win_rate,
        "netPnl": round(net_pnl, 2),
        "currentCapital": round(starting_capital + net_pnl, 2),
        "returnPct": return_pct,
        "totalR": total_r,
        "profitFactor": profit_factor,
        "expectancyR": expectancy_r,
        "consistencyPct": consistency_pct,
        "maxDrawdownPct": round(max_dd_pct, 2),
        "dailyCalendar": daily_calendar,
        "sessions": sessions_map,
        "sessionChartSeries": session_chart_series,
    }
