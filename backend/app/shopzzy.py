"""Everything that should end up calling Shopzzy's existing backend: OTP SMS, store and product creation.

shortcut: these write to the local database because Shopzzy's own APIs aren't known yet; swap each function's
body for a call to the real service once they are. The flow code only calls these functions.
"""
import hashlib
import logging
import os
import re
import secrets
import time

from . import db, rules

log = logging.getLogger("shopzzy")
OTP_TTL, OTP_RESEND_AFTER, OTP_MAX_ATTEMPTS = 300, 30, 5
# shortcut: .invalid never resolves, so test links can't land on a real site; use the link Shopzzy's API returns.
STORE_BASE_URL = os.environ.get("SHOPZZY_STORE_BASE_URL", "https://shopzzy-placeholder.invalid/")


def _otp_hash(phone: str, code: str) -> str:
    return hashlib.sha256(f"{os.environ.get('SHOPZZY_SECRET', 'dev')}:{phone}:{code}".encode()).hexdigest()


def send_otp(phone: str) -> str | None:
    """The code sent, or None if asked again too soon."""
    code = f"{secrets.randbelow(10**6):06d}"
    if not db.otp_start(phone, _otp_hash(phone, code), time.time(), OTP_TTL, OTP_RESEND_AFTER):
        return None
    if os.environ.get("SHOPZZY_DEV") == "1":
        log.warning("DEV OTP for %s: %s", phone, code)
    else:
        raise RuntimeError("No SMS provider configured: connect Shopzzy's OTP service in shopzzy.send_otp")
    return code


def verify_otp(phone: str, code: str) -> bool:
    return db.otp_check(phone, _otp_hash(phone, code.strip()), time.time(), OTP_MAX_ATTEMPTS)


def store_name_taken(name: str, phone: str) -> bool:
    key = db.name_key(name)
    norm_phone = db.normalize_phone(phone)
    if db.cloud:
        return db.cloud.store_owner(key) not in (None, norm_phone)
    found = db.find_store(lambda st: db.name_key(st.get("store_name", "")) == key)
    return bool(found) and found[0] != norm_phone


def create_store(phone: str, fields: dict) -> dict:
    """Idempotent per phone: a retried request returns the store already made. Saved in ``sellers.json``."""
    norm_phone = db.normalize_phone(phone)
    key = db.name_key(fields["store_name"])
    if db.cloud:
        return db.cloud.claim_store(norm_phone, fields["store_name"], rules.slugify(fields["store_name"]) or "store",
                                    STORE_BASE_URL)
    with db.onboarding_store() as data:
        mine = data.get(norm_phone) or {}
        if mine.get("status") == "live" and mine.get("store_slug"):
            return {"slug": mine["store_slug"], "link": mine["store_link"], "name": mine["store_name"]}
        if any(
            e.get("status") == "live" and db.name_key(e.get("store_name", "")) == key and p != norm_phone
            for p, e in data.items()
        ):
            raise ValueError("name_taken")
        slugs = {e["store_slug"] for e in data.values() if e.get("store_slug")}
        base = slug = rules.slugify(fields["store_name"]) or "store"
        n = 1
        while slug in slugs:
            n += 1
            slug = f"{base}-{n}"
        store = {"slug": slug, "link": STORE_BASE_URL + slug, "name": fields["store_name"]}
        entry = data.setdefault(norm_phone, {"phone": norm_phone})
        entry.update({
            "phone": norm_phone,
            "store_name": store["name"],
            "store_slug": store["slug"],
            "store_link": store["link"],
            "status": "live",
            "updated_at": db._now(),
        })
    return store
