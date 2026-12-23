from app import rules


def test_phone():
    assert rules.normalize_phone("+91 98765 43210") == "9876543210"
    assert rules.normalize_phone("12345") is None
    assert rules.normalize_phone("5876543210") is None  # Indian mobiles start 6-9


def test_name():
    assert rules.clean_name("sai  vamsi rao") == "Sai Vamsi Rao"
    assert rules.clean_name("साई वम्सी") == "साई वम्सी"
    assert rules.clean_name("abc123") is None


def test_categories():
    assert rules.match_categories("Homemade mango pickles, papads and sweets")[:2] == ["food", "snacks"]
    assert rules.match_categories("mango pikles")[0] == "food"  # typo
    assert rules.match_categories("cotton sarees and kurtis")[0] == "sarees_dresses"
    assert rules.match_categories("blah blah") == []


def test_store_names():
    assert rules.weak_store_name("abc") and rules.weak_store_name("aaaa") and not rules.weak_store_name("Amma Pickles")
    assert rules.suggest_store_names("Sai Vamsi Rao", "Food", "Durg") == ["Sai's Food House", "Rao Food Store", "Durg Food Co."]


def test_email_typo():
    assert rules.email_typo_fix("x@gmal.com") == "x@gmail.com"
    assert rules.email_typo_fix("x@gmail.com") is None
    assert rules.email_typo_fix("x@heits.in") is None


def test_choice_and_price():
    assert rules.read_choice("dono", ["delivery", "pickup", "both"]) == "both"
    assert rules.read_choice("maybe", ["yes", "no"]) is None
    assert rules.parse_price("180 for 500 g") == (180.0, "500 g")
    assert rules.parse_price("Rs 99") == (99.0, None)
    assert rules.parse_price("free") is None
