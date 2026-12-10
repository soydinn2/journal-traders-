"""
D Capital Traders (DCT) — FastAPI Backend & TradingView Snapshot API
Provides:
  - Google OAuth 2.0 Verification & Profile Sync (/api/auth/google)
  - Firebase Realtime Database Workspace Proxy (/api/db/{user_id})
  - Cross-Device TradingView Snapshot Image Proxy & og:image Resolver (/api/tradingview/image/{snap_id})
  - Multi-Format Trade Document & Journal Parser (/api/import/parse)
  - Quantitative Analytics Engine (/api/analytics/compute)
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from quant import (
    compute_quantitative_metrics,
    parse_multi_format_bytes,
    parse_raw_journal_text,
)

FIREBASE_RTDB_URL = os.getenv(
    "FIREBASE_RTDB_URL",
    "https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app",
).rstrip("/")

GOOGLE_CLIENT_ID = os.getenv(
    "GOOGLE_CLIENT_ID",
    "1051027021953-tsr6ussnsodgoujgcbrnbe6k4hvd0ajl.apps.googleusercontent.com",
)

app = FastAPI(
    title="D Capital Traders API",
    version="2.6.0",
    description="Institutional Trading Journal, Google OAuth Sync & Quantitative Analytics Engine",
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
    idToken: Optional[str] = None


class AnalyticsRequest(BaseModel):
    startingCapital: float = 0.0
    trades: List[Dict[str, Any]] = Field(default_factory=list)


class RawImportRequest(BaseModel):
    rawText: str = ""
    defaultAccountId: str = "acc_primary"
    startingCapital: float = 0.0
    riskPercent: float = 1.0


def _sanitize_user_key(email: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]", "_", email.lower().strip())
    return f"user_{cleaned}"


@app.get("/", response_class=HTMLResponse)
async def serve_index() -> Response:
    for candidate in ("index.html", "DCT Performance Summary & Trading Journal (14).html"):
        if os.path.exists(candidate):
            return FileResponse(candidate, media_type="text/html")
    return HTMLResponse("<h1>D Capital Traders Workspace</h1>", status_code=200)


@app.get("/api/health")
async def health_check() -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "D Capital Traders API",
        "version": "2.6.0",
    }


@app.post("/api/auth/google")
async def verify_google_auth(payload: GoogleAuthRequest) -> JSONResponse:
    if not payload.accessToken and not payload.idToken:
        raise HTTPException(status_code=400, detail="Missing Google OAuth token")

    async with httpx.AsyncClient(timeout=12.0) as client:
        profile: Optional[Dict[str, Any]] = None

        if payload.accessToken:
            resp = await client.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {payload.accessToken}"},
            )
            if resp.status_code == 200:
                profile = resp.json()

        if not profile and payload.idToken:
            resp = await client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": payload.idToken},
            )
            if resp.status_code == 200:
                info = resp.json()
                if info.get("aud") == GOOGLE_CLIENT_ID:
                    profile = info

        if not profile or not profile.get("email"):
            raise HTTPException(status_code=401, detail="Unable to verify Google profile")

        user_key = _sanitize_user_key(profile["email"])
        normalized_profile = {
            "id": user_key,
            "googleSub": profile.get("sub", ""),
            "email": profile.get("email", ""),
            "name": profile.get("name") or profile.get("given_name") or profile["email"].split("@")[0],
            "given_name": profile.get("given_name", ""),
            "family_name": profile.get("family_name", ""),
            "picture": profile.get("picture", ""),
        }

        return JSONResponse({"ok": True, "userKey": user_key, "profile": normalized_profile})


@app.get("/api/db/{user_id}")
async def get_user_workspace(user_id: str) -> JSONResponse:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", user_id)
    if not safe_id:
        raise HTTPException(status_code=400, detail="Invalid user identifier")

    url = f"{FIREBASE_RTDB_URL}/users/{safe_id}.json"
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.get(url)
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Upstream database read failed")
        data = resp.json()
        return JSONResponse(data if isinstance(data, dict) else {})


@app.put("/api/db/{user_id}")
async def put_user_workspace(user_id: str, request: Request) -> JSONResponse:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", user_id)
    if not safe_id:
        raise HTTPException(status_code=400, detail="Invalid user identifier")

    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid workspace payload")

    url = f"{FIREBASE_RTDB_URL}/users/{safe_id}.json"
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.put(url, json=body)
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Upstream database write failed")
        return JSONResponse({"ok": True, "saved": True})


@app.get("/api/tradingview/image/{snap_id}")
async def proxy_tradingview_snapshot(snap_id: str) -> Response:
    """
    Cross-device resilient proxy for TradingView snapshot images.
    Resolves S3 lowercase/uppercase bucket paths or extracts og:image from TradingView's /x/ page,
    preventing Safari ITP / mobile referrer / CORS issues on Android, iPhone, iPad & Desktop.
    """
    if not re.fullmatch(r"[a-zA-Z0-9]{6,14}", snap_id):
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot ID")

    first_lower = snap_id[0].lower()
    first_upper = snap_id[0].upper()

    candidate_urls = [
        f"https://s3.tradingview.com/snapshots/{first_lower}/{snap_id}.png",
        f"https://s3.tradingview.com/snapshots/{first_upper}/{snap_id}.png",
    ]

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Referer": "https://www.tradingview.com/",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }

    async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
        for img_url in candidate_urls:
            try:
                resp = await client.get(img_url, headers=headers)
                if resp.status_code == 200 and resp.content and len(resp.content) > 256:
                    content_type = resp.headers.get("content-type", "image/png")
                    if "image" in content_type.lower():
                        return Response(
                            content=resp.content,
                            media_type=content_type,
                            headers={
                                "Cache-Control": "public, max-age=86400",
                                "Access-Control-Allow-Origin": "*",
                            },
                        )
            except Exception:
                continue

        # Fallback: scrape og:image from the TradingView share page itself
        try:
            page_resp = await client.get(
                f"https://www.tradingview.com/x/{snap_id}/",
                headers={
                    "User-Agent": headers["User-Agent"],
                    "Accept": "text/html,application/xhtml+xml",
                },
            )
            if page_resp.status_code == 200 and page_resp.text:
                og_match = re.search(
                    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                    page_resp.text,
                    re.IGNORECASE,
                )
                if not og_match:
                    og_match = re.search(
                        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                        page_resp.text,
                        re.IGNORECASE,
                    )
                if og_match and og_match.group(1):
                    og_img_url = og_match.group(1).strip()
                    img_resp = await client.get(og_img_url, headers=headers)
                    if img_resp.status_code == 200 and img_resp.content:
                        return Response(
                            content=img_resp.content,
                            media_type=img_resp.headers.get("content-type", "image/png"),
                            headers={
                                "Cache-Control": "public, max-age=86400",
                                "Access-Control-Allow-Origin": "*",
                            },
                        )
        except Exception:
            pass

    raise HTTPException(status_code=404, detail="TradingView snapshot not found")


@app.post("/api/analytics/compute")
async def api_compute_analytics(payload: AnalyticsRequest) -> JSONResponse:
    metrics = compute_quantitative_metrics(payload.trades, payload.startingCapital)
    return JSONResponse({"ok": True, "metrics": metrics})


@app.post("/api/import/parse")
async def api_parse_import(
    file: Optional[UploadFile] = File(default=None),
    rawText: Optional[str] = None,
    defaultAccountId: str = "acc_primary",
    startingCapital: float = 0.0,
    riskPercent: float = 1.0,
) -> JSONResponse:
    extracted_text = rawText or ""
    if file is not None:
        content = await file.read()
        extracted_text = parse_multi_format_bytes(file.filename or "upload.txt", content)

    trades = parse_raw_journal_text(
        extracted_text,
        default_account_id=defaultAccountId,
        starting_capital=startingCapital,
        risk_percent=riskPercent,
    )
    return JSONResponse({"ok": True, "count": len(trades), "trades": trades})
