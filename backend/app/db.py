"""Persistence layer for Shopzzy seller onboarding.

Clean, human-readable seller records live in ``backend/seller_data/sellers.json``,
keyed by the normalized 10-digit phone number. Uploaded images live under
``backend/seller_data/images/<phone>/``. Writes are protected by a re-entrant
lock and written atomically via a temporary file + ``os.replace``.

Runtime conversation state (``answered``, ``pending``, ``areas``, ``lang``,
``reset_epoch``), sign-in tokens, OTP codes, and the pincode lookup cache live
in SQLite (``shopzzy.db``).
"""
import copy
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import rules

SCHEMA = """
create table if not exists sessions (phone text primary key, token text unique, data text not null, updated_at real);
create table if not exists otps (phone text primary key, code_hash text, expires_at real, attempts int, sent_at real);
create table if not exists pincode_cache (pincode text primary key, data text, fetched_at real);
"""


class StaleSessionError(RuntimeError):
    """Raised when an in-flight request tries to save over a newer reset epoch."""


_BACKEND_DIR = Path(__file__).resolve().parent.parent
# Vercel's disk is read-only except /tmp, and /tmp is temporary: data there is lost when the instance is recycled.
_TEMP_ROOT = Path("/tmp/shopzzy") if os.environ.get("VERCEL") else None


def db_file() -> str:
    explicit = os.environ.get("SHOPZZY_DB")
    if explicit:
        return explicit
    if _TEMP_ROOT:
        _TEMP_ROOT.mkdir(parents=True, exist_ok=True)
        return str(_TEMP_ROOT / "shopzzy.db")
    return "shopzzy.db"


@contextmanager
def conn():
    c = sqlite3.connect(db_file())
    c.row_factory = sqlite3.Row
    try:
        c.executescript(SCHEMA)
        yield c
        c.commit()
    finally:
        c.close()


_lock = threading.RLock()


def normalize_phone(phone: str) -> str:
    return rules.normalize_phone(phone) or phone.strip()


def data_dir() -> Path:
    explicit = os.environ.get("SHOPZZY_DATA")
    return Path(explicit) if explicit else ((_TEMP_ROOT or _BACKEND_DIR) / "seller_data")


def store_file() -> Path:
    explicit = os.environ.get("SHOPZZY_ONBOARDING_STORE")
    if explicit:
        return Path(explicit)
    return data_dir() / "sellers.json"


def images_dir() -> Path:
    explicit = os.environ.get("SHOPZZY_UPLOADS")
    if explicit:
        return Path(explicit)
    return data_dir() / "images"


def _read() -> dict:
    f = store_file()
    if not f.is_file():
        return {}
    text = f.read_text(encoding="utf-8").strip()
    return json.loads(text) if text else {}


def _write(records: dict) -> None:
    f = store_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".sellers_", suffix=".json.tmp", dir=str(f.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(records, indent=2, ensure_ascii=False))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, f)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


@contextmanager
def onboarding_store():
    """Read-modify-write ``sellers.json`` atomically under a lock."""
    with _lock:
        data = _read()
        yield data
        _write(data)


def read_store() -> dict:
    with _lock:
        return copy.deepcopy(_read())


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _seller_record(s: dict) -> dict:
    """Project an internal session dict into the clean, human-readable ``sellers.json`` shape."""
    phone = normalize_phone(s["phone"])
    fields = s.get("fields") or {}
    store = s.get("store")

    rec: dict = {"phone": phone}

    if fields.get("full_name"):
        rec["full_name"] = fields["full_name"]
    if store and store.get("name"):
        rec["store_name"] = store["name"]
    elif fields.get("store_name"):
        rec["store_name"] = fields["store_name"]

    if store:
        if store.get("slug"):
            rec["store_slug"] = store["slug"]
        if store.get("link"):
            rec["store_link"] = store["link"]

    if fields.get("sells"):
        rec["sells"] = fields["sells"]
    if fields.get("categories"):
        rec["categories"] = list(fields["categories"])

    logo = fields.get("logo")
    if isinstance(logo, dict) and logo.get("url"):
        rec["logo_url"] = logo["url"]

    address = {}
    for src, dst in (
        ("door", "door"),
        ("street_area", "street"),
        ("area", "area"),
        ("city", "city"),
        ("state", "state"),
        ("pincode", "pincode"),
    ):
        if fields.get(src):
            address[dst] = fields[src]
    if address:
        rec["address"] = address

    if fields.get("delivery_mode"):
        delivery: dict = {"mode": fields["delivery_mode"]}
        if fields.get("delivery_radius"):
            delivery["radius_km"] = fields["delivery_radius"]
        rec["delivery"] = delivery

    if fields.get("email"):
        rec["email"] = fields["email"]
    if fields.get("referral_code"):
        rec["referral_code"] = fields["referral_code"]
    if fields.get("terms_accepted_at"):
        rec["terms_accepted"] = True

    rec["status"] = "live" if store else "in_progress"
    rec["updated_at"] = _now()
    return rec


def clear_cache() -> None:
    """No-op hook: reads directly from SQLite/disk under ``_lock``, keeping zero stale session mirrors."""
    return None


# ---------------------------------------------------------------- sessions & CRUD

def phone_for_token(token: str) -> str | None:
    with conn() as c:
        row = c.execute("select phone from sessions where token = ?", (token,)).fetchone()
    return normalize_phone(row["phone"]) if row else None


def load_session(token: str) -> dict | None:
    phone = phone_for_token(token)
    if not phone:
        return None
    found = load_session_by_phone(phone)
    return found[0] if found else None


def load_session_by_phone(phone: str) -> tuple[dict, str | None] | None:
    key = normalize_phone(phone)
    with _lock, conn() as c:
        row = c.execute("select token, data from sessions where phone = ?", (key,)).fetchone()
    if not row:
        return None
    raw = json.loads(row["data"]) if row["data"] else {}
    if not isinstance(raw, dict) or not raw.get("phone"):
        return None
    raw.setdefault("reset_epoch", 0)
    return raw, row["token"]


def save_session(s: dict, token: str | None = None, **_ignored) -> None:
    key = normalize_phone(s["phone"])
    with _lock:
        with conn() as c:
            row = c.execute("select data from sessions where phone = ?", (key,)).fetchone()
            existing = json.loads(row["data"]) if (row and row["data"]) else {}
            current_epoch = int(existing.get("reset_epoch", 0)) if isinstance(existing, dict) else 0
            session_epoch = int(s.get("reset_epoch", current_epoch))
            if session_epoch < current_epoch:
                raise StaleSessionError("Onboarding session was reset while request was in flight")

            session_copy = copy.deepcopy(s)
            session_copy["phone"] = key
            session_copy["reset_epoch"] = current_epoch
            payload = json.dumps(session_copy, ensure_ascii=False)
            now_ts = time.time()

            if token:
                c.execute(
                    "insert into sessions values (?, ?, ?, ?) on conflict(phone) do update set token = excluded.token, "
                    "data = excluded.data, updated_at = excluded.updated_at",
                    (key, token, payload, now_ts),
                )
            elif row:
                c.execute(
                    "update sessions set data = ?, updated_at = ? where phone = ?",
                    (payload, now_ts, key),
                )
            else:
                c.execute(
                    "insert into sessions values (?, ?, ?, ?)",
                    (key, None, payload, now_ts),
                )

        with onboarding_store() as data:
            data[key] = _seller_record(session_copy)


def reset_onboarding(phone: str, fresh_session: dict, **_ignored) -> dict:
    """Wipe saved seller fields and uploaded images under ``phone``, keeping the key and active token."""
    key = normalize_phone(phone)
    with _lock:
        with conn() as c:
            row = c.execute("select data from sessions where phone = ?", (key,)).fetchone()
            existing = json.loads(row["data"]) if (row and row["data"]) else {}
            next_epoch = (int(existing.get("reset_epoch", 0)) if isinstance(existing, dict) else 0) + 1

            session_copy = copy.deepcopy(fresh_session)
            session_copy["phone"] = key
            session_copy["reset_epoch"] = next_epoch
            payload = json.dumps(session_copy, ensure_ascii=False)
            now_ts = time.time()

            if row:
                c.execute(
                    "update sessions set data = ?, updated_at = ? where phone = ?",
                    (payload, now_ts, key),
                )
            else:
                c.execute(
                    "insert into sessions values (?, ?, ?, ?)",
                    (key, None, payload, now_ts),
                )

        with onboarding_store() as data:
            data[key] = {
                "phone": key,
                "status": "in_progress",
                "updated_at": _now(),
            }

        root = images_dir().resolve()
        folder = (root / key).resolve()
        if folder.parent == root and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
        clear_cache()
        return session_copy


# ---------------------------------------------------------------- stores

def find_store(predicate) -> tuple[str, dict] | None:
    for phone, entry in read_store().items():
        if isinstance(entry, dict) and entry.get("status") == "live" and predicate(entry):
            return phone, entry
    return None
