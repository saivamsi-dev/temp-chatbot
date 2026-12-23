"""Firestore storage, used instead of the local files when ``FIREBASE_SERVICE_ACCOUNT`` is set.

``db.py`` calls the functions here; nothing else should. Collections:

* ``sellers/<phone>``      the same clean record as ``sellers.json``
* ``sessions/<phone>``     chat progress and the hashed sign-in token
* ``otps/<phone>``         hashed one-time codes
* ``images/<phone>_<name>`` uploaded images, shrunk to fit Firestore's 1 MiB document limit
* ``store_names/<key>`` and ``store_slugs/<slug>``  who owns a store name or link, so two sellers can't take the same one
* ``pincode_cache/<pin>``  earlier online pincode answers
"""
import copy
import io
import json
import os
import secrets
import time

from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
from google.oauth2 import service_account
from PIL import Image, ImageOps, UnidentifiedImageError

from . import db

MAX_IMAGE_BYTES = 900_000
Image.MAX_IMAGE_PIXELS = 40_000_000  # refuse decompression bombs


def _connect() -> firestore.Client:
    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not raw:  # local emulator, used by the tests
        return firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "demo-shopzzy"))
    try:
        info = json.loads(raw)
        creds = service_account.Credentials.from_service_account_info(info)
    except (ValueError, KeyError, TypeError):
        # "from None" keeps the key itself out of the logs
        raise RuntimeError("FIREBASE_SERVICE_ACCOUNT is not a valid service account key: "
                           "paste the whole downloaded JSON file as its value") from None
    return firestore.Client(project=info["project_id"], credentials=creds)


client = _connect()


def _doc(collection: str, key: str):
    return client.collection(collection).document(key)


def _run(fn):
    """Run ``fn(transaction)`` atomically, retrying if another request changed the same records."""
    return firestore.transactional(fn)(client.transaction(max_attempts=8))


# ---------------------------------------------------------------- sellers and sessions

def read_store() -> dict:
    return {d.id: d.to_dict() for d in client.collection("sellers").stream()}


def has_seller(phone: str) -> bool:
    return _doc("sellers", phone).get().exists


def phone_for_token(token: str) -> str | None:
    hits = list(client.collection("sessions").where(filter=FieldFilter("token", "==", token)).limit(1).stream())
    return hits[0].id if hits else None


def load_session_by_phone(phone: str) -> tuple[dict, str | None] | None:
    d = _doc("sessions", phone).get().to_dict()
    if not d:
        return None
    s = json.loads(d["data"])
    s.setdefault("reset_epoch", 0)
    return s, d.get("token")


def save_session(phone: str, s: dict, token: str | None) -> None:
    ref = _doc("sessions", phone)

    def save(tx):
        old = ref.get(transaction=tx).to_dict() or {}
        epoch = json.loads(old["data"]).get("reset_epoch", 0) if old else 0
        if int(s.get("reset_epoch", epoch)) < epoch:
            raise db.StaleSessionError("Onboarding session was reset while request was in flight")
        new = {**copy.deepcopy(s), "phone": phone, "reset_epoch": epoch}
        tx.set(ref, {"token": token or old.get("token"), "data": json.dumps(new, ensure_ascii=False),
                     "updated_at": time.time()})
        tx.set(_doc("sellers", phone), db._seller_record(new))

    _run(save)


def reset_onboarding(phone: str, fresh: dict) -> dict:
    ref, seller_ref = _doc("sessions", phone), _doc("sellers", phone)

    def reset(tx):
        old = ref.get(transaction=tx).to_dict() or {}
        seller = seller_ref.get(transaction=tx).to_dict() or {}
        epoch = json.loads(old["data"]).get("reset_epoch", 0) if old else 0
        new = {**copy.deepcopy(fresh), "phone": phone, "reset_epoch": epoch + 1}
        tx.set(ref, {"token": old.get("token"), "data": json.dumps(new, ensure_ascii=False), "updated_at": time.time()})
        tx.set(seller_ref, {"phone": phone, "status": "in_progress", "updated_at": db._now()})
        if seller.get("store_slug"):  # free the store name and link for others
            tx.delete(_doc("store_slugs", seller["store_slug"]))
            tx.delete(_doc("store_names", db.name_key(seller["store_name"])))
        return new

    new = _run(reset)
    for d in client.collection("images").where(filter=FieldFilter("phone", "==", phone)).select([]).stream():
        d.reference.delete()
    return new


# ---------------------------------------------------------------- stores

def store_owner(key: str) -> str | None:
    return (_doc("store_names", key).get().to_dict() or {}).get("phone") if key else None


def claim_store(phone: str, name: str, base_slug: str, base_url: str) -> dict:
    seller_ref, name_ref = _doc("sellers", phone), _doc("store_names", db.name_key(name))

    def claim(tx):
        mine = seller_ref.get(transaction=tx).to_dict() or {}
        if mine.get("status") == "live" and mine.get("store_slug"):
            return {"slug": mine["store_slug"], "link": mine["store_link"], "name": mine["store_name"]}
        owner = name_ref.get(transaction=tx).to_dict()
        if owner and owner["phone"] != phone:
            raise ValueError("name_taken")
        slug, n = base_slug, 1
        while _doc("store_slugs", slug).get(transaction=tx).exists:
            n += 1
            slug = f"{base_slug}-{n}"
        store = {"slug": slug, "link": base_url + slug, "name": name}
        tx.set(name_ref, {"phone": phone})
        tx.set(_doc("store_slugs", slug), {"phone": phone})
        tx.set(seller_ref, {"phone": phone, "store_name": name, "store_slug": slug, "store_link": store["link"],
                            "status": "live", "updated_at": db._now()}, merge=True)
        return store

    return _run(claim)


# ---------------------------------------------------------------- one-time codes

def otp_start(phone: str, code_hash: str, now: float, ttl: float, resend_after: float) -> bool:
    ref = _doc("otps", phone)

    def start(tx):
        old = ref.get(transaction=tx).to_dict()
        if old and now - old["sent_at"] < resend_after:
            return False
        tx.set(ref, {"code_hash": code_hash, "expires_at": now + ttl, "attempts": 0, "sent_at": now})
        return True

    return _run(start)


def otp_check(phone: str, code_hash: str, now: float, max_attempts: int) -> bool:
    ref = _doc("otps", phone)

    def check(tx):
        row = ref.get(transaction=tx).to_dict()
        if not row or row["expires_at"] < now or row["attempts"] >= max_attempts:
            return False
        if not secrets.compare_digest(row["code_hash"], code_hash):
            tx.update(ref, {"attempts": row["attempts"] + 1})
            return False
        tx.delete(ref)
        return True

    return _run(check)


# ---------------------------------------------------------------- pincode cache

def pincode_get(pin: str) -> dict | None:
    d = _doc("pincode_cache", pin).get().to_dict()
    return json.loads(d["data"]) if d else None


def pincode_put(pin: str, info: dict) -> None:
    _doc("pincode_cache", pin).set({"data": json.dumps(info), "fetched_at": time.time()})


# ---------------------------------------------------------------- images

def shrink(data: bytes) -> bytes:
    """Re-encode as WebP, small enough for one Firestore document. Raises ValueError if it isn't a real image."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)  # phones store rotation separately
            im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
            for size in (800, 500, 300):
                im.thumbnail((size, size))
                out = io.BytesIO()
                im.save(out, "WEBP", quality=85)
                if out.tell() <= MAX_IMAGE_BYTES:
                    return out.getvalue()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as e:
        raise ValueError("not_an_image") from e
    raise ValueError("not_an_image")


def save_image(phone: str, name: str, data: bytes) -> str:
    name = name.rsplit(".", 1)[0] + ".webp"
    _doc("images", f"{phone}_{name}").set({"phone": phone, "data": shrink(data), "created_at": time.time()})
    return name


def read_image(phone: str, name: str) -> bytes | None:
    return (_doc("images", f"{phone}_{name}").get().to_dict() or {}).get("data")


def delete_image(phone: str, name: str) -> None:
    _doc("images", f"{phone}_{name}").delete()
