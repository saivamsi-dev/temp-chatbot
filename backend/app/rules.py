"""Rule-based helpers: everything an LLM would have done in the storyboard, done with plain code."""
import json
import re
from functools import cache
from pathlib import Path

from rapidfuzz import fuzz, process, utils

DATA = Path(__file__).parent / "data"


@cache
def categories() -> list[dict]:
    # shortcut: list copied from the categories visible in the onboarding video; replace with Shopzzy's real list.
    return json.loads((DATA / "categories.json").read_text(encoding="utf-8"))


def normalize_phone(text: str) -> str | None:
    digits = re.sub(r"\D", "", text)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    return digits if re.fullmatch(r"[6-9]\d{9}", digits) else None


def clean_name(text: str) -> str | None:
    name = " ".join(text.split())
    # Blocklist, not allowlist: Indic vowel signs aren't "letters" to regex, so names in Hindi/Telugu must pass.
    if not 2 <= len(name) <= 60 or re.search(r"[\d_@#$%^&*()+=<>/\\|!?;:\"\[\]{}~`]", name):
        return None
    return " ".join(w[:1].upper() + w[1:].lower() if w.isascii() else w for w in name.split(" "))


def match_categories(text: str, limit: int = 3) -> list[str]:
    """Category ids for a free-text 'what do you sell', best first. Exact keyword hits beat fuzzy ones."""
    text = text.lower()
    words = re.findall(r"[\w-]+", text)
    scores: dict[str, float] = {}
    for c in categories():
        for kw in c["keywords"]:
            if (" " in kw and kw in text) or kw in words:
                scores[c["id"]] = scores.get(c["id"], 0) + 100
            else:
                best = max((fuzz.ratio(kw, w) for w in words if len(w) > 3), default=0)
                if best >= 85:  # catches typos like "pikles"
                    scores[c["id"]] = scores.get(c["id"], 0) + best
    return [cid for cid, _ in sorted(scores.items(), key=lambda x: -x[1])][:limit]


def search_categories(text: str, limit: int = 8) -> list[str]:
    labels = {c["id"]: c["label"] for c in categories()}
    return [cid for _, _, cid in process.extract(text, labels, scorer=fuzz.WRatio, processor=utils.default_process,
                                                 limit=limit)]


WEAK_NAMES = {"abc", "xyz", "test", "shop", "store", "my shop", "my store", "demo", "new shop", "asdf", "qwerty"}


def weak_store_name(name: str) -> bool:
    n = name.strip().lower()
    return len(n) < 4 or n in WEAK_NAMES or len(set(n.replace(" ", ""))) <= 2


def suggest_store_names(full_name: str, category_label: str, city: str | None) -> list[str]:
    first = full_name.split()[0]
    last = full_name.split()[-1]
    noun = category_label.split(" ")[0].split("/")[0]
    names = [f"{first}'s {noun} House", f"{last} {noun} Store"]
    names.append(f"{city} {noun} Co." if city else f"{first} {noun} Mart")
    return list(dict.fromkeys(names))


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def initials(name: str) -> str:
    return "".join(w[0] for w in name.split()[:2]).upper()


EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", re.I)
COMMON_DOMAINS = ["gmail.com", "yahoo.com", "yahoo.in", "outlook.com", "hotmail.com", "rediffmail.com", "icloud.com"]


def email_typo_fix(email: str) -> str | None:
    """A corrected address if the domain looks like a typo of a common one, else None."""
    local, _, domain = email.lower().rpartition("@")
    if domain in COMMON_DOMAINS:
        return None
    match = process.extractOne(domain, COMMON_DOMAINS, scorer=fuzz.ratio, score_cutoff=80)
    return f"{local}@{match[0]}" if match else None


# Free-text answers to chip questions, in English, Hinglish and Hindi.
WORDS = {
    "yes": {"yes", "y", "haan", "ha", "han", "ok", "okay", "sure", "हाँ", "हां", "correct", "right"},
    "no": {"no", "n", "nahi", "nahin", "na", "नहीं", "skip", "later", "baad"},
    "delivery": {"delivery", "deliver", "home", "ghar"},
    "pickup": {"pickup", "pick", "collect", "shop", "store", "dukaan"},
    "both": {"both", "dono", "दोनों", "dono hi"},
}


def read_choice(text: str, options: list[str]) -> str | None:
    """Map free text to one of the chip ids in options, or None if unclear."""
    t = text.strip().lower()
    if t in options:
        return t
    words = set(re.findall(r"\w+", t))
    hits = [o for o in options if words & WORDS.get(o, set())]
    return hits[0] if len(hits) == 1 else None


def parse_price(text: str) -> tuple[float, str | None] | None:
    """'180 for 500 g' -> (180.0, '500 g'); 'Rs 99' -> (99.0, None)."""
    t = text.replace(",", "")
    size = re.search(r"(\d+(?:\.\d+)?)\s*(kg|g|gm|gms|grams?|ml|l|ltr|litres?|pcs?|pieces?)\b", t, re.I)
    rest = t[: size.start()] + t[size.end():] if size else t
    price = re.search(r"\d+(?:\.\d+)?", rest)
    if not price or float(price.group()) <= 0:
        return None
    return float(price.group()), (f"{size.group(1)} {size.group(2)}" if size else None)
