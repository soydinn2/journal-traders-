# ... existing code ...
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

LOCAL_SERVER_STORE_DIR = os.path.join(tempfile.gettempdir(), "dct_journal_server_db")
os.makedirs(LOCAL_SERVER_STORE_DIR, exist_ok=True)
# ... existing code ...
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


@app.get("/api/db/{user_id}")
def api_get_user_db(user_id: str) -> JSONResponse:
    """Server-side read bridge to Firebase Realtime Database with array normalization."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{4,128}", user_id):
        raise HTTPException(status_code=400, detail="Invalid user ID")
    url = f"{FIREBASE_RTDB_URL}/users/{user_id}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "DCT-Journal-Backend/2.8"})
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
                "User-Agent": "DCT-Journal-Backend/2.8",
            },
            method="PUT",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read().decode("utf-8")
            parsed = json.loads(body) if body and body != "null" else {}
            return JSONResponse(content=parsed if isinstance(parsed, dict) else record_payload)
    except Exception:
        return JSONResponse(content=record_payload)
# ... existing code ...
