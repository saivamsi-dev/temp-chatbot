"""The onboarding conversation: an ordered list of steps. Each step asks one question and handles the answer.

The next question is always the first step that applies and isn't answered yet, so resuming a session and
editing an earlier answer (un-answer it, ask again) need no extra code.
"""
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from rapidfuzz import fuzz, process, utils

from . import pincode, rules, shopzzy

TEXT = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (Path(__file__).parent / "text").glob("*.json")}
LANGS = sorted(TEXT)


class Again(Exception):
    """Ask the same step again, optionally with an error message in place of the question."""

    def __init__(self, key: str | None = None, **kw):
        self.key, self.kw = key, kw


def t(s: dict, key: str, **kw) -> str:
    return TEXT.get(s["lang"], TEXT["en"]).get(key, TEXT["en"][key]).format(**kw)


def chip(s: dict, cid: str, label: str | None = None, selected: bool = False) -> dict:
    return {"id": cid, "label": label or t(s, f"chip_{cid}"), "selected": selected}


def text_of(r: dict) -> str:
    return " ".join((r.get("text") or "").split())


def choice(r: dict, options: list[str]) -> str:
    picked = (r.get("chips") or [None])[0]
    if picked in options:
        return picked
    c = rules.read_choice(text_of(r), options)
    if not c:
        raise Again("pick_option")
    return c


def cat_label(cid: str) -> str:
    return next(c["label"] for c in rules.categories() if c["id"] == cid)


@dataclass
class Step:
    key: str
    ask: Callable[[dict], dict]
    handle: Callable[[dict, dict], list[str] | None]
    when: Callable[[dict], bool] = lambda s: not s["store"]
    setup: bool = True  # part of the pre-store questions (counted in progress, editable from review)


def unanswer(s: dict, *keys: str) -> None:
    s["answered"] = [k for k in s["answered"] if k not in keys]


# ---- steps -----------------------------------------------------------------------------------------------

def ask_name(s):
    return {"messages": [t(s, "ask_name")]}


def handle_name(s, r):
    name = rules.clean_name(text_of(r))
    if not name:
        raise Again("bad_name")
    s["fields"]["full_name"] = name
    return [t(s, "nice_to_meet", name=name)]


def ask_sell(s):
    return {"messages": [t(s, "ask_sell")]}


def handle_sell(s, r):
    txt = text_of(r)
    if len(txt) < 3:
        raise Again("too_short")
    s["fields"]["sells"] = txt
    s["fields"]["categories"] = rules.match_categories(txt)
    s["pending"].pop("cat_options", None)
    unanswer(s, "categories")


def ask_categories(s):
    f = s["fields"]
    picked = f.get("categories") or []
    # Only what matched: fuzzy search over a whole sentence suggests unrelated categories. Typing searches for more.
    options = s["pending"].get("cat_options") or picked or rules.search_categories(f["sells"])
    return {"messages": [t(s, "picked_categories" if picked else "no_match")], "multi": True, "input": "chips_or_text",
            "chips": [chip(s, c, cat_label(c), c in picked) for c in options]}


def handle_categories(s, r):
    ids = r.get("chips")
    if ids:
        valid = {c["id"] for c in rules.categories()}
        ids = list(dict.fromkeys(ids))
        if not 1 <= len(ids) <= 4 or not set(ids) <= valid:
            raise Again("pick_1_to_4")
        s["fields"]["categories"] = ids
        s["pending"].pop("cat_options", None)
        return
    if not text_of(r):  # "Looks right" with nothing changed
        if s["fields"].get("categories"):
            return
        raise Again("pick_1_to_4")
    s["pending"]["cat_options"] = rules.search_categories(text_of(r))
    raise Again("search_results")


def ask_store_name(s):
    f = s["fields"]
    weak = s["pending"].get("store_name")
    ideas = rules.suggest_store_names(f["full_name"], cat_label(f["categories"][0]), f.get("city"))
    if weak:
        return {"messages": [t(s, "weak_name", name=weak, alt=ideas[0])],
                "chips": [chip(s, "keep"), chip(s, ideas[0], ideas[0])]}
    return {"messages": [t(s, "ask_store_name")], "input": "chips_or_text", "chips": [chip(s, n, n) for n in ideas]}


def handle_store_name(s, r):
    weak = s["pending"].pop("store_name", None)
    val = (r.get("chips") or [None])[0] or text_of(r)
    keep = weak and (val == "keep" or rules.read_choice(val, ["yes"]))
    name = weak if keep else " ".join(val.split())
    if not 3 <= len(name) <= 50:
        raise Again("bad_store_name")
    if shopzzy.store_name_taken(name, s["phone"]):
        raise Again("name_taken", name=name)
    if not keep and rules.weak_store_name(name):
        s["pending"]["store_name"] = name
        raise Again()
    s["fields"]["store_name"] = name
    if (s["fields"].get("logo") or {}).get("type") == "initials":
        s["fields"]["logo"]["value"] = rules.initials(name)
    return [t(s, "name_ok", name=name)]


def ask_logo(s):
    return {"messages": [t(s, "ask_logo")], "input": "chips_or_upload",
            "card": {"type": "logo_preview", "initials": rules.initials(s["fields"]["store_name"])},
            "chips": [chip(s, "use_initials"), chip(s, "upload"), chip(s, "later")]}


def handle_logo(s, r):
    c = choice(r, ["use_initials", "upload", "later"])
    if c == "upload":
        raise Again("upload_hint")
    s["fields"]["logo"] = {"type": "initials", "value": rules.initials(s["fields"]["store_name"])} if c == "use_initials" else None


def ask_pincode(s):
    return {"messages": [t(s, "ask_pincode")], "input": "number"}


def handle_pincode(s, r):
    pin = re.sub(r"\D", "", text_of(r))
    if not re.fullmatch(r"[1-9]\d{5}", pin):
        raise Again("bad_pincode")
    f = s["fields"]
    found = pincode.lookup(pin) or {}
    f["pincode"], f["city"], f["state"] = pin, found.get("city"), found.get("state")
    f.pop("area", None)
    s["areas"] = found.get("areas", [])
    unanswer(s, "city_state", "area")
    if f["city"]:
        return [t(s, "location_found", city=f["city"], state=f["state"])]
    return [t(s, "state_found", state=f["state"])] if f["state"] else None


def ask_city_state(s):
    state = s["fields"].get("state")
    return {"messages": [t(s, "ask_city", state=state) if state else t(s, "ask_city_state")]}


def handle_city_state(s, r):
    f = s["fields"]
    if re.fullmatch(r"\s*[1-9]\d{5}\s*", text_of(r)):  # a pincode typed here: look it up again
        acks = handle_pincode(s, r)
        if not f["city"]:
            raise Again()
        return acks
    if f.get("state"):  # the lookup found the state but not the city: ask just the city
        if len(text_of(r)) < 2:
            raise Again("too_short_field")
        f["city"] = text_of(r).title()
        return
    parts = [p.strip() for p in text_of(r).split(",")]
    if len(parts) != 2 or min(map(len, parts)) < 2:
        raise Again("bad_city_state")
    f["city"], f["state"] = parts[0].title(), pincode.canonical_state(parts[1])


def ask_area(s):
    return {"messages": [t(s, "ask_area")], "input": "chips_or_text", "chips": [chip(s, a, a) for a in s["areas"][:10]]}


def handle_area(s, r):
    val = (r.get("chips") or [None])[0] or text_of(r)
    hit = process.extractOne(val, s["areas"], scorer=fuzz.WRatio, processor=utils.default_process, score_cutoff=88)
    if not hit and len(val) < 3:
        raise Again("too_short_field")
    s["fields"]["area"] = hit[0] if hit else " ".join(val.split())


def text_step(fieldname: str, ask_key: str | Callable[[dict], str], min_len: int):
    def ask(s):
        return {"messages": [t(s, ask_key(s) if callable(ask_key) else ask_key)]}

    def handle(s, r):
        if len(text_of(r)) < min_len:
            raise Again("too_short_field")
        s["fields"][fieldname] = text_of(r)
    return ask, handle


def ask_delivery(s):
    return {"messages": [t(s, "ask_delivery")], "chips": [chip(s, c) for c in ("delivery", "pickup", "both")]}


def handle_delivery(s, r):
    s["fields"]["delivery_mode"] = choice(r, ["delivery", "pickup", "both"])


def ask_radius(s):
    return {"messages": [t(s, "ask_radius")], "chips": [chip(s, c) for c in ("3", "5", "10", "city")]}


def handle_radius(s, r):
    km = re.fullmatch(r"(\d{1,3})\s*(km|kms|kilometers?)?", text_of(r).lower())
    if km and 1 <= int(km.group(1)) <= 100 and not r.get("chips"):
        s["fields"]["delivery_radius"] = km.group(1)
        return
    s["fields"]["delivery_radius"] = choice(r, ["3", "5", "10", "city"])


def ask_email(s):
    typo = s["pending"].get("email")
    if typo:
        return {"messages": [t(s, "email_typo", fixed=typo["fixed"])], "chips": [chip(s, "yes"), chip(s, "no")]}
    return {"messages": [t(s, "ask_email")], "input": "email", "chips": [chip(s, "skip")]}


def handle_email(s, r):
    typo = s["pending"].pop("email", None)
    if typo:
        s["fields"]["email"] = typo["fixed"] if choice(r, ["yes", "no"]) == "yes" else typo["typed"]
        return
    val = text_of(r).lower()
    if (r.get("chips") or [None])[0] == "skip" or rules.read_choice(val, ["no"]):
        s["fields"]["email"] = None
        return
    if not rules.EMAIL_RE.fullmatch(val):
        raise Again("bad_email")
    fixed = rules.email_typo_fix(val)
    if fixed:
        s["pending"]["email"] = {"typed": val, "fixed": fixed}
        raise Again()
    s["fields"]["email"] = val


def ask_referral(s):
    return {"messages": [t(s, "ask_referral")], "chips": [chip(s, "yes"), chip(s, "no")]}


def handle_referral(s, r):
    s["fields"]["referred"] = choice(r, ["yes", "no"]) == "yes"
    if not s["fields"]["referred"]:
        s["fields"]["referral_code"] = None
    unanswer(s, "referral_code")


def ask_referral_code(s):
    return {"messages": [t(s, "ask_referral_code")]}


def handle_referral_code(s, r):
    code = text_of(r).upper()
    if not re.fullmatch(r"[A-Z0-9]{4,20}", code):
        raise Again("bad_referral_code")
    s["fields"]["referral_code"] = code


REVIEW_ROWS = ["full_name", "store_name", "categories", "address", "delivery", "email", "referral_code"]


def review_data(s) -> list[dict]:
    f = s["fields"]
    address = ", ".join(x for x in (f.get("door"), f.get("street_area"), f.get("area"), f.get("city"), f.get("state"),
                                    f.get("pincode")) if x)
    delivery = f.get("delivery_mode", "")
    if delivery != "pickup" and f.get("delivery_radius"):
        delivery += f" ({f['delivery_radius']} km)" if f["delivery_radius"] != "city" else " (whole city)"
    values = {"full_name": f.get("full_name"), "store_name": f.get("store_name"),
              "categories": ", ".join(cat_label(c) for c in f.get("categories", [])),
              "address": address, "delivery": delivery, "email": f.get("email"), "referral_code": f.get("referral_code")}
    edit_step = {"categories": "what_you_sell", "address": "pincode", "delivery": "delivery_mode", "referral_code": "referral"}
    return [{"field": k, "value": values[k], "edit_step": edit_step.get(k, k)} for k in REVIEW_ROWS]


def ask_review(s):
    return {"messages": [t(s, "review")], "input": "create_store", "card": {"type": "review", "rows": review_data(s)}}


def handle_review(s, r):
    raise Again("terms_required")  # the store is only created through the create-store endpoint


def ask_done(s):
    todo = ([] if s["fields"].get("logo") else ["add_logo"]) + ["design", "subscription", "more_products"]
    return {"messages": [t(s, "all_set")], "input": None, "chips": [chip(s, c) for c in todo],
            "card": {"type": "store_link", "link": s["store"]["link"], "name": s["store"]["name"]}}


def handle_done(s, r):
    raise Again()


def after_store(s):
    return bool(s["store"])


STEPS = [
    Step("full_name", ask_name, handle_name),
    Step("what_you_sell", ask_sell, handle_sell),
    Step("categories", ask_categories, handle_categories),
    Step("store_name", ask_store_name, handle_store_name),
    Step("logo", ask_logo, handle_logo),
    Step("pincode", ask_pincode, handle_pincode),
    Step("city_state", ask_city_state, handle_city_state, when=lambda s: not s["store"] and not s["fields"].get("city")),
    Step("area", ask_area, handle_area, when=lambda s: not s["store"] and bool(s.get("areas"))),
    Step("door", *text_step("door", "ask_door", 1)),
    Step("street_area", *text_step("street_area", lambda s: "ask_street" if s["fields"].get("area") else "ask_street_area", 3)),
    Step("delivery_mode", ask_delivery, handle_delivery),
    Step("delivery_radius", ask_radius, handle_radius,
         when=lambda s: not s["store"] and s["fields"].get("delivery_mode") in ("delivery", "both")),
    Step("email", ask_email, handle_email),
    Step("referral", ask_referral, handle_referral),
    Step("referral_code", ask_referral_code, handle_referral_code,
         when=lambda s: not s["store"] and s["fields"].get("referred")),
    Step("review", ask_review, handle_review, setup=False),
    Step("done", ask_done, handle_done, when=after_store, setup=False),
]
BY_KEY = {st.key: st for st in STEPS}


# ---- driving the conversation ---------------------------------------------------------------------------

def new_session(phone: str, lang: str = "en", referral_code: str | None = None) -> dict:
    s = {"phone": phone, "lang": lang if lang in TEXT else "en", "fields": {}, "answered": [], "pending": {}, "store": None,
         "areas": []}
    if referral_code and re.fullmatch(r"[A-Za-z0-9]{4,20}", referral_code):  # came through an invite link
        s["fields"].update(referred=True, referral_code=referral_code.upper())
        s["answered"] += ["referral", "referral_code"]
    return s


def current(s: dict) -> Step:
    return next(st for st in STEPS if st.key not in s["answered"] and st.when(s))


def turn(s: dict, acks: list[str] | None = None, err: str | None = None) -> dict:
    st = current(s)
    a = st.ask(s)
    msgs = ([err] if err else a["messages"][:1]) + a["messages"][1:]
    if s["store"]:
        answered_setup = [x for x in STEPS if x.setup and x.key in s["answered"]]
        done_count, total_count = len(answered_setup), len(answered_setup)
    else:
        setup = [x for x in STEPS if x.setup and x.when(s)]
        done_count, total_count = sum(x.key in s["answered"] for x in setup), len(setup)
    return {"step": st.key, "messages": (acks or []) + msgs, "chips": a.get("chips", []), "multi": a.get("multi", False),
            "card": a.get("card"), "input": a.get("input", "text"), "error": bool(err),
            "progress": {"done": done_count, "total": total_count},
            "fields": s["fields"], "store": s["store"]}


def reply(s: dict, r: dict) -> dict:
    st = current(s)
    try:
        acks = st.handle(s, r) or []
    except Again as e:
        return turn(s, err=t(s, e.key, **e.kw) if e.key else None)
    s["answered"].append(st.key)
    return turn(s, acks)


def edit(s: dict, key: str) -> dict:
    """Go back to an earlier question (the review card's Edit). Raises KeyError/ValueError if not allowed."""
    st = BY_KEY[key]
    if not st.setup or s["store"] or not st.when(s):
        raise ValueError("not editable")
    s["pending"].clear()
    unanswer(s, key)
    return turn(s)


def set_upload(s: dict, kind: str, url: str) -> dict:
    if kind == "logo" and not s["store"]:
        s["fields"]["logo"] = {"type": "upload", "url": url}
        if "logo" not in s["answered"] and "store_name" in s["answered"]:
            s["answered"].append("logo")
    else:
        raise ValueError("upload not expected now")
    return turn(s)


def create_store(s: dict, accept_terms: bool) -> dict:
    if s["store"]:
        return turn(s)
    if current(s).key != "review":
        return turn(s, err=t(s, "missing_fields"))
    if not accept_terms:
        return turn(s, err=t(s, "terms_required"))
    s["fields"]["terms_accepted_at"] = time.time()
    try:
        s["store"] = shopzzy.create_store(s["phone"], s["fields"])
    except ValueError:
        unanswer(s, "store_name")
        return turn(s, err=t(s, "name_taken", name=s["fields"]["store_name"]))
    s["answered"].append("review")
    return turn(s, [t(s, "store_live", name=s["store"]["name"], link=s["store"]["link"])])
