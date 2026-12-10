"""
main.py
Top-level FastAPI Entrypoint for DCT Performance Summary & Trading Journal.
Handles Google OAuth profile verification, Firebase Realtime Database synchronization,
multi-format trade file parsing, quantitative analytics, TradingView snapshot proxying,
and frontend SPA delivery on Vercel.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from quant import (  # noqa: E402
    compute_performance_metrics,
    extract_text_from_file,
    parse_trade_text,
    resolve_tradingview_image_url,
)

# Configuration Constants
GOOGLE_CLIENT_ID = os.getenv(
    "GOOGLE_CLIENT_ID",
    "1051027021953-tsr6ussnsodgoujgcbrnbe6k4hvd0ajl.apps.googleusercontent.com",
)
FIREBASE_RTDB_URL = os.getenv(
    "FIREBASE_RTDB_URL",
    "https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app",
).rstrip("/")

LOCAL_SERVER_STORE_DIR = os.path.join(tempfile.gettempdir(), "dct_journal_server_db")
os.makedirs(LOCAL_SERVER_STORE_DIR, exist_ok=True)

# Top-level FastAPI instance required by Vercel Python / FastAPI runtime
app = FastAPI(
    title="DCT Performance Summary & Trading Journal API",
    version="3.0.0",
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class GoogleAuthRequest(BaseModel):
    accessToken: Optional[str] = None
    credential: Optional[str] = None


class AnalyticsRequest(BaseModel):
    trades: List[Dict[str, Any]] = Field(default_factory=list)
    startingCapital: float = 0.0
    riskPercent: float = 1.0


def _sanitize_user_id(email: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]", "_", email.lower().strip())
    return f"user_{cleaned}"[:128]


def _read_local_fallback_store(user_id: str) -> Dict[str, Any]:
    path = os.path.join(LOCAL_SERVER_STORE_DIR, f"{user_id}.json")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _write_local_fallback_store(user_id: str, payload: Dict[str, Any]) -> None:
    path = os.path.join(LOCAL_SERVER_STORE_DIR, f"{user_id}.json")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
    except Exception:
        pass


def _normalize_workspace_dict(parsed: Dict[str, Any]) -> Dict[str, Any]:
    for arr_key in ("accounts", "trades", "deletedTradeIds", "customTickers"):
        val = parsed.get(arr_key)
        if isinstance(val, dict):
            parsed[arr_key] = [v for v in val.values() if v is not None]
        elif val is None:
            parsed[arr_key] = []
    return parsed


@app.get("/api/health")
def api_health() -> JSONResponse:
    """Health check endpoint verifying FastAPI, RTDB URL, and Google Client ID."""
    return JSONResponse(
        content={
            "status": "ok",
            "service": "DCT Performance Summary & Trading Journal",
            "rtdbUrl": FIREBASE_RTDB_URL,
            "googleClientId": GOOGLE_CLIENT_ID,
        }
    )


@app.post("/api/auth/google")
def api_verify_google_auth(payload: GoogleAuthRequest) -> JSONResponse:
    """Verify Google OAuth access_token or ID credential and return normalized profile."""
    profile: Optional[Dict[str, Any]] = None

    if payload.accessToken:
        req = urllib.request.Request(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={
                "Authorization": f"Bearer {payload.accessToken}",
                "User-Agent": "DCT-Journal-Backend/3.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("email"):
                    profile = {
                        "id": _sanitize_user_id(data["email"]),
                        "sub": data.get("sub", ""),
                        "email": data["email"],
                        "name": data.get("name") or data.get("given_name") or data["email"].split("@")[0],
                        "given_name": data.get("given_name", ""),
                        "family_name": data.get("family_name", ""),
                        "picture": data.get("picture", ""),
                    }
        except Exception as exc:
            raise HTTPException(status_code=401, detail=f"Google userinfo verification failed: {exc}") from exc

    elif payload.credential:
        encoded_token = urllib.parse.quote(payload.credential)
        req = urllib.request.Request(
            f"https://oauth2.googleapis.com/tokeninfo?id_token={encoded_token}",
            headers={"User-Agent": "DCT-Journal-Backend/3.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and data.get("email"):
                    aud = data.get("aud", "")
                    if aud and aud != GOOGLE_CLIENT_ID:
                        raise HTTPException(status_code=401, detail="Google OAuth client audience mismatch")
                    profile = {
                        "id": _sanitize_user_id(data["email"]),
                        "sub": data.get("sub", ""),
                        "email": data["email"],
                        "name": data.get("name") or data.get("given_name") or data["email"].split("@")[0],
                        "given_name": data.get("given_name", ""),
                        "family_name": data.get("family_name", ""),
                        "picture": data.get("picture", ""),
                    }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=401, detail=f"Google ID token verification failed: {exc}") from exc

    if not profile:
        raise HTTPException(status_code=400, detail="Missing or invalid Google token")

    return JSONResponse(content={"ok": True, "profile": profile})


@app.get("/api/db/{user_id}")
def api_get_user_db(user_id: str) -> JSONResponse:
    """Server-side read bridge to Firebase Realtime Database with array normalization."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{4,128}", user_id):
        raise HTTPException(status_code=400, detail="Invalid user ID")

    url = f"{FIREBASE_RTDB_URL}/users/{user_id}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "DCT-Journal-Backend/3.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            parsed = json.loads(body) if body and body != "null" else {}
            if isinstance(parsed, dict) and parsed:
                normalized = _normalize_workspace_dict(parsed)
                _write_local_fallback_store(user_id, normalized)
                return JSONResponse(content=normalized)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            fallback = _read_local_fallback_store(user_id)
            if fallback:
                return JSONResponse(content=_normalize_workspace_dict(fallback))
            raise HTTPException(status_code=exc.code, detail=f"Database read error: {exc.reason}") from exc
    except Exception:
        pass

    fallback = _read_local_fallback_store(user_id)
    return JSONResponse(content=_normalize_workspace_dict(fallback) if fallback else {})


@app.put("/api/db/{user_id}")
async def api_put_user_db(user_id: str, request: Request) -> JSONResponse:
    """Server-side write bridge to Firebase Realtime Database."""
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
    _normalize_workspace_dict(record_payload)

    if len(record_payload["accounts"]) == 0:
        record_payload["accounts"] = [
            {
                "id": "acc_primary",
                "name": "DCT Primary Account",
                "type": "PERSONAL CAPITAL",
                "currency": "USD",
                "startingCapital": 0.0,
                "riskPercent": 1.0,
                "targetEnabled": True,
                "growthTarget": 1000.0,
                "drawdownEnabled": True,
                "maxDrawdownGuard": 10.0,
            }
        ]

    _write_local_fallback_store(user_id, record_payload)

    url = f"{FIREBASE_RTDB_URL}/users/{user_id}.json"
    try:
        encoded = json.dumps(record_payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=encoded,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "DCT-Journal-Backend/3.0",
            },
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            parsed = json.loads(body) if body and body != "null" else {}
            return JSONResponse(content=parsed if isinstance(parsed, dict) else record_payload)
    except Exception:
        return JSONResponse(content=record_payload)


@app.post("/api/import/parse")
async def api_import_parse(
    file: Optional[UploadFile] = File(None),
    rawText: str = Form(""),
    defaultPair: str = Form("NAS100"),
    accountId: str = Form("acc_primary"),
    accountBalance: float = Form(0.0),
    riskPercent: float = Form(1.0),
    defaultMarket: str = Form("Forex / CFD / Futures"),
) -> JSONResponse:
    """Parse trades from uploaded files (DOCX, XLSX, CSV, PDF, TXT, JSON) or raw journal text."""
    combined_text = rawText or ""
    if file is not None and file.filename:
        raw_bytes = await file.read()
        extracted = extract_text_from_file(file.filename, raw_bytes)
        combined_text = f"{extracted}\n{combined_text}".strip()

    trades = parse_trade_text(
        raw_text=combined_text,
        default_pair=defaultPair,
        account_id=accountId,
        account_balance=accountBalance,
        risk_pct=riskPercent,
        default_market=defaultMarket,
    )
    metrics = compute_performance_metrics(
        trades=trades,
        starting_capital=accountBalance,
        risk_pct=riskPercent,
    )
    return JSONResponse(
        content={
            "ok": True,
            "count": len(trades),
            "trades": trades,
            "metrics": metrics,
        }
    )


@app.post("/api/analytics/metrics")
def api_analytics_metrics(payload: AnalyticsRequest) -> JSONResponse:
    """Compute quantitative performance metrics, equity curve, and session stats."""
    metrics = compute_performance_metrics(
        trades=payload.trades,
        starting_capital=payload.startingCapital,
        risk_pct=payload.riskPercent,
    )
    return JSONResponse(content={"ok": True, "metrics": metrics})


@app.get("/api/tradingview/image/{snap_id}")
def api_proxy_tradingview_image(snap_id: str) -> Response:
    """Proxy TradingView snapshot PNG images cleanly without cross-origin restrictions."""
    cleaned = re.sub(r"[^a-zA-Z0-9]", "", snap_id)
    if not re.fullmatch(r"[a-zA-Z0-9]{7,8}", cleaned):
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot ID")

    img_url = resolve_tradingview_image_url(cleaned)
    req = urllib.request.Request(
        img_url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; DCT-Journal/3.0)",
            "Accept": "image/png,image/*,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            img_bytes = resp.read()
            content_type = resp.headers.get("Content-Type", "image/png")
            return Response(
                content=img_bytes,
                media_type=content_type,
                headers={"Cache-Control": "public, max-age=86400, s-maxage=86400"},
            )
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"TradingView snapshot unavailable: {exc}") from exc


def _serve_spa_index() -> Response:
    index_path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path, media_type="text/html")
    return HTMLResponse(
        content="<h1>DCT Performance Summary &amp; Trading Journal</h1><p>index.html not found.</p>",
        status_code=404,
    )


@app.get("/", include_in_schema=False)
def serve_root() -> Response:
    """Serve the primary single-page application."""
    return _serve_spa_index()


@app.get("/{full_path:path}", include_in_schema=False)
def serve_spa_fallback(full_path: str) -> Response:
    """Fallback route so frontend paths resolve cleanly without vercel.json internal rewrites."""
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    return _serve_spa_index()
