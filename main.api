"""
FastAPI Backend for D Capital Traders (DCT) Performance Summary & Trading Journal
--------------------------------------------------------------------------------
Provides:
1. Direct Google OAuth Access Token Verification & User Profile Resolution (/api/auth/google)
2. Server-side TradingView Snapshot Proxy & Og:Image Fallback (/api/tradingview/image/{snap_id})
   so snapshots load reliably on iOS Safari, iPadOS, Android, MacBook, and Desktop.
3. Multi-format file upload & extraction endpoint (DOCX, XLSX, PDF, CSV, TXT, JSON)
4. Realtime user workspace persistence endpoint synced with Firebase Realtime Database
5. Single-file HTML frontend serving
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from quant import extract_text_from_file, parse_trade_text

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "dct_server_data"
DATA_DIR.mkdir(exist_ok=True)

FIREBASE_RTDB_URL = "https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app"
GOOGLE_CLIENT_ID = "1051027021953-tsr6ussnsodgoujgcbrnbe6k4hvd0ajl.apps.googleusercontent.com"

app = FastAPI(title="DCT Trading Journal API", version="4.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _safe_user_key(user_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", user_id)[:120]


def _user_file_path(user_id: str) -> Path:
    return DATA_DIR / f"{_safe_user_key(user_id)}.json"


def _fetch_bytes(url: str, referer: str = "https://www.tradingview.com/") -> tuple[bytes, str] | None:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
            ),
            "Referer": referer,
            "Accept": "image/avif,image/webp,image/apng,image/png,image/*,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            if resp.status == 200:
                data = resp.read()
                ctype = resp.headers.get("Content-Type", "image/png")
                if data and ctype.startswith("image/"):
                    return data, ctype
    except Exception:
        return None
    return None


@app.get("/")
def serve_frontend() -> FileResponse:
    index_path = BASE_DIR / "index.html"
    if index_path.exists():
        return FileResponse(index_path)
    alt_path = BASE_DIR / "DCT Performance Summary & Trading Journal (14).html"
    if alt_path.exists():
        return FileResponse(alt_path)
    raise HTTPException(status_code=404, detail="index.html not found")


@app.post("/api/auth/google")
def api_verify_google_profile(payload: Dict[str, Any]) -> JSONResponse:
    access_token = str(payload.get("accessToken", "")).strip()
    if not access_token:
        raise HTTPException(status_code=400, detail="Missing Google access token")

    req = urllib.request.Request(
        "https://www.googleapis.com/oauth2/v3/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            profile = json.loads(resp.read().decode("utf-8"))
            if not profile.get("email"):
                raise HTTPException(status_code=401, detail="Invalid Google profile")
            return JSONResponse(
                {
                    "ok": True,
                    "clientId": GOOGLE_CLIENT_ID,
                    "profile": {
                        "sub": profile.get("sub", ""),
                        "email": profile.get("email", ""),
                        "name": profile.get("name") or profile.get("given_name") or "DCT Trader",
                        "given_name": profile.get("given_name", ""),
                        "family_name": profile.get("family_name", ""),
                        "picture": profile.get("picture", ""),
                    },
                }
            )
    except urllib.error.HTTPError as exc:
        raise HTTPException(status_code=401, detail=f"Google OAuth verification failed: {exc.code}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Google userinfo unreachable: {exc}")


@app.get("/api/tradingview/image/{snap_id}")
def api_proxy_tradingview_image(snap_id: str) -> Response:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", snap_id)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{6,16}", cleaned):
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot ID")

    # 1. Primary S3 PNG snapshot URL
    first_char = cleaned[0].lower()
    primary_png = f"https://s3.tradingview.com/snapshots/{first_char}/{cleaned}.png"
    fetched = _fetch_bytes(primary_png)

    # 2. Secondary S3 JPG fallback
    if not fetched:
        primary_jpg = f"https://s3.tradingview.com/snapshots/{first_char}/{cleaned}.jpg"
        fetched = _fetch_bytes(primary_jpg)

    # 3. Fallback: Parse og:image / twitter:image from TradingView snapshot share page
    if not fetched:
        share_page_url = f"https://www.tradingview.com/x/{cleaned}/"
        page_req = urllib.request.Request(
            share_page_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
                ),
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        try:
            with urllib.request.urlopen(page_req, timeout=12) as page_resp:
                html_text = page_resp.read().decode("utf-8", errors="ignore")
                og_match = re.search(
                    r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
                    html_text,
                    re.IGNORECASE,
                )
                if og_match:
                    fetched = _fetch_bytes(og_match.group(1), referer=share_page_url)
        except Exception:
            fetched = None

    if fetched:
        img_bytes, content_type = fetched
        return Response(
            content=img_bytes,
            media_type=content_type,
            headers={
                "Cache-Control": "public, max-age=86400, s-maxage=86400",
                "Access-Control-Allow-Origin": "*",
            },
        )

    raise HTTPException(status_code=404, detail="TradingView snapshot image not found")


@app.get("/api/db/{user_id}")
def api_get_user_workspace(user_id: str) -> JSONResponse:
    safe_id = _safe_user_key(user_id)
    try:
        req = urllib.request.Request(f"{FIREBASE_RTDB_URL}/users/{safe_id}.json")
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            data = json.loads(raw) if raw else None
            if isinstance(data, dict):
                _user_file_path(safe_id).write_text(json.dumps(data, indent=2), encoding="utf-8")
                return JSONResponse(data)
    except Exception:
        pass

    fp = _user_file_path(safe_id)
    if fp.exists():
        return JSONResponse(json.loads(fp.read_text(encoding="utf-8")))
    return JSONResponse({})


@app.post("/api/db/{user_id}")
def api_save_user_workspace(user_id: str, payload: Dict[str, Any]) -> JSONResponse:
    safe_id = _safe_user_key(user_id)
    serialized = json.dumps(payload, indent=2)
    _user_file_path(safe_id).write_text(serialized, encoding="utf-8")

    firebase_synced = False
    try:
        req = urllib.request.Request(
            f"{FIREBASE_RTDB_URL}/users/{safe_id}.json",
            data=serialized.encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            firebase_synced = resp.status == 200
    except Exception:
        firebase_synced = False

    return JSONResponse({"ok": True, "firebaseSynced": firebase_synced})


@app.post("/api/import/file")
async def api_import_file(file: UploadFile = File(...), starting_capital: float = 0.0, risk_percent: float = 1.0) -> JSONResponse:
    content = await file.read()
    extracted_text = extract_text_from_file(file.filename or "upload.txt", content)
    trades = parse_trade_text(extracted_text, starting_capital=starting_capital, risk_percent=risk_percent)
    return JSONResponse({"ok": True, "filename": file.filename, "count": len(trades), "trades": trades})


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port)
