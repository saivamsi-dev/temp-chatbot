"""Pincode → city, state and nearby areas.

Order: local file (fast, offline) → cache of earlier online answers → online API. Unknown pincodes return None and
the conversation asks for the city instead, so a failed lookup never blocks a seller.
"""
import csv
import json
import os
import re
import time
import urllib.request
from functools import cache
from pathlib import Path

from rapidfuzz import fuzz, process, utils

from . import db

LOCAL_FILE = Path(os.environ.get("SHOPZZY_PINCODES", Path(__file__).parent / "data" / "pincodes.csv"))
# Free, no key, valid HTTPS. Returns area names and state, not the district. Set to "" to stay offline.
API = os.environ.get("SHOPZZY_PINCODE_API", "https://api.zippopotam.us/in/{pin}")

STATES = ["Andaman and Nicobar Islands", "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chandigarh",  # + UTs
          "Chhattisgarh", "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Goa", "Gujarat", "Haryana",
          "Himachal Pradesh", "Jammu and Kashmir", "Jharkhand", "Karnataka", "Kerala", "Ladakh", "Lakshadweep",
          "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Puducherry",
          "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand",
          "West Bengal"]


RENAMED = {"pondicherry": "Puducherry", "orissa": "Odisha", "uttaranchal": "Uttarakhand"}


@cache  # the pincode file repeats ~35 names across 155k rows
def canonical_state(name: str) -> str:
    """Data sources spell states differently ('Chattisgarh', 'NCT of Delhi'); show one spelling."""
    if name.strip().lower() in RENAMED:
        return RENAMED[name.strip().lower()]
    hit = process.extractOne(name.replace("&", "and"), STATES, scorer=fuzz.WRatio, processor=utils.default_process,
                             score_cutoff=85)
    return hit[0] if hit else name.title()


# Free pincode data predates these state splits (Telangana 2014, Ladakh 2019), so trust the pincode prefix instead.
STATE_BY_PREFIX = {"50": "Telangana", "194": "Ladakh"}


def fix_state(pin: str, info: dict | None) -> dict | None:
    state = next((s for p, s in STATE_BY_PREFIX.items() if pin.startswith(p)), None)
    return {**info, "state": state} if info and state else info


def _clean(v) -> str | None:
    return " ".join(v.split())[:60] or None if isinstance(v, str) else None


def _area(v) -> str | None:
    """'Gurgaon H O' → 'Gurgaon': drop the post office type (head/sub/branch office) from area names."""
    a = _clean(v)
    return re.sub(r"\s+[HSB]\.?\s?O\.?$", "", a) if a else None


@cache
def local() -> dict[str, dict]:
    """CSV columns: pincode, city, state, and optionally area (one row per area, pincode repeated)."""
    out: dict[str, dict] = {}
    if not LOCAL_FILE.exists():
        return out
    with open(LOCAL_FILE, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            e = out.setdefault(r["pincode"].strip(), {"city": _clean(r["city"]), "state": canonical_state(r["state"]), "areas": []})
            if _area(r.get("area")) and _area(r["area"]) not in e["areas"]:
                e["areas"].append(_area(r["area"]))
    return out


def parse_api(data) -> dict | None:
    """Zippopotam's reply → our shape. The reply is outside data: keep only short plain strings."""
    places = data.get("places") if isinstance(data, dict) else None
    if not isinstance(places, list):
        return None
    places = [p for p in places if isinstance(p, dict)]
    areas = sorted({a for p in places if (a := _area(p.get("place name")))})
    state = next((s for p in places if (s := _clean(p.get("state")))), None)
    return {"city": None, "state": canonical_state(state) if state else None, "areas": areas[:20]} if areas or state else None


def fetch_online(pin: str) -> dict | None:
    if not API:
        return None
    try:
        with urllib.request.urlopen(API.format(pin=pin), timeout=4) as r:
            return parse_api(json.loads(r.read(200_000)))
    except (OSError, ValueError):  # 404 for unknown pincodes, timeouts, bad JSON: fall back to asking the seller
        return None


def lookup(pin: str) -> dict | None:
    return fix_state(pin, _lookup(pin))


def _lookup(pin: str) -> dict | None:
    if pin in local():
        return local()[pin]
    with db.conn() as c:
        row = c.execute("select data from pincode_cache where pincode = ?", (pin,)).fetchone()
    if row:
        return json.loads(row["data"])
    found = fetch_online(pin)
    if found:  # only hits are cached, so an outage doesn't stick
        with db.conn() as c:
            c.execute("insert or replace into pincode_cache values (?, ?, ?)", (pin, json.dumps(found), time.time()))
    return found
