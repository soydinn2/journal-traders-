"""
DCT Journal — FastAPI Backend & Cloud Sync Gateway (main.py / Main.py)
======================================================================
Handles:
1. Serving the single-file DCT Journal web application reliably on Vercel & local servers.
2. Cross-device vault synchronization with Firebase Realtime Database
   (https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app/).
3. Google OAuth 2.0 ID Token / Access Token verification.
4. TradingView snapshot image proxy (/api/tv-image/{snap_id}.png) to bypass hotlink/CORS issues.
5. Quantitative performance analytics powered by quant.py.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

try:
    from quant import analyze_account_performance
except Exception:
    analyze_account_performance = None  # type: ignore

# ==============================================================================
# CONFIGURATION CONSTANTS
# ==============================================================================
GOOGLE_CLIENT_ID = "1051027021953-tsr6ussnsodgoujgcbrnbe6k4hvd0ajl.apps.googleusercontent.com"
FIREBASE_RTDB_URL = "https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app/".rstrip("/")

# In-memory fallback cache for local development or temporary upstream latency
LOCAL_VAULT_CACHE: Dict[str, Dict[str, Any]] = {}

app = FastAPI(
    title="D CAPITAL TRADERS | DCT Journal API",
    description="Quantitative Trading Journal Sync, TradingView Proxy & Analytics Engine",
    version="3.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==============================================================================
# HELPER UTILITIES
# ==============================================================================
def sanitize_db_key(raw_key: str) -> str:
    """Sanitize user identifier into a safe Firebase Realtime Database key."""
    cleaned = re.sub(r"[.#$\[\]/]", "_", str(raw_key or "default").strip().lower())
    cleaned = re.sub(r"[^a-z0-9_-]", "_", cleaned)
    return cleaned or "default"


def count_total_trades(vault_data: Dict[str, Any]) -> int:
    """Count total trades across all accounts in a vault dictionary."""
    accounts = vault_data.get("accounts", [])
    if isinstance(accounts, dict):
        accounts = list(accounts.values())
    if not isinstance(accounts, list):
        return 0
    total = 0
    for acc in accounts:
        if isinstance(acc, dict):
            trades = acc.get("trades", [])
            if isinstance(trades, dict):
                total += len(trades)
            elif isinstance(trades, list):
                total += len(trades)
    return total


def http_json_request(
    url: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 8.0,
) -> Optional[Any]:
    """Execute an HTTP JSON request using Python standard library urllib."""
    req_headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)

    data_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method)

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_body = response.read().decode("utf-8")
            return json.loads(raw_body) if raw_body else None
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, TimeoutError):
        return None


def find_frontend_html() -> Optional[Path]:
    """Locate the main HTML file across Vercel Lambda and local project directories."""
    search_dirs: List[Path] = [BASE_DIR]
    if BASE_DIR.name == "api":
        search_dirs.append(BASE_DIR.parent)
    cwd = Path.cwd()
    if cwd not in search_dirs and str(cwd) not in {"/", "/var"}:
        search_dirs.append(cwd)

    preferred_names = [
        "index.html",
        "DCT Journal Web Application (18) (2).html",
        "dct_journal.html",
    ]
    ignored_dirs = {".git", ".vercel", "node_modules", "__pycache__", ".venv", "venv"}

    # 1. Direct lookup for preferred filenames
    for directory in search_dirs:
        try:
            if not directory.is_dir():
                continue
            for name in preferred_names:
                candidate = directory / name
                if candidate.is_file():
                    return candidate
        except OSError:
            continue

    # 2. Top-level wildcard scan (choose largest HTML file if multiple exist)
    for directory in search_dirs:
        try:
            if not directory.is_dir():
                continue
            html_files = sorted(
                [p for p in directory.glob("*.html") if p.is_file()],
                key=lambda p: p.stat().st_size,
                reverse=True,
            )
            if html_files:
                return html_files[0]
        except OSError:
            continue

    # 3. Recursive fallback scan inside deployment bundle only
    for directory in search_dirs:
        try:
            if not directory.is_dir():
                continue
            recursive_html = [
                p
                for p in directory.rglob("*.html")
                if p.is_file() and not any(part in ignored_dirs for part in p.parts)
            ]
            if recursive_html:
                recursive_html.sort(key=lambda p: p.stat().st_size, reverse=True)
                return recursive_html[0]
        except OSError:
            continue

    return None


# ==============================================================================
# FRONTEND & HEALTH ROUTES
# ==============================================================================
@app.get("/", response_class=HTMLResponse)
@app.get("/index.html", response_class=HTMLResponse)
async def serve_frontend() -> HTMLResponse:
    """Serve the DCT Journal single-file web application."""
    html_path = find_frontend_html()
    if not html_path:
        return HTMLResponse(
            content="<h1>DCT Journal</h1><p>Frontend HTML file not found in deployment root.</p>",
            status_code=404,
        )
    content = html_path.read_text(encoding="utf-8")
    return HTMLResponse(content=content, status_code=200)


@app.get("/api/health")
async def health_check() -> JSONResponse:
    """Return service health and integration configuration status."""
    html_found = find_frontend_html()
    return JSONResponse(
        content={
            "status": "ok",
            "service": "DCT Journal API",
            "frontend_file": html_found.name if html_found else None,
            "firebase_rtdb": FIREBASE_RTDB_URL,
            "google_client_configured": bool(GOOGLE_CLIENT_ID),
            "timestamp": int(time.time() * 1000),
        }
    )


# ==============================================================================
# GOOGLE OAUTH TOKEN VERIFICATION
# ==============================================================================
@app.post("/api/auth/verify-google")
async def verify_google_token(request: Request) -> JSONResponse:
    """Verify Google ID token or OAuth access token against Google servers."""
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON request body") from exc

    id_token = body.get("id_token")
    access_token = body.get("access_token")

    if id_token:
        verify_url = f"https://oauth2.googleapis.com/tokeninfo?id_token={urllib.parse.quote(str(id_token))}"
        info = http_json_request(verify_url, method="GET")
        if not info or info.get("aud") != GOOGLE_CLIENT_ID:
            raise HTTPException(status_code=401, detail="Invalid or unauthorized Google ID token")
        return JSONResponse(
            content={
                "verified": True,
                "sub": info.get("sub"),
                "email": info.get("email"),
                "name": info.get("name") or info.get("given_name") or "Trader",
                "picture": info.get("picture", ""),
            }
        )

    if access_token:
        info = http_json_request(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            method="GET",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if not info or not info.get("sub"):
            raise HTTPException(status_code=401, detail="Invalid Google access token")
        return JSONResponse(
            content={
                "verified": True,
                "sub": info.get("sub"),
                "email": info.get("email"),
                "name": info.get("name") or info.get("given_name") or "Trader",
                "picture": info.get("picture", ""),
            }
        )

    raise HTTPException(status_code=400, detail="Missing id_token or access_token")


# ==============================================================================
# VAULT CLOUD SYNCHRONIZATION (FIREBASE RTDB MIRROR)
# ==============================================================================
@app.get("/api/sync/{user_key}")
async def get_synced_vault(user_key: str) -> JSONResponse:
    """Retrieve the latest trader vault from Firebase RTDB or local fallback cache."""
    safe_key = sanitize_db_key(user_key)
    rtdb_url = f"{FIREBASE_RTDB_URL}/users/{urllib.parse.quote(safe_key)}.json"

    remote_data = http_json_request(rtdb_url, method="GET")
    if isinstance(remote_data, dict):
        LOCAL_VAULT_CACHE[safe_key] = remote_data
        return JSONResponse(content=remote_data)

    cached = LOCAL_VAULT_CACHE.get(safe_key)
    if cached:
        return JSONResponse(content=cached)

    return JSONResponse(content={}, status_code=200)


@app.post("/api/sync/{user_key}")
async def save_synced_vault(user_key: str, request: Request) -> JSONResponse:
    """Persist the trader vault to Firebase RTDB with conflict protection."""
    safe_key = sanitize_db_key(user_key)
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload must be a JSON object")

    incoming_updated = int(payload.get("updatedAt") or 0)
    incoming_trades = count_total_trades(payload)

    rtdb_user_url = f"{FIREBASE_RTDB_URL}/users/{urllib.parse.quote(safe_key)}.json"
    existing = http_json_request(rtdb_user_url, method="GET")

    if isinstance(existing, dict):
        existing_updated = int(existing.get("updatedAt") or 0)
        existing_trades = count_total_trades(existing)
        if existing_updated > incoming_updated and existing_trades >= incoming_trades:
            LOCAL_VAULT_CACHE[safe_key] = existing
            return JSONResponse(content={"status": "kept_newer_remote", "data": existing})

    payload["sub"] = safe_key
    if not payload.get("updatedAt"):
        payload["updatedAt"] = int(time.time() * 1000)

    LOCAL_VAULT_CACHE[safe_key] = payload
    saved = http_json_request(rtdb_user_url, method="PUT", payload=payload)

    email_key = sanitize_db_key(payload.get("emailKey") or payload.get("email") or "")
    if email_key and email_key != "default" and email_key != safe_key:
        rtdb_email_url = f"{FIREBASE_RTDB_URL}/users_by_email/{urllib.parse.quote(email_key)}.json"
        http_json_request(rtdb_email_url, method="PUT", payload=payload)

    return JSONResponse(
        content={
            "status": "synced" if saved is not None else "cached_locally",
            "user_key": safe_key,
            "updatedAt": payload["updatedAt"],
        }
    )


# ==============================================================================
# QUANTITATIVE ANALYTICS ENDPOINT
# ==============================================================================
@app.post("/api/quant/analyze")
async def analyze_quant_metrics(request: Request) -> JSONResponse:
    """Compute institutional trading metrics using quant.py."""
    if analyze_account_performance is None:
        raise HTTPException(status_code=503, detail="Quantitative module unavailable")

    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc

    account = body.get("account", body)
    market_filter = str(body.get("market", "ALL")).upper()
    if market_filter not in {"ALL", "FOREX", "CRYPTO", "STOCK"}:
        market_filter = "ALL"

    try:
        metrics = analyze_account_performance(account=account, market_filter=market_filter)
        return JSONResponse(content=metrics)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Quantitative calculation error: {exc}") from exc


# ==============================================================================
# TRADINGVIEW SNAPSHOT PROXY
# ==============================================================================
@app.get("/api/tv-image/{snap_id}.png")
@app.get("/api/tv-image/{snap_id}")
async def proxy_tradingview_snapshot(snap_id: str) -> Response:
    """Fetch a TradingView snapshot PNG cleanly for in-app chart previews."""
    clean_id = re.sub(r"[^A-Za-z0-9_-]", "", snap_id)
    if not clean_id or len(clean_id) > 32:
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot ID")

    first_char = clean_id[0].lower()
    s3_url = f"https://s3.tradingview.com/snapshots/{first_char}/{clean_id}.png"
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; DCTJournal/3.1)",
        "Referer": "https://www.tradingview.com/",
    }

    try:
        req = urllib.request.Request(s3_url, headers=headers)
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            img_bytes = resp.read()
            content_type = resp.headers.get("Content-Type", "image/png")
            return Response(
                content=img_bytes,
                media_type=content_type,
                headers={"Cache-Control": "public, max-age=86400"},
            )
    except Exception:
        try:
            page_url = f"https://www.tradingview.com/x/{clean_id}/"
            page_req = urllib.request.Request(page_url, headers=headers)
            with urllib.request.urlopen(page_req, timeout=8.0) as page_resp:
                html = page_resp.read().decode("utf-8", errors="ignore")
                og_match = re.search(r'property="og:image"\s+content="([^"]+)"', html)
                if og_match:
                    img_req = urllib.request.Request(og_match.group(1), headers=headers)
                    with urllib.request.urlopen(img_req, timeout=8.0) as img_resp:
                        return Response(
                            content=img_resp.read(),
                            media_type="image/png",
                            headers={"Cache-Control": "public, max-age=86400"},
                        )
        except Exception as exc:
            raise HTTPException(status_code=404, detail="TradingView snapshot unavailable") from exc

    raise HTTPException(status_code=404, detail="TradingView snapshot not found")


@app.get("/{full_path:path}", response_class=HTMLResponse)
async def serve_spa_fallback(full_path: str) -> HTMLResponse:
    """Fallback route so non-API paths serve the DCT Journal frontend instead of 404."""
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    return await serve_frontend()


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Return structured JSON diagnostics instead of an opaque 500 error."""
    return JSONResponse(
        status_code=500,
        content={
            "status": "error",
            "detail": str(exc),
            "path": str(request.url.path),
        },
    )


if __name__ == "__main__":
    try:
        import uvicorn
    except ImportError as exc:
        raise SystemExit("Uvicorn belum terpasang. Jalankan: pip install -r requirements.txt") from exc

    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
