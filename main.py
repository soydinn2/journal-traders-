"""
D Capital Traders (DCT) — FastAPI Backend & TradingView Snapshot Proxy API
Handles Google OAuth 2.0 token verification, Firebase Realtime Database REST sync,
TradingView /x/ snapshot image proxy, and multi-format journal file parsing.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, Optional

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from quant import (
    compute_portfolio_analytics,
    extract_tradingview_snap_id,
    parse_uploaded_journal_bytes,
    resolve_tradingview_image_url,
)

# Configuration & Environment Constants
GOOGLE_CLIENT_ID = os.getenv(
    "GOOGLE_CLIENT_ID",
    "1051027021953-tsr6ussnsodgoujgcbrnbe6k4hvd0ajl.apps.googleusercontent.com",
)
FIREBASE_RTDB_URL = os.getenv(
    "FIREBASE_RTDB_URL",
    "https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app",
).rstrip("/")

app = FastAPI(
    title="D Capital Traders (DCT) Journal API",
    version="2.2.0",
    description="Institutional Trading Journal, TradingView Snapshot Proxy & Analytics Engine",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class GoogleAuthPayload(BaseModel):
    credential: Optional[str] = None
    accessToken: Optional[str] = None


class TradingViewResolvePayload(BaseModel):
    url: str


def sanitize_user_key(email: str) -> str:
    return "user_" + re.sub(r"[^a-z0-9]", "_", email.lower().strip())


@app.get("/")
async def serve_frontend_root():
    """Serve the single-page DCT web application if index.html is present."""
    for candidate in ("index.html", "DCT Performance Summary & Trading Journal (14).html"):
        if os.path.exists(candidate):
            return FileResponse(candidate, media_type="text/html")
    return JSONResponse({"status": "ok", "service": "D Capital Traders API"})


@app.get("/api/health")
async def health_check() -> Dict[str, Any]:
    return {
        "status": "healthy",
        "service": "DCT Performance Summary & Trading Journal",
        "rtdb": FIREBASE_RTDB_URL,
    }


@app.post("/api/auth/google")
async def verify_google_oauth(payload: GoogleAuthPayload) -> Dict[str, Any]:
    """
    Verifies a Google Identity Services ID token or OAuth 2.0 access token
    and returns the canonical trader profile.
    """
    async with httpx.AsyncClient(timeout=12.0) as client:
        profile_data: Optional[Dict[str, Any]] = None

        if payload.accessToken:
            resp = await client.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {payload.accessToken}"},
            )
            if resp.status_code == 200:
                profile_data = resp.json()

        elif payload.credential:
            resp = await client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": payload.credential},
            )
            if resp.status_code == 200:
                token_info = resp.json()
                if token_info.get("aud") == GOOGLE_CLIENT_ID:
                    profile_data = token_info

        if not profile_data or not profile_data.get("email"):
            raise HTTPException(status_code=401, detail="Invalid Google OAuth token")

        email = str(profile_data["email"])
        return {
            "authenticated": True,
            "userKey": sanitize_user_key(email),
            "profile": {
                "email": email,
                "name": profile_data.get("name") or email.split("@")[0],
                "picture": profile_data.get("picture", ""),
                "sub": profile_data.get("sub", ""),
            },
        }


@app.get("/api/db/{user_key}")
async def read_user_workspace(user_key: str) -> Dict[str, Any]:
    """Reads the user's persisted accounts, trades, and settings from Firebase RTDB."""
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "", user_key)
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.get(f"{FIREBASE_RTDB_URL}/users/{safe_key}.json")
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Unable to reach Realtime Database")
        data = resp.json()
        return data if isinstance(data, dict) else {}


@app.put("/api/db/{user_key}")
async def write_user_workspace(user_key: str, request: Request) -> Dict[str, Any]:
    """Persists updated trades, custom tickers, and account parameters to Firebase RTDB."""
    safe_key = re.sub(r"[^a-zA-Z0-9_-]", "", user_key)
    body = await request.json()
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.put(f"{FIREBASE_RTDB_URL}/users/{safe_key}.json", json=body)
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Failed to persist data to Realtime Database")
        return {"saved": True, "userKey": safe_key}


@app.post("/api/tradingview/resolve")
async def resolve_tradingview_url(payload: TradingViewResolvePayload) -> Dict[str, Any]:
    """Resolves a TradingView /x/ snapshot link to its direct CDN image URL."""
    snap_id = extract_tradingview_snap_id(payload.url)
    image_url = resolve_tradingview_image_url(payload.url)
    return {
        "originalUrl": payload.url,
        "snapId": snap_id,
        "imageUrl": image_url,
    }


@app.get("/api/tradingview/image/{snap_id}")
async def proxy_tradingview_image(snap_id: str) -> Response:
    """
    Proxies TradingView snapshot images across multiple official endpoints so
    mobile Safari (iOS/iPadOS), Android Chrome, macOS Safari, and Desktop browsers
    never fail due to cross-origin Referer or ISP restrictions.
    """
    if not re.fullmatch(r"[a-zA-Z0-9]{7,12}", snap_id):
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot ID")

    first_char = snap_id[0].lower()
    candidate_urls = [
        f"https://s3.tradingview.com/snapshots/{first_char}/{snap_id}.png",
        f"https://www.tradingview.com/i/{snap_id}/",
    ]
    browser_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }

    async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
        for url in candidate_urls:
            try:
                resp = await client.get(url, headers=browser_headers)
                ctype = resp.headers.get("content-type", "")
                if resp.status_code == 200 and ctype.startswith("image/") and len(resp.content) > 256:
                    return Response(
                        content=resp.content,
                        media_type=ctype,
                        headers={
                            "Cache-Control": "public, max-age=86400",
                            "Access-Control-Allow-Origin": "*",
                        },
                    )
            except httpx.HTTPError:
                continue

        # Final server-side fallback: inspect og:image metadata on the snapshot page
        try:
            page_resp = await client.get(
                f"https://www.tradingview.com/x/{snap_id}/",
                headers={"User-Agent": browser_headers["User-Agent"]},
            )
            if page_resp.status_code == 200:
                og_match = re.search(
                    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                    page_resp.text,
                    re.IGNORECASE,
                )
                if og_match:
                    og_img_url = og_match.group(1)
                    img_resp = await client.get(og_img_url, headers=browser_headers)
                    ctype = img_resp.headers.get("content-type", "image/png")
                    if img_resp.status_code == 200 and len(img_resp.content) > 256:
                        return Response(
                            content=img_resp.content,
                            media_type=ctype if ctype.startswith("image/") else "image/png",
                            headers={
                                "Cache-Control": "public, max-age=86400",
                                "Access-Control-Allow-Origin": "*",
                            },
                        )
        except httpx.HTTPError:
            pass

    raise HTTPException(status_code=404, detail="TradingView snapshot image not found")


@app.post("/api/import/file")
async def import_journal_file(
    file: UploadFile = File(...),
    starting_capital: float = 0.0,
    risk_percent: float = 1.0,
) -> Dict[str, Any]:
    """
    Parses uploaded .docx, .xlsx, .csv, .pdf, .txt, or .json trading logs
    and extracts structured trades along with TradingView /x/ snapshot links.
    """
    raw_bytes = await file.read()
    filename = file.filename or "upload.txt"
    trades = parse_uploaded_journal_bytes(
        raw_bytes=raw_bytes,
        filename=filename,
        starting_capital=starting_capital,
        risk_percent=risk_percent,
    )
    return {
        "filename": filename,
        "count": len(trades),
        "trades": trades,
    }


@app.post("/api/analytics/summary")
async def compute_summary_endpoint(request: Request) -> Dict[str, Any]:
    """Server-side quantitative performance & drawdown calculation."""
    payload = await request.json()
    trades = payload.get("trades", [])
    starting_capital = float(payload.get("startingCapital", 0.0))
    return compute_portfolio_analytics(trades=trades, starting_capital=starting_capital)
