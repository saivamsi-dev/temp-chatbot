from app import pincode

# Shape of a real reply from api.zippopotam.us/in/490006 (checked 2026-12-17).
REPLY = {"country": "India", "post code": "490006", "places": [
    {"place name": "Bhilai Civic Centre", "longitude": "81.9627", "latitude": "21.3244", "state": "Chattisgarh"}]}


def test_parse_api():
    assert pincode.parse_api(REPLY) == {"city": None, "state": "Chhattisgarh", "areas": ["Bhilai Civic Centre"]}
    assert pincode.parse_api({"places": []}) is None
    assert pincode.parse_api(["junk"]) is None
    long = {"places": [{"place name": "x" * 500 + "<b>", "state": 7}]}
    assert len(pincode.parse_api(long)["areas"][0]) == 60  # outside data is trimmed, non-strings dropped


def test_outdated_data_corrected():
    hyd = pincode.parse_api({"places": [{"place name": "Gurgaon H O", "state": "Andhra Pradesh"}]})
    assert hyd["areas"] == ["Gurgaon"]
    assert pincode.fix_state("500016", hyd)["state"] == "Telangana"
    assert pincode.fix_state("530017", hyd)["state"] == "Andhra Pradesh"  # real Andhra pincodes untouched
    assert pincode.fix_state("194101", {"state": "Jammu and Kashmir"})["state"] == "Ladakh"
    assert pincode.fix_state("500016", None) is None


def test_state_spellings():
    assert pincode.canonical_state("Chattisgarh") == "Chhattisgarh"
    assert pincode.canonical_state("tamil nadu") == "Tamil Nadu"
    assert pincode.canonical_state("Andaman & Nicobar Islands") == "Andaman and Nicobar Islands"


def test_lookup_local_then_online_then_cache(monkeypatch):
    assert pincode.lookup("490006")["city"] == "Durg"  # local file, no network
    calls = []
    monkeypatch.setattr(pincode, "fetch_online", lambda pin: calls.append(pin) or {"city": None, "state": "Telangana", "areas": ["Ameerpet"]})
    # 979797 isn't in the pincode file, so it goes online (faked here).
    assert pincode.lookup("979797")["areas"] == ["Ameerpet"]
    assert pincode.lookup("979797")["state"] == "Telangana"
    assert calls == ["979797"]  # second time came from the cache
    monkeypatch.setattr(pincode, "fetch_online", lambda pin: None)
    assert pincode.lookup("999990") is None


def test_full_file_loaded():
    assert len(pincode.local()) > 19000
    assert pincode.lookup("500016")["state"] == "Telangana" and pincode.lookup("500016")["city"] == "Hyderabad"
    assert pincode.lookup("194101")["state"] == "Ladakh"  # file still says Jammu & Kashmir
    assert pincode.lookup("605001")["state"] == "Puducherry"
    assert "Maroda Bhilai" in pincode.lookup("490006")["areas"]
