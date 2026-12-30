"""DeerFlow 与 WMS 两端共用的签名协议。密钥仅存于宿主私有目录。"""
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

PAIRS = {
    "wms-alloc": {
        "wms_preview": "wms_apply",
        "wms_preview_allocate_order": "wms_apply_allocate_order",
        "wms_preview_create_outbound_order": "wms_apply_create_outbound_order",
    },
    "wms-putaway": {"wms_putaway_preview": "wms_putaway_apply"},
}
KEY_PATH = Path.home() / ".config" / "wms-approval" / "key"
PREFIX = "wms-v1."


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def seal(key, purpose, **fields):
    if len(key) != 32:
        raise ValueError("invalid bridge key")
    body = dict(fields, purpose=purpose, ts=int(time.time()), nonce=secrets.token_hex(16))
    return {"body": body, "mac": hmac.digest(key, canonical(body), "sha256").hex()}


def verify(key, envelope, purpose):
    body = envelope["body"]
    if (len(key) != 32 or not hmac.compare_digest(hmac.digest(key, canonical(body), "sha256").hex(), envelope["mac"])
            or body["purpose"] != purpose or abs(time.time() - body["ts"]) > 45):
        raise ValueError("invalid or expired signature")
    return body


def snapshot(record):
    return {k: record[k] for k in ("kind", "action", "before", "after", "hash", "expires_at")}


def fingerprint(data):
    return hashlib.sha256(canonical(data)).hexdigest()
