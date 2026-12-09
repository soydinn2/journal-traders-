"""
main.py
FastAPI Serverless Backend for DCT Performance Summary & Trading Journal.
Handles:
- TradingView /x/ snapshot link resolution & direct PNG verification/proxy
- Full multi-format trade file import (DOCX, XLSX, CSV, PDF, TXT, JSON)
- Quantitative analytics & Session Performance chart API endpoints
- Firebase Realtime Database synchronization bridge
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from quant import (
    compute_performance_metrics,
    extract_text_from_file,
    parse_trade_text,
    resolve_tradingview_image_url,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
GOOGLE_CLIENT_ID = os.getenv(
    "GOOGLE_CLIENT_ID",
    "1051027021953-tsr6ussnsodgoujgcbrnbe6k4hvd0ajl.apps.googleusercontent.com",
)
FIREBASE_RTDB_URL = os.getenv(
    "FIREBASE_RTDB_URL",
    "https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app",
).rstrip("/")

app = FastAPI(
    title="DCT Journal Quantitative & Snapshot API",
    version="2.5.0",
    description="Backend API for D Capital Traders Performance Summary & Trading Journal",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class TextImportRequest(BaseModel):
    text: str
    defaultPair: str = "NAS100"
    accountId: str = "acc_primary"
    accountBalance: float = 0.0
    riskPercent: float = 1.0


class QuantAnalyzeRequest(BaseModel):
    trades: List[Dict[str, Any]]
    startingCapital: float = 0.0
    riskPercent: float = 1.0


class BatchResolveRequest(BaseModel):
    urls: List[str]


class DbSyncRequest(BaseModel):
    data: Dict[str, Any]


@app.get("/api/health")
def api_health() -> Dict[str, Any]:
    """Health check endpoint for Vercel & uptime monitoring."""
    return {
        "status": "ok",
        "service": "DCT Journal API",
        "googleClientId": GOOGLE_CLIENT_ID,
        "rtdb": FIREBASE_RTDB_URL,
    }


@app.get("/")
def serve_frontend() -> Response:
    """Serve index.html when running locally via uvicorn or python main.py."""
    index_path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path, media_type="text/html")
    return JSONResponse(content={"status": "ok", "message": "DCT Journal API Active"})


def fetch_tradingview_snapshot_bytes(snapshot_id: str) -> tuple[bytes, str]:
    """
    Resolve TradingView snapshot image bytes via:
    1. Direct S3 PNG URL: https://s3.tradingview.com/snapshots/{first_char}/{id}.png
    2. Fallback OpenGraph og:image scrape from https://www.tradingview.com/x/{id}/
    """
    direct_url = resolve_tradingview_image_url(snapshot_id)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://www.tradingview.com/",
    }
    try:
        req = urllib.request.Request(direct_url, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as resp:
            if resp.status == 200:
                return resp.read(), resp.headers.get("Content-Type", "image/png")
    except Exception:
        pass

    share_url = f"https://www.tradingview.com/x/{snapshot_id}/"
    req_page = urllib.request.Request(share_url, headers=headers)
    with urllib.request.urlopen(req_page, timeout=8) as page_resp:
        html = page_resp.read().decode("utf-8", errors="ignore")
    og_match = re.search(
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        html,
        re.IGNORECASE,
    )
    if not og_match:
        raise FileNotFoundError("No og:image found on TradingView share page")

    og_image_url = og_match.group(1)
    req_img = urllib.request.Request(og_image_url, headers=headers)
    with urllib.request.urlopen(req_img, timeout=8) as img_resp:
        return img_resp.read(), img_resp.headers.get("Content-Type", "image/png")


@app.get("/api/tradingview/resolve")
def api_resolve_tradingview(url: str = Query(..., description="TradingView /x/ snapshot URL")) -> Dict[str, Any]:
    """Convert a single TradingView /x/ snapshot link into direct image & proxy URLs."""
    image_url = resolve_tradingview_image_url(url)
    if not image_url:
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot URL")
    snap_match = re.search(r"([a-zA-Z0-9]{7,8})(?:/)?$", url.strip())
    snap_id = snap_match.group(1) if snap_match else ""
    return {
        "sourceUrl": url,
        "imageUrl": image_url,
        "proxyUrl": f"/api/tradingview/proxy/{snap_id}" if snap_id else "",
    }


@app.post("/api/tradingview/batch-resolve")
def api_batch_resolve_tradingview(payload: BatchResolveRequest) -> Dict[str, Any]:
    """Batch-convert multiple TradingView /x/ URLs into direct image & proxy URLs."""
    results: List[Dict[str, Any]] = []
    for raw_url in payload.urls:
        img_url = resolve_tradingview_image_url(raw_url)
        snap_match = re.search(r"([a-zA-Z0-9]{7,8})(?:/)?$", raw_url.strip())
        snap_id = snap_match.group(1) if snap_match else ""
        results.append(
            {
                "sourceUrl": raw_url,
                "imageUrl": img_url,
                "proxyUrl": f"/api/tradingview/proxy/{snap_id}" if snap_id else "",
            }
        )
    return {"count": len(results), "resolved": results}


@app.get("/api/tradingview/proxy/{snapshot_id}")
def api_proxy_tradingview_snapshot(snapshot_id: str) -> Response:
    """
    Server-side image proxy for TradingView S3 snapshots to guarantee
    CORS-clean rendering in any browser or mobile WebView.
    """
    if not re.fullmatch(r"[a-zA-Z0-9]{7,8}", snapshot_id):
        raise HTTPException(status_code=400, detail="Invalid snapshot ID")

    try:
        data, content_type = fetch_tradingview_snapshot_bytes(snapshot_id)
        return Response(
            content=data,
            media_type=content_type,
            headers={
                "Cache-Control": "public, max-age=86400",
                "Access-Control-Allow-Origin": "*",
            },
        )
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=exc.code, detail="TradingView snapshot not found") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Snapshot fetch error: {exc}") from exc


@app.post("/api/import/text")
def api_import_text(payload: TextImportRequest) -> Dict[str, Any]:
    """Parse pasted journal text into structured trades with resolved TradingView images."""
    parsed_trades = parse_trade_text(
        raw_text=payload.text,
        default_pair=payload.defaultPair,
        account_id=payload.accountId,
        account_balance=payload.accountBalance,
        risk_pct=payload.riskPercent,
    )
    metrics = compute_performance_metrics(
        trades=parsed_trades,
        starting_capital=payload.accountBalance,
        risk_pct=payload.riskPercent,
    )
    return {
        "importedCount": len(parsed_trades),
        "trades": parsed_trades,
        "metrics": metrics,
    }


@app.post("/api/import/file")
async def api_import_file(
    file: UploadFile = File(...),
    defaultPair: str = Form("NAS100"),
    accountId: str = Form("acc_primary"),
    accountBalance: float = Form(0.0),
    riskPercent: float = Form(1.0),
) -> Dict[str, Any]:
    """
    Accepts DOCX, XLSX, CSV, PDF, TXT, or JSON files and extracts 100% of trades
    and TradingView chart links automatically.
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename")

    raw_bytes = await file.read()
    extracted_text = extract_text_from_file(file.filename, raw_bytes)
    parsed_trades = parse_trade_text(
        raw_text=extracted_text,
        default_pair=defaultPair,
        account_id=accountId,
        account_balance=accountBalance,
        risk_pct=riskPercent,
    )
    metrics = compute_performance_metrics(
        trades=parsed_trades,
        starting_capital=accountBalance,
        risk_pct=riskPercent,
    )
    return {
        "filename": file.filename,
        "importedCount": len(parsed_trades),
        "trades": parsed_trades,
        "metrics": metrics,
    }


@app.post("/api/quant/analyze")
def api_quant_analyze(payload: QuantAnalyzeRequest) -> Dict[str, Any]:
    """Compute consistency, max drawdown, daily P&L calendar, and session chart metrics."""
    return compute_performance_metrics(
        trades=payload.trades,
        starting_capital=payload.startingCapital,
        risk_pct=payload.riskPercent,
    )


@app.post("/api/quant/sessions")
def api_quant_sessions(payload: QuantAnalyzeRequest) -> Dict[str, Any]:
    """Return dedicated session performance series for the Daily P&L & Sessions chart."""
    metrics = compute_performance_metrics(
        trades=payload.trades,
        starting_capital=payload.startingCapital,
        risk_pct=payload.riskPercent,
    )
    return {
        "sessionChartSeries": metrics.get("sessionChartSeries", []),
        "sessions": metrics.get("sessions", {}),
    }


@app.get("/api/db/{user_id}")
def api_get_user_db(user_id: str) -> JSONResponse:
    """Server-side read bridge to Firebase Realtime Database."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{4,128}", user_id):
        raise HTTPException(status_code=400, detail="Invalid user ID")
    url = f"{FIREBASE_RTDB_URL}/users/{user_id}.json"
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            parsed = json.loads(body) if body and body != "null" else {}
            return JSONResponse(content=parsed)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return JSONResponse(content={})
        raise HTTPException(status_code=exc.code, detail=f"Database read error: {exc.reason}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Database read failed: {exc}") from exc


@app.put("/api/db/{user_id}")
def api_put_user_db(user_id: str, payload: DbSyncRequest) -> JSONResponse:
    """Server-side write bridge to Firebase Realtime Database."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{4,128}", user_id):
        raise HTTPException(status_code=400, detail="Invalid user ID")
    url = f"{FIREBASE_RTDB_URL}/users/{user_id}.json"
    try:
        encoded = json.dumps(payload.data).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=encoded,
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            parsed = json.loads(body) if body and body != "null" else {}
            return JSONResponse(content=parsed)
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=exc.code, detail=f"Database write error: {exc.reason}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Database write failed: {exc}") from exc


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=False)
