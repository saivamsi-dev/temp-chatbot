"""Walks the storyboard conversation end to end through the HTTP API."""


def test_storyboard_walkthrough(client, login):
    h, turn = login(language="en")
    assert turn["step"] == "full_name"

    def say(**body):
        r = client.post("/onboarding/reply", json=body, headers=h)
        assert r.status_code == 200, r.text
        return r.json()

    t = say(text="123")
    assert t["step"] == "full_name" and "doesn't look like a name" in t["messages"][0]
    t = say(text="sai vamsi rao")
    assert t["fields"]["full_name"] == "Sai Vamsi Rao" and t["step"] == "what_you_sell"

    t = say(text="Homemade mango pickles, papads and sweets")
    assert t["step"] == "categories" and t["multi"]
    assert [c["id"] for c in t["chips"] if c["selected"]] == ["food", "snacks"]
    t = say(chips=["food", "snacks"])
    assert t["fields"]["categories"] == ["food", "snacks"] and t["step"] == "store_name"

    t = say(text="abc")  # weak name: nudged, not blocked
    assert t["step"] == "store_name" and [c["id"] for c in t["chips"]][0] == "keep"
    t = say(text="Amma Pickles")
    assert t["fields"]["store_name"] == "Amma Pickles" and t["step"] == "logo"
    assert t["card"] == {"type": "logo_preview", "initials": "AP"}

    t = say(chips=["use_initials"])
    t = say(text="49000")
    assert t["step"] == "pincode" and "6 digits" in t["messages"][0]
    t = say(text="490006")
    assert t["fields"]["city"] == "Durg" and t["step"] == "area"
    assert "Maroda Bhilai" in [c["id"] for c in t["chips"]]
    t = say(text="maroda")  # typed, matched to the list
    assert t["fields"]["area"] == "Maroda Bhilai" and t["step"] == "door"
    t = say(text="G-pocket")
    t = say(text="30/A")
    assert t["step"] == "delivery_mode"

    t = say(text="dono")
    assert t["fields"]["delivery_mode"] == "both" and t["step"] == "delivery_radius"
    t = say(chips=["5"])

    t = say(text="priya.seller@gmal.com")
    assert t["step"] == "email" and "gmail.com" in t["messages"][0]
    t = say(chips=["yes"])
    assert t["fields"]["email"] == "priya.seller@gmail.com"

    t = say(chips=["no"])
    assert t["step"] == "review" and t["progress"]["done"] == t["progress"]["total"]

    # Edit from review: go back to the store name, change it, land on review again.
    t = client.post("/onboarding/edit/store_name", headers=h).json()
    assert t["step"] == "store_name"
    t = say(text="Amma Homemade Pickles")
    assert t["step"] == "review" and t["fields"]["logo"]["value"] == "AH"

    # The store can't be created without accepting the Terms.
    t = client.post("/onboarding/create-store", json={"accept_terms": False}, headers=h).json()
    assert t["step"] == "review" and t["store"] is None
    t = client.post("/onboarding/create-store", json={"accept_terms": True}, headers=h).json()
    assert t["store"]["link"].endswith("amma-homemade-pickles") and t["step"] == "done"
    assert t["card"]["type"] == "store_link"
    assert client.post("/onboarding/edit/store_name", headers=h).status_code == 409


def test_resume_and_referral_link(client, login):
    h, turn = login(phone="9000000001", referral_code="sai2024", language="hi")
    assert "full name" in turn["messages"][0]  # Hindi was removed: unknown languages fall back to English
    client.post("/onboarding/reply", json={"text": "Ravi Kumar"}, headers=h)
    h2, turn = login(phone="9000000001")  # sign in again: same place, old token gone
    assert turn["step"] == "what_you_sell" and turn["fields"]["referral_code"] == "SAI2024"
    assert client.get("/onboarding", headers=h).status_code == 401


def test_store_name_taken(client, login):
    h, _ = login(phone="9000000002")
    for body in ({"text": "Meena Devi"}, {"text": "sarees"}, {"chips": ["sarees_dresses"]}, {"text": "Meena Sarees"}):
        t = client.post("/onboarding/reply", json=body, headers=h).json()
    assert t["step"] == "logo"
    from app import shopzzy
    shopzzy.create_store("9999999999", {"store_name": "Meena Sarees"})
    t = client.post("/onboarding/edit/store_name", headers=h).json()
    t = client.post("/onboarding/reply", json={"text": "meena  SAREES"}, headers=h).json()
    assert "already taken" in t["messages"][0]


def test_pincode_found_online_asks_city_and_area(client, login, monkeypatch):
    from app import pincode
    monkeypatch.setattr(pincode, "fetch_online",
                        lambda pin: {"city": None, "state": "Telangana", "areas": ["Ameerpet", "Begumpet", "Punjagutta"]})
    h, _ = login(phone="9000000005")
    say = lambda **b: client.post("/onboarding/reply", json=b, headers=h).json()
    for b in ({"text": "Ravi Kumar"}, {"text": "mobile phones and chargers"}, {"chips": ["mobile_accessories"]},
              {"text": "Ravi Mobiles"}, {"chips": ["later"]}):
        t = say(**b)
    t = say(text="989898")  # not in the pincode file: goes to the (faked) online lookup
    assert t["step"] == "city_state" and t["messages"] == ["That's in Telangana.", "Which town or city in Telangana?"]
    t = say(text="hyderabad")
    assert t["step"] == "area" and [c["id"] for c in t["chips"]] == ["Ameerpet", "Begumpet", "Punjagutta"]
    t = say(text="ameerpet")  # typed, matched to the list's spelling
    assert t["fields"]["area"] == "Ameerpet" and t["step"] == "door"
    t = say(text="12-2-34")
    assert t["messages"] == ["And the street or a landmark?"]


def test_pincode_retry_at_city_question(client, login, monkeypatch):
    from app import pincode
    monkeypatch.setattr(pincode, "fetch_online", lambda pin: None)
    h, _ = login(phone="9000000006")
    say = lambda **b: client.post("/onboarding/reply", json=b, headers=h).json()
    for b in ({"text": "Ravi Kumar"}, {"text": "pickles"}, {"chips": ["food"]}, {"text": "Ravi Pickles"}, {"chips": ["later"]}):
        say(**b)
    t = say(text="989898")  # unknown pincode
    assert t["step"] == "city_state"
    t = say(text="979797")  # still unknown: asked again, not skipped
    assert t["step"] == "city_state" and t["fields"]["pincode"] == "979797"
    t = say(text="532127")  # a real one: found now
    assert t["fields"]["city"] == "Srikakulam" and t["step"] == "area"


def png_bytes(size=(4, 4)):
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.effect_noise(size, 90).save(out, "PNG")
    return out.getvalue()


def test_upload_checks(client, login):
    h, _ = login(phone="9000000003")
    png = png_bytes()
    r = client.post("/onboarding/uploads/logo", files={"file": ("x.png", png)}, headers=h)
    assert r.status_code == 200 and r.json()["fields"]["logo"]["url"].endswith((".png", ".webp"))
    r = client.post("/onboarding/uploads/logo", files={"file": ("x.png", b"<script>")}, headers=h)
    assert r.status_code == 415
    r = client.post("/onboarding/uploads/product", files={"file": ("x.png", png)}, headers=h)
    assert r.status_code == 409


def test_otp_guards(client):
    assert client.post("/auth/otp/send", json={"phone": "123"}).status_code == 422
    assert client.post("/auth/otp/send", json={"phone": "9000000004"}).status_code == 200
    assert client.post("/auth/otp/send", json={"phone": "9000000004"}).status_code == 429
    for _ in range(5):
        assert client.post("/auth/otp/verify", json={"phone": "9000000004", "otp": "000000"}).status_code == 401
    # Locked after 5 wrong tries, even with the right code.
    assert client.post("/auth/otp/verify", json={"phone": "9000000004", "otp": "123456"}).status_code == 401


def test_crud_and_reset_keyed_by_phone(client, login):
    from app import db, shopzzy

    # (a) Create & Read: initialize clean human-readable entry under normalized phone key on OTP verify
    h, _ = login(phone="9000000007")
    store_after_login = db.read_store()
    assert "9000000007" in store_after_login
    entry = store_after_login["9000000007"]
    assert set(entry.keys()) == {"phone", "status", "updated_at"}
    assert entry["phone"] == "9000000007" and entry["status"] == "in_progress"
    for forbidden in ("meta", "profile", "assets", "lang", "reset_epoch", "reset_at", "created_at", "logo_url", "email"):
        assert forbidden not in entry

    say = lambda **b: client.post("/onboarding/reply", json=b, headers=h).json()
    for b in ({"text": "Meera Nair"}, {"text": "spices"}, {"chips": ["food"]}, {"text": "Meera Spices"}):
        say(**b)
    png = png_bytes()
    up = client.post("/onboarding/uploads/logo", files={"file": ("logo.png", png)}, headers=h)
    assert up.status_code == 200
    logo_url = up.json()["fields"]["logo"]["url"]
    assert logo_url.startswith("/uploads/9000000007/")
    served = client.get(logo_url)
    assert served.status_code == 200 and served.headers["content-type"].startswith("image/")

    entry_mid = db.read_store()["9000000007"]
    assert entry_mid["full_name"] == "Meera Nair"
    assert entry_mid["logo_url"] == logo_url
    assert entry_mid["status"] == "in_progress"
    assert db.store_file().name == "sellers.json"
    assert db.images_dir().name == "images"

    # (c) Start Over mid-chat wipes saved data/uploads while keeping the same phone key and session logged in
    mid_reset = client.post("/onboarding/reset", headers=h)
    assert mid_reset.status_code == 200
    assert mid_reset.json()["step"] == "full_name"
    assert client.get(logo_url).status_code == 404
    assert db.cloud or not (db.images_dir() / "9000000007").exists()
    store_mid_reset = db.read_store()
    assert list(store_mid_reset.keys()).count("9000000007") == 1
    assert set(store_mid_reset["9000000007"].keys()) == {"phone", "status", "updated_at"}
    assert store_mid_reset["9000000007"]["status"] == "in_progress"
    assert client.get("/onboarding", headers=h).json()["step"] == "full_name"

    # Rapid idempotent Start Over + stale in-flight session protection
    stale_s = db.load_session_by_phone("9000000007")[0]
    rapid_reset = client.post("/onboarding/reset", headers=h)
    assert rapid_reset.status_code == 200 and rapid_reset.json()["step"] == "full_name"
    try:
        db.save_session({**stale_s, "fields": {"full_name": "Stale Ghost"}})
        assert False, "Expected StaleSessionError"
    except db.StaleSessionError:
        pass
    assert client.get("/onboarding", headers=h).json()["fields"] == {}

    # Complete onboarding through review (skipping email & referral -> omitted from sellers.json)
    for b in ({"text": "Meera Nair"}, {"text": "spices"}, {"chips": ["food"]}, {"text": "Meera Spices"},
              {"chips": ["use_initials"]}, {"text": "490006"}, {"chips": ["Maroda Bhilai"]}, {"text": "12"},
              {"text": "Main Rd"}, {"chips": ["delivery"]}, {"chips": ["5"]}, {"chips": ["skip"]}, {"chips": ["no"]}):
        t = say(**b)
    assert t["step"] == "review"

    entry_review = db.read_store()["9000000007"]
    assert "email" not in entry_review and "referral_code" not in entry_review and "logo_url" not in entry_review
    assert entry_review["address"] == {
        "door": "12",
        "street": "Main Rd",
        "area": "Maroda Bhilai",
        "city": "Durg",
        "state": "Chhattisgarh",
        "pincode": "490006",
    }
    assert entry_review["delivery"] == {"mode": "delivery", "radius_km": "5"}

    # (b) Update via Edit: updates only that field inside existing phone key and returns to review cleanly
    assert client.post("/onboarding/edit/full_name", headers=h).json()["step"] == "full_name"
    updated_turn = say(text="Meera Krishnan")
    assert updated_turn["step"] == "review"
    assert updated_turn["fields"]["full_name"] == "Meera Krishnan"
    entry_edited = db.read_store()["9000000007"]
    assert entry_edited["full_name"] == "Meera Krishnan"
    assert entry_edited["store_name"] == "Meera Spices"
    assert list(db.read_store().keys()).count("9000000007") == 1

    # (d) Create store -> clean live record, then Start Over after completion wipes cleanly
    done_turn = client.post("/onboarding/create-store", json={"accept_terms": True}, headers=h).json()
    assert done_turn["step"] == "done" and done_turn["store"]["name"] == "Meera Spices"
    entry_done = db.read_store()["9000000007"]
    assert entry_done["status"] == "live"
    assert entry_done["terms_accepted"] is True
    assert entry_done["store_slug"] == "meera-spices"
    assert entry_done["store_link"].endswith("/meera-spices")
    for forbidden in ("meta", "profile", "assets", "lang", "reset_epoch", "reset_at", "created_at", "name_key", "referred"):
        assert forbidden not in entry_done

    post_complete_reset = client.post("/onboarding/reset", headers=h)
    assert post_complete_reset.status_code == 200
    fresh = post_complete_reset.json()
    assert fresh["step"] == "full_name" and fresh["progress"]["done"] == 0
    assert fresh["fields"] == {} and fresh["store"] is None

    entry_after = db.read_store()["9000000007"]
    assert set(entry_after.keys()) == {"phone", "status", "updated_at"}
    assert entry_after["status"] == "in_progress"
    assert client.get("/onboarding", headers=h).json()["step"] == "full_name"
    assert not shopzzy.store_name_taken("Meera Spices", "9000000008")


def test_name_and_link_have_one_owner(client):
    from app import db, flow, shopzzy
    a, b = "9000000021", "9000000022"
    first = shopzzy.create_store(a, {"store_name": "Tara Toys"})
    assert shopzzy.create_store(a, {"store_name": "Other"}) == first  # a retried request returns the same store
    assert shopzzy.store_name_taken("tara  TOYS", b) and not shopzzy.store_name_taken("Tara Toys", a)
    try:
        shopzzy.create_store(b, {"store_name": "Tara-Toys"})
        assert False, "Expected name_taken"
    except ValueError:
        pass
    db.reset_onboarding(a, flow.new_session(a))
    assert shopzzy.create_store(b, {"store_name": "Tara Toys"})["slug"] == "tara-toys"


def test_large_photo_fits_firestore():
    import pytest
    from app import db
    if not db.cloud:
        pytest.skip("only Firestore limits document size")
    small = db.cloud.shrink(png_bytes((2200, 2200)))
    assert len(small) <= db.cloud.MAX_IMAGE_BYTES and small[8:12] == b"WEBP"
    with pytest.raises(ValueError):
        db.cloud.shrink(b"\x89PNG\r\n\x1a\n" + b"0" * 10)
