"""
D Capital Traders (DCT) — FastAPI Backend, Google OAuth & TradingView Snapshot API
Serves the single-page web application, verifies Google Identity tokens,
syncs user data cleanly, and resolves/proxies TradingView /x/ snapshot images
across Android, iPhone (iOS Safari), Tablet, iPad, MacBook, and Desktop.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from quant import (
    compute_portfolio_metrics,
    extract_text_from_file,
    parse_trade_text,
    resolve_tradingview_image_url,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FIREBASE_RTDB_URL = "https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app"
GOOGLE_CLIENT_ID = "1051027021953-tsr6ussnsodgoujgcbrnbe6k4hvd0ajl.apps.googleusercontent.com"

app = FastAPI(
    title="D Capital Traders (DCT) — Performance Summary & Trading Journal API",
    version="3.3.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _sanitize_user_key(raw_key: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "_", (raw_key or "").strip().lower())
    if not cleaned:
        raise HTTPException(status_code=400, detail="Invalid user key.")
    return cleaned


# ==================== PYDANTIC REQUEST MODELS ====================
class GoogleAuthPayload(BaseModel):
    credential: str = ""
    accessToken: str = ""


class ParseTextPayload(BaseModel):
    rawText: str = ""
    startingCapital: float = 0.0
    riskPercent: float = 1.0
    accountId: str = "acc_primary"


class AnalyticsPayload(BaseModel):
    startingCapital: float = 0.0
    riskPercent: float = 1.0
    growthTarget: float = 1000.0
    maxDrawdownGuard: float = 10.0
    trades: List[Dict[str, Any]] = Field(default_factory=list)


# ==================== HEALTH & ROOT ROUTES ====================
@app.get("/api/health")
def health_check() -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "D Capital Traders (DCT) API",
        "firebaseConnected": True,
        "googleClientConfigured": bool(GOOGLE_CLIENT_ID),
    }


def _serve_spa_index() -> Response:
    index_path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(
            index_path,
            media_type="text/html",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
    return HTMLResponse("<h1>DCT Performance Summary &amp; Trading Journal</h1>", status_code=200)


@app.get("/", response_class=HTMLResponse)
def serve_root() -> Response:
    return _serve_spa_index()


# ==================== GOOGLE OAUTH VERIFICATION ====================
@app.post("/api/auth/google")
def verify_google_login(payload: GoogleAuthPayload) -> JSONResponse:
    if not payload.credential and not payload.accessToken:
        raise HTTPException(status_code=400, detail="Missing Google OAuth token.")

    try:
        with httpx.Client(timeout=10.0) as client:
            if payload.credential:
                resp = client.get(
                    "https://oauth2.googleapis.com/tokeninfo",
                    params={"id_token": payload.credential},
                )
                if resp.status_code != 200:
                    raise HTTPException(status_code=401, detail="Invalid Google ID token.")
                data = resp.json()
                if data.get("aud") != GOOGLE_CLIENT_ID:
                    raise HTTPException(status_code=401, detail="Google Client ID mismatch.")
            else:
                resp = client.get(
                    "https://www.googleapis.com/oauth2/v3/userinfo",
                    headers={"Authorization": f"Bearer {payload.accessToken}"},
                )
                if resp.status_code != 200:
                    raise HTTPException(status_code=401, detail="Invalid Google access token.")
                data = resp.json()

        email = data.get("email", "")
        if not email:
            raise HTTPException(status_code=401, detail="Google account email not found.")

        profile = {
            "id": "user_" + re.sub(r"[^a-z0-9]", "_", email.lower()),
            "email": email,
            "name": data.get("name") or email.split("@")[0],
            "picture": data.get("picture", ""),
        }
        return JSONResponse({"status": "authenticated", "profile": profile})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Google verification error: {exc}") from exc


# ==================== SERVER DATABASE PROXY ====================
@app.get("/api/db/{user_key}")
def get_user_workspace_from_db(user_key: str) -> JSONResponse:
    safe_key = _sanitize_user_key(user_key)
    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.get(f"{FIREBASE_RTDB_URL}/users/{safe_key}.json")
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail="Database read failed.")
            data = resp.json()
            return JSONResponse(data if isinstance(data, dict) else {})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Database connection error: {exc}") from exc


@app.put("/api/db/{user_key}")
async def save_user_workspace_to_db(user_key: str, request: Request) -> JSONResponse:
    safe_key = _sanitize_user_key(user_key)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="Payload must be a JSON object.")
        with httpx.Client(timeout=12.0) as client:
            resp = client.put(f"{FIREBASE_RTDB_URL}/users/{safe_key}.json", json=body)
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail="Database write failed.")
            return JSONResponse({"status": "saved", "userKey": safe_key})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Database save error: {exc}") from exc


# ==================== MULTI-FORMAT FILE & JOURNAL PARSER ====================
@app.post("/api/journal/parse-text")
def api_parse_journal_text(payload: ParseTextPayload) -> JSONResponse:
    trades = parse_trade_text(
        raw_text=payload.rawText,
        starting_capital=payload.startingCapital,
        risk_percent=payload.riskPercent,
        account_id=payload.accountId,
    )
    return JSONResponse({"count": len(trades), "trades": trades})


@app.post("/api/journal/import-file")
async def api_import_journal_file(
    file: UploadFile = File(...),
    startingCapital: float = 0.0,
    riskPercent: float = 1.0,
    accountId: str = "acc_primary",
) -> JSONResponse:
    filename = file.filename or "upload.txt"
    content = await file.read()
    extracted_text = extract_text_from_file(filename, content)
    trades = parse_trade_text(
        raw_text=extracted_text,
        starting_capital=startingCapital,
        risk_percent=riskPercent,
        account_id=accountId,
    )
    return JSONResponse(
        {
            "filename": filename,
            "extractedLength": len(extracted_text),
            "count": len(trades),
            "trades": trades,
        }
    )


# ==================== QUANTITATIVE PORTFOLIO ANALYTICS ====================
@app.post("/api/analytics/summary")
def api_portfolio_summary(payload: AnalyticsPayload) -> JSONResponse:
    metrics = compute_portfolio_metrics(
        trades=payload.trades,
        starting_capital=payload.startingCapital,
        risk_percent=payload.riskPercent,
        growth_target=payload.growthTarget,
        max_drawdown_guard=payload.maxDrawdownGuard,
    )
    return JSONResponse(metrics)


# ==================== TRADINGVIEW SNAPSHOT RESOLVER & MULTI-DEVICE IMAGE PROXY ====================
@app.get("/api/tradingview/resolve")
def api_resolve_tradingview_url(url: str = "") -> JSONResponse:
    img_url = resolve_tradingview_image_url(url)
    if not img_url:
        raise HTTPException(status_code=400, detail="Valid TradingView /x/ snapshot link required.")
    return JSONResponse({"originalUrl": url, "imageUrl": img_url})


def _extract_og_image_from_html(html_text: str) -> str:
    if not html_text:
        return ""
    patterns = [
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
    ]
    for pat in patterns:
        match = re.search(pat, html_text, re.IGNORECASE)
        if match:
            candidate = match.group(1).strip()
            if candidate.startswith("http"):
                return candidate
    return ""


@app.get("/api/tradingview/image/{snap_id}")
def api_proxy_tradingview_image(snap_id: str) -> Response:
    """
    Fetches and streams TradingView snapshot images from same-origin to bypass
    iOS Safari / iPadOS / macOS Safari ITP, Referer blocks, and mobile ISP S3 issues.
    Supports lowercase/uppercase S3 folders and OpenGraph meta extraction fallback.
    """
    if not re.match(r"^[a-zA-Z0-9]{6,16}$", snap_id):
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot ID.")

    lower_dir = snap_id[0].lower()
    exact_dir = snap_id[0]
    candidate_urls = [
        f"https://s3.tradingview.com/snapshots/{lower_dir}/{snap_id}.png",
    ]
    if exact_dir != lower_dir:
        candidate_urls.append(f"https://s3.tradingview.com/snapshots/{exact_dir}/{snap_id}.png")
    candidate_urls.append(f"https://s3.tradingview.com/snapshots/{lower_dir}/{snap_id}.jpg")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/png,image/*,*/*;q=0.8",
    }

    try:
        with httpx.Client(timeout=12.0, follow_redirects=True) as client:
            for s3_url in candidate_urls:
                resp = client.get(s3_url, headers=headers)
                if resp.status_code == 200 and resp.content and len(resp.content) > 256:
                    content_type = resp.headers.get("content-type", "image/png")
                    if "text/html" not in content_type.lower():
                        return Response(
                            content=resp.content,
                            media_type=content_type,
                            headers={
                                "Cache-Control": "public, max-age=86400, s-maxage=86400",
                                "Access-Control-Allow-Origin": "*",
                            },
                        )

            # Fallback: fetch TradingView share page and extract canonical og:image URL
            share_resp = client.get(
                f"https://www.tradingview.com/x/{snap_id}/",
                headers={
                    "User-Agent": headers["User-Agent"],
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )
            if share_resp.status_code == 200 and share_resp.text:
                og_img_url = _extract_og_image_from_html(share_resp.text)
                if og_img_url:
                    img_resp = client.get(og_img_url, headers=headers)
                    if img_resp.status_code == 200 and img_resp.content and len(img_resp.content) > 256:
                        content_type = img_resp.headers.get("content-type", "image/png")
                        return Response(
                            content=img_resp.content,
                            media_type=content_type,
                            headers={
                                "Cache-Control": "public, max-age=86400, s-maxage=86400",
                                "Access-Control-Allow-Origin": "*",
                            },
                        )

            raise HTTPException(status_code=404, detail="TradingView snapshot not found.")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Snapshot proxy error: {exc}") from exc


# ==================== SPA CATCH-ALL ROUTE ====================
@app.get("/{full_path:path}", response_class=HTMLResponse)
def catch_all_spa(full_path: str) -> Response:
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found.")
    return _serve_spa_index()
