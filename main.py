"""
DCT Journal — FastAPI Backend & Cloud Sync Gateway (main.py)
============================================================
Handles:
1. Serving the single-file DCT Journal web application reliably on Vercel & local servers.
2. Cross-device vault synchronization with Firebase Realtime Database
   (https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app).
3. Google OAuth 2.0 ID Token / Access Token verification (/api/auth/verify-google).
4. TradingView snapshot image proxy (/api/tv-image/{snap_id}.png & /api/resolve-chart).
5. Quantitative performance analytics & position sizing powered by quant.py.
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
from typing import Any, Dict, Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

try:
    from quant import analyze_account_performance, calculate_position_size
except Exception:
    analyze_account_performance = None  # type: ignore
    calculate_position_size = None  # type: ignore

FIREBASE_RTDB_URL = os.environ.get(
    "FIREBASE_RTDB_URL",
    "https://dct-journal-default-rtdb.asia-southeast1.firebasedatabase.app",
).rstrip("/")

GOOGLE_CLIENT_ID = os.environ.get(
    "GOOGLE_CLIENT_ID",
    "1051027021953-tsr6ussnsodgoujgcbrnbe6k4hvd0ajl.apps.googleusercontent.com",
)

app = FastAPI(
    title="D Capital Traders | DCT Journal API",
    description="Quantitative Trading Journal, Cloud Vault Sync & TradingView Snapshot Proxy",
    version="3.3.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory fallback cache for rapid local/warm-lambda reads
_MEMORY_VAULT_CACHE: Dict[str, Dict[str, Any]] = {}


def _sanitize_key(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]", "_", str(raw or "").strip().lower())
    return cleaned[:128] or "default_trader"


def _find_frontend_html_path() -> Optional[Path]:
    """Locate the main single-file HTML frontend in BASE_DIR."""
    preferred_names = [
        "DCT Journal Web Application (18) (2).html",
        "index.html",
        "dct_journal.html",
    ]
    for name in preferred_names:
        candidate = BASE_DIR / name
        if candidate.is_file():
            return candidate

    html_files = sorted(BASE_DIR.glob("*.html"))
    return html_files[0] if html_files else None


async def serve_frontend() -> HTMLResponse:
    html_path = _find_frontend_html_path()
    if not html_path:
        return HTMLResponse(
            content="<h1>DCT Journal</h1><p>Frontend HTML file not found in server directory.</p>",
            status_code=200,
        )
    content = html_path.read_text(encoding="utf-8", errors="replace")
    return HTMLResponse(
        content=content,
        status_code=200,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Cross-Origin-Opener-Policy": "same-origin-allow-popups",
        },
    )


# ==============================================================================
# HEALTH & DIAGNOSTICS
# ==============================================================================
@app.get("/api/health")
async def health_check() -> JSONResponse:
    return JSONResponse(
        content={
            "status": "ok",
            "service": "DCT Journal FastAPI Gateway",
            "quantEngineReady": analyze_account_performance is not None,
            "firebaseTarget": FIREBASE_RTDB_URL,
            "timestamp": int(time.time() * 1000),
        }
    )


# ==============================================================================
# GOOGLE OAUTH VERIFICATION ENDPOINT
# ==============================================================================
@app.post("/api/auth/verify-google")
async def verify_google_token(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    id_token = str(body.get("id_token") or "").strip()
    access_token = str(body.get("access_token") or "").strip()

    if not id_token and not access_token:
        raise HTTPException(status_code=400, detail="Missing id_token or access_token")

    verify_url = (
        f"https://oauth2.googleapis.com/tokeninfo?id_token={urllib.parse.quote(id_token)}"
        if id_token
        else f"https://www.googleapis.com/oauth2/v3/userinfo?access_token={urllib.parse.quote(access_token)}"
    )

    try:
        req = urllib.request.Request(verify_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            info = json.loads(resp.read().decode("utf-8", errors="ignore"))
            aud = info.get("aud")
            if id_token and aud and aud != GOOGLE_CLIENT_ID:
                raise HTTPException(status_code=401, detail="Google token audience mismatch")
            return JSONResponse(
                content={
                    "status": "verified",
                    "sub": info.get("sub", ""),
                    "email": info.get("email", ""),
                    "name": info.get("name", "Trader"),
                    "picture": info.get("picture", ""),
                }
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"Google verification failed: {exc}")


# ==============================================================================
# CLOUD VAULT SYNC BRIDGE (GET / POST /api/sync/{user_key})
# ==============================================================================
@app.get("/api/sync/{user_key}")
async def get_synced_vault(user_key: str) -> JSONResponse:
    clean_key = _sanitize_key(user_key)
    fb_url = f"{FIREBASE_RTDB_URL}/users/{urllib.parse.quote(clean_key)}.json"
    try:
        req = urllib.request.Request(fb_url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            raw_text = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(raw_text) if raw_text else None
            if isinstance(data, dict) and data:
                _MEMORY_VAULT_CACHE[clean_key] = data
                return JSONResponse(content=data)
    except Exception:
        pass

    cached = _MEMORY_VAULT_CACHE.get(clean_key)
    if cached:
        return JSONResponse(content=cached)

    return JSONResponse(content={})


@app.post("/api/sync/{user_key}")
async def post_synced_vault(user_key: str, request: Request) -> JSONResponse:
    clean_key = _sanitize_key(user_key)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload must be a JSON object")

    payload["sub"] = clean_key
    payload["updatedAt"] = int(payload.get("updatedAt") or int(time.time() * 1000))
    _MEMORY_VAULT_CACHE[clean_key] = payload

    serialized = json.dumps(payload).encode("utf-8")
    fb_url = f"{FIREBASE_RTDB_URL}/users/{urllib.parse.quote(clean_key)}.json"
    try:
        req = urllib.request.Request(
            fb_url,
            data=serialized,
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            if 200 <= resp.status < 300:
                return JSONResponse(content={"status": "synced", "updatedAt": payload["updatedAt"]})
    except Exception as exc:
        return JSONResponse(
            status_code=202,
            content={"status": "cached_locally", "detail": str(exc), "updatedAt": payload["updatedAt"]},
        )

    return JSONResponse(content={"status": "synced", "updatedAt": payload["updatedAt"]})


# ==============================================================================
# QUANTITATIVE ANALYTICS & POSITION SIZING API (POWERED BY quant.py)
# ==============================================================================
@app.post("/api/analyze")
async def api_analyze_account(request: Request) -> JSONResponse:
    if analyze_account_performance is None:
        raise HTTPException(status_code=503, detail="Quantitative engine (quant.py) unavailable")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    account = body.get("account") if isinstance(body, dict) and "account" in body else body
    market_filter = str((body or {}).get("marketFilter") or "ALL").upper()
    if market_filter not in {"ALL", "FOREX", "CRYPTO", "STOCK"}:
        market_filter = "ALL"

    if not isinstance(account, dict):
        raise HTTPException(status_code=400, detail="Account object required")

    metrics = analyze_account_performance(account, market_filter=market_filter)
    return JSONResponse(content={"status": "ok", "metrics": metrics})


@app.post("/api/position-size")
async def api_position_size(request: Request) -> JSONResponse:
    if calculate_position_size is None:
        raise HTTPException(status_code=503, detail="Quantitative engine (quant.py) unavailable")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    result = calculate_position_size(
        account_balance=float(body.get("accountBalance") or 0.0),
        risk_percent=float(body.get("riskPercent") or 1.0),
        stop_loss_pips_or_points=float(body.get("stopLoss") or 0.0),
        pip_value_per_unit=float(body.get("pipValuePerUnit") or 10.0),
    )
    return JSONResponse(content={"status": "ok", **result})


# ==============================================================================
# TRADINGVIEW SNAPSHOT PROXY & DIRECT LINK RESOLVER
# ==============================================================================
def extract_tradingview_snap_id(raw_input: str) -> str:
    """Extract a clean 8-char TradingView snapshot ID even if trailing words like 'after' were glued."""
    text = urllib.parse.unquote(str(raw_input or "")).strip()
    url_match = re.search(
        r"(?:(?:[a-z]{2,3}\.)?tradingview\.com/(?:x|chart/[^/]+)/|s3\.tradingview\.com/snapshots/[A-Za-z]/)([A-Za-z0-9_-]{6,32})",
        text,
        re.IGNORECASE,
    )
    candidate = url_match.group(1) if url_match else text
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", candidate)
    if len(cleaned) > 8 and re.match(r"^(?:after|before|win|loss|be|tgl|buy|sell|long|short|\d)", cleaned[8:], re.IGNORECASE):
        cleaned = cleaned[:8]
    return cleaned


def fetch_tradingview_image_bytes(clean_id: str) -> Optional[tuple[bytes, str]]:
    """Fetch binary image bytes from TradingView S3 CDN or snapshot OpenGraph meta tags."""
    if not clean_id:
        return None
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": "https://www.tradingview.com/",
    }

    s3_candidates = [
        f"https://s3.tradingview.com/snapshots/{clean_id[0].lower()}/{clean_id}.png",
        f"https://s3.tradingview.com/snapshots/{clean_id[0].upper()}/{clean_id}.png",
    ]
    for s3_url in s3_candidates:
        try:
            req = urllib.request.Request(s3_url, headers=headers)
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                img_bytes = resp.read()
                if img_bytes and len(img_bytes) > 256:
                    return img_bytes, resp.headers.get("Content-Type", "image/png")
        except Exception:
            continue

    try:
        page_url = f"https://www.tradingview.com/x/{clean_id}/"
        page_req = urllib.request.Request(
            page_url,
            headers={**headers, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
        )
        with urllib.request.urlopen(page_req, timeout=9.0) as page_resp:
            html = page_resp.read().decode("utf-8", errors="ignore")
            meta_match = re.search(
                r'(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]*content=["\']([^"\']+)["\']',
                html,
                re.IGNORECASE,
            ) or re.search(
                r'content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\']',
                html,
                re.IGNORECASE,
            )
            if meta_match:
                img_url = meta_match.group(1).replace("&amp;", "&")
                img_req = urllib.request.Request(img_url, headers=headers)
                with urllib.request.urlopen(img_req, timeout=8.0) as img_resp:
                    img_bytes = img_resp.read()
                    if img_bytes and len(img_bytes) > 256:
                        return img_bytes, img_resp.headers.get("Content-Type", "image/png")
    except Exception:
        pass

    return None


@app.get("/api/resolve-chart")
async def resolve_chart_url(url: str) -> Response:
    """Resolve any full TradingView snapshot URL directly into its image binary stream."""
    clean_id = extract_tradingview_snap_id(url)
    if not clean_id or len(clean_id) > 32:
        raise HTTPException(status_code=400, detail="Invalid TradingView URL")
    fetched = fetch_tradingview_image_bytes(clean_id)
    if fetched:
        img_bytes, content_type = fetched
        return Response(
            content=img_bytes,
            media_type=content_type,
            headers={"Cache-Control": "public, max-age=86400", "Access-Control-Allow-Origin": "*"},
        )
    raise HTTPException(status_code=404, detail="TradingView chart image could not be resolved")


@app.get("/api/tv-image/{snap_id}.png")
@app.get("/api/tv-image/{snap_id}")
async def proxy_tradingview_snapshot(snap_id: str) -> Response:
    """Fetch a TradingView snapshot PNG cleanly for in-app chart previews."""
    clean_id = extract_tradingview_snap_id(snap_id)
    if not clean_id or len(clean_id) > 32:
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot ID")

    fetched = fetch_tradingview_image_bytes(clean_id)
    if fetched:
        img_bytes, content_type = fetched
        return Response(
            content=img_bytes,
            media_type=content_type,
            headers={"Cache-Control": "public, max-age=86400", "Access-Control-Allow-Origin": "*"},
        )

    raise HTTPException(status_code=404, detail="TradingView snapshot not found")


# ==============================================================================
# ROOT & SPA FRONTEND ROUTES
# ==============================================================================
@app.get("/", response_class=HTMLResponse)
async def serve_root() -> HTMLResponse:
    return await serve_frontend()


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
