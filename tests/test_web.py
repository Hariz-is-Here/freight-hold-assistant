from fastapi.testclient import TestClient

from fha.settings import load
from fha.web import auth
from fha.web.app import create_app, link_evidence, safe_name, sections

client = TestClient(create_app(load()), follow_redirects=False)


def test_passwords_are_hashed_and_checked():
    stored = auth.hash_password("a long test phrase")
    assert stored.startswith("scrypt$") and "a long test phrase" not in stored
    assert auth.check_password("a long test phrase", stored)
    assert not auth.check_password("a long test phrasE", stored)
    assert not auth.check_password("anything", "not a hash")


def test_pages_need_sign_in():
    for path in ("/lookup?q=IM260001", "/doc/BL_X.pdf", "/message/x.eml"):
        response = client.get(path)
        assert response.status_code == 303 and response.headers["location"] == "/signin"


def test_security_headers_are_set():
    response = client.get("/signin")
    assert response.status_code == 200
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"


def test_only_plain_file_names_are_served():
    assert safe_name("scan_20260608_0956_402.pdf")
    for bad in ("../.env", "..\\x.pdf", "a/b.pdf", ".env", "x.exe"):
        assert not safe_name(bad)


def test_evidence_becomes_links_and_text_is_escaped():
    html = str(link_evidence("<b> [documents/scan_1.pdf page 3 (scan)] email 20260604_0004.eml"))
    assert "&lt;b&gt;" in html
    assert 'href="/doc/scan_1.pdf#page=3"' in html and 'href="/message/20260604_0004.eml"' in html


def test_report_text_is_split_into_sections():
    head, parts = sections("IM260001 import\nB/L X\n\nD&D\n  KMRU1 40: 7 days\n    no recorded cause: 2 days")
    assert head == ["IM260001 import", "B/L X"]
    assert parts == [("D&D", [(1, "KMRU1 40: 7 days"), (2, "no recorded cause: 2 days")])]


def test_rate_limit_window():
    from fha.web.limits import RateLimit

    limit = RateLimit(2, 60)
    assert limit.allow("a") and limit.allow("a") and not limit.allow("a")
    assert limit.allow("b")
    limit.hits["a"][0] -= 61
    limit.hits["a"][1] -= 61
    assert limit.allow("a")
