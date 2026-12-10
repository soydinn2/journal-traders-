"""
main.py
FastAPI Serverless Backend for DCT Performance Summary & Trading Journal.
Handles:
- Google OAuth token verification & direct profile extraction
- TradingView /x/ snapshot link resolution & direct PNG verification/proxy
- Full multi-format trade file import (DOCX, XLSX, CSV, PDF, TXT, JSON)
- Quantitative analytics & Session Performance chart API endpoints
- Firebase Realtime Database synchronization bridge
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from quant import (
    compute_performance_metrics,
    extract_text_from_file,
    parse_trade_text,
    resolve_tradingview_image_url,
)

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
    version="2.6.0",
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


class GoogleAuthRequest(BaseModel):
    accessToken: str = ""
    idToken: str = ""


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


@app.post("/api/auth/google")
def api_verify_google_account(payload: GoogleAuthRequest) -> Dict[str, Any]:
    """Verify Google OAuth accessToken or idToken and return sanitized user profile."""
    headers = {"User-Agent": "DCT-Journal-Backend/2.6"}
    profile_data: Dict[str, Any] = {}

    if payload.accessToken:
        req = urllib.request.Request(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={**headers, "Authorization": f"Bearer {payload.accessToken}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                profile_data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=401, detail=f"Invalid Google access token: {exc}") from exc
    elif payload.idToken:
        encoded_token = urllib.parse.quote(payload.idToken)
        req = urllib.request.Request(
            f"https://oauth2.googleapis.com/tokeninfo?id_token={encoded_token}",
            headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                profile_data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            raise HTTPException(status_code=401, detail=f"Invalid Google ID token: {exc}") from exc
    else:
        raise HTTPException(status_code=400, detail="Missing accessToken or idToken")

    email = str(profile_data.get("email", "")).strip()
    if not email:
        raise HTTPException(status_code=401, detail="Google account email not returned")

    return {
        "authenticated": True,
        "profile": {
            "sub": str(profile_data.get("sub", "")),
            "email": email,
            "name": str(profile_data.get("name") or profile_data.get("given_name") or email.split("@")[0]),
            "given_name": str(profile_data.get("given_name", "")),
            "family_name": str(profile_data.get("family_name", "")),
            "picture": str(profile_data.get("picture", "")),
        },
    }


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
        r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
        html,
        re.IGNORECASE,
    )
    if not og_match:
        og_match = re.search(
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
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
        "proxyUrl": f"/api/tradingview/image/{snap_id}" if snap_id else "",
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
                "proxyUrl": f"/api/tradingview/image/{snap_id}" if snap_id else "",
            }
        )
    return {"count": len(results), "resolved": results}


@app.get("/api/tradingview/image")
def api_direct_tradingview_image_by_url(url: str = Query(..., description="TradingView /x/ URL")) -> Response:
    """Resolve any TradingView /x/ URL directly into PNG image bytes."""
    snap_match = re.search(r"([a-zA-Z0-9]{7,8})(?:/)?$", url.strip())
    if not snap_match:
        raise HTTPException(status_code=400, detail="Invalid TradingView URL")
    return api_proxy_tradingview_snapshot(snap_match.group(1))


@app.get("/api/tradingview/image/{snapshot_id}")
@app.get("/api/tradingview/proxy/{snapshot_id}")
def api_proxy_tradingview_snapshot(snapshot_id: str) -> Response:
    """
    Server-side image proxy for TradingView S3 snapshots & og:image share links
    to guarantee reliable rendering across all browsers and mobile WebViews.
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
    defaultMarket: str = Form("Forex / CFD / Futures"),
    accountId: str = Form("acc_primary"),
    accountBalance: float = Form(0.0),
    riskPercent: float = Form(1.0),
) -> Dict[str, Any]:
    """
    Accepts DOCX, XLSX, CSV, PDF, TXT, or JSON files across Forex / CFD / Futures,
    Crypto, and Stock Market and extracts 100% of trades & TradingView chart links.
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
        default_market=defaultMarket,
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
    """Server-side read bridge to Firebase Realtime Database with array normalization."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{4,128}", user_id):
        raise HTTPException(status_code=400, detail="Invalid user ID")
    url = f"{FIREBASE_RTDB_URL}/users/{user_id}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "DCT-Journal-Backend/2.7"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            parsed = json.loads(body) if body and body != "null" else {}
            if not isinstance(parsed, dict):
                return JSONResponse(content={})
            for arr_key in ("accounts", "trades", "deletedTradeIds", "customTickers"):
                val = parsed.get(arr_key)
                if isinstance(val, dict):
                    parsed[arr_key] = [v for v in val.values() if v is not None]
                elif val is None:
                    parsed[arr_key] = []
            return JSONResponse(content=parsed)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return JSONResponse(content={})
        raise HTTPException(status_code=exc.code, detail=f"Database read error: {exc.reason}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Database read failed: {exc}") from exc


@app.put("/api/db/{user_id}")
async def api_put_user_db(user_id: str, request: Request) -> JSONResponse:
    """Server-side write bridge to Firebase Realtime Database (preserves full cross-device workspace)."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{4,128}", user_id):
        raise HTTPException(status_code=400, detail="Invalid user ID")
    try:
        raw_body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    record_payload = raw_body.get("data") if isinstance(raw_body, dict) and "data" in raw_body else raw_body
    if not isinstance(record_payload, dict):
        raise HTTPException(status_code=400, detail="Invalid workspace payload")

    if "user" not in record_payload or not isinstance(record_payload["user"], dict):
        record_payload["user"] = {"id": user_id, "email": f"{user_id}@gmail.com"}
    for arr_key in ("accounts", "trades", "deletedTradeIds", "customTickers"):
        val = record_payload.get(arr_key)
        if isinstance(val, dict):
            record_payload[arr_key] = [v for v in val.values() if v is not None]
        elif not isinstance(val, list):
            record_payload[arr_key] = []

    if len(record_payload["accounts"]) == 0:
        record_payload["accounts"] = [
            {
                "id": "acc_primary",
                "name": "DCT Primary Account",
                "type": "PERSONAL CAPITAL",
                "currency": "USD",
                "startingCapital": 0.0,
                "riskPercent": 1.0,
                "growthTarget": 1000.0,
                "maxDrawdownGuard": 10.0,
            }
        ]

    url = f"{FIREBASE_RTDB_URL}/users/{user_id}.json"
    try:
        encoded = json.dumps(record_payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=encoded,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "DCT-Journal-Backend/2.7",
            },
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            parsed = json.loads(body) if body and body != "null" else {}
            return JSONResponse(content=parsed if isinstance(parsed, dict) else {})
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=exc.code, detail=f"Database write error: {exc.reason}") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Database write failed: {exc}") from exc


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")), reload=False)
