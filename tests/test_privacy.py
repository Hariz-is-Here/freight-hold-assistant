import pytest

from fha.privacy.guard import EgressBlocked, Guard
from fha.privacy.local_names import NamesUnavailable
from fha.privacy.mask import Masker, Span, _resolve
from fha.privacy.vault import MemoryVault

VOCAB = frozenset({"please", "check", "the", "container", "tomorrow", "call", "documents", "for", "will", "collect"})


def fake_ic() -> str:
    return "-".join(["9001" + "01", "1" + "4", "56" + "78"])


def pieces(*parts: str) -> str:
    return "".join(parts)


def fake_mobile() -> str:
    return "01" + "2-345 " + "67" + "89"


@pytest.fixture
def vault():
    v = MemoryVault()
    v.add("PARTY", "Kenari Ujian Sdn Bhd", "test", "K0001")
    v.add("PERSON", "Rekaan Kenari binti Ujian", "test", "K0001")
    v.add("PHONE", "+60 " + fake_mobile()[1:], "test", "K0001")
    v.add("EMAIL", "siti@kenari.example", "test", "K0001")
    v.add("CHAT", "7" + "12345678", "test", "K0001")
    return v


def test_vault_tokens_are_stable_and_encrypted(vault):
    assert vault.add("PARTY", "KENARI UJIAN SDN. BHD.", "other", "K0001") == "[PARTY_K0001]"
    assert vault.token_for("PHONE", fake_mobile()) == "[PHONE_0001]"
    assert vault.token_for("EMAIL", "SITI@KENARI.EXAMPLE") == "[EMAIL_0001]"
    assert b"Kenari" not in b"".join(row["value_enc"] for row in vault._store)
    assert vault.reveal("Hi [PERSON_0001] of [PARTY_K0001]") == "Hi Rekaan Kenari binti Ujian of Kenari Ujian Sdn Bhd"


def test_alias_shares_token(vault):
    token = vault.add("PERSON", "Rekaan Kenari", "header", alias_of="[PERSON_0001]")
    assert token == "[PERSON_0001]"


def test_masks_known_values_and_variants(vault):
    masker = Masker(vault, VOCAB)
    text = "Kenari Ujian Sdn. Bhd. asked; Rekaan Kenari will collect. KENARI UJIAN too. Call " + fake_mobile() + "."
    out = masker.mask(text).text
    assert "Kenari" not in out and "KENARI" not in out and "Rekaan" not in out
    assert "[PARTY_K0001]" in out and "[PERSON_0001]" in out and "[PHONE_0001]" in out


def test_masks_patterns_and_rules():
    masker = Masker(MemoryVault(), VOCAB)
    text = (
        "Dear Encik Palsu Ujianwan,\n"
        "My IC is " + fake_ic() + ". Email me at palsu@ujian.example or " + fake_mobile() + ".\n"
        "Office: No. 2" + "1, Jalan Ujian 5, 420" + "00 Port Klang\n"
        "Attn: Sampelia Kenarisah\n"
        "Regards,\nNorkenari Ujiani\nKenari Ujian Sdn Bhd\n"
    )
    out = masker.mask(text).text
    for leaked in ("Palsu", "Ujianwan", fake_ic(), "palsu@", "Jalan Ujian", "Sampelia", "Norkenari", fake_mobile()):
        assert leaked not in out
    assert "[ID_NUMBER]" in out


def test_document_labels():
    masker = Masker(MemoryVault(), VOCAB)
    text = (
        "Driver: Kenari Ah Palsu   IC: " + fake_ic() + "   Vehicle: " + "WXY" + " 1234\n"
        "Payment: T/T 30 days. Bank A/C: 51" + "41-2345" + "67\n"
        "Signed for the Carrier (Orchid Line): Contoh Kenari Rekaan\n"
    )
    out = masker.mask(text).text
    assert "Kenari" not in out and fake_ic() not in out and "WXY" not in out and "2345" not in out
    assert "[VEHICLE_NO]" in out and "[ACCOUNT_NO]" in out and "Orchid Line" in out


def test_any_ic_shaped_number_is_masked_even_with_a_bad_date():
    masker = Masker(MemoryVault(), VOCAB)
    assert masker.mask("IC " + fake_ic().replace("-", "")).text == "IC [ID_NUMBER]"
    misread = "2026" + "13" + "01" + "2345"
    assert masker.mask("no. " + misread).text == "no. [ID_NUMBER]"
    short = "9001" + "011" + "4567"
    assert masker.mask("ID: " + short + " Licence CA-1466").text == "ID: [ID_NUMBER] Licence CA-1466"


def test_reference_numbers_are_not_touched(vault):
    masker = Masker(vault, VOCAB)
    text = "IM260001 B/L TJMR26001234 container CSQU3054383 K1/26/PKG/0001234 amount 24,438.55 on 05.11.2026"
    assert masker.mask(text).text == text


def test_tokens_are_left_alone(vault):
    masker = Masker(vault, VOCAB)
    assert masker.mask("Hi [PERSON_0001], see [PARTY_K0001]").text == "Hi [PERSON_0001], see [PARTY_K0001]"


class FakeNames:
    def __init__(self, names=None, down=False):
        self.names = names or []
        self.down = down

    def find_in_lines(self, lines):
        if self.down:
            raise NamesUnavailable("down")
        return [n for n in self.names if any(n in line for line in lines)]


def test_local_model_names_are_added_and_masked():
    vault = MemoryVault()
    masker = Masker(vault, VOCAB, names=FakeNames(["Kenarina Ujianti", "Port Klang"]))
    out = masker.mask("Please pass the documents to Kenarina Ujianti tomorrow.").text
    assert "Kenarina" not in out and "[PERSON_0001]" in out


def test_local_model_down_hides_unknown_words():
    masker = Masker(MemoryVault(), VOCAB, names=FakeNames(down=True))
    out = masker.mask("Please check the container for Kenarina tomorrow.").text
    assert out == "Please check the container for [NAME] tomorrow."


def test_guard_blocks_personal_data_and_images(vault):
    guard = Guard(Masker(vault, VOCAB, learn=False))
    guard.check("Please check [PERSON_0001] container IM260001")
    with pytest.raises(EgressBlocked):
        guard.check("Rekaan Kenari asked about IM260001")
    with pytest.raises(EgressBlocked):
        guard.check([{"role": "user", "content": "IC " + fake_ic()}])
    with pytest.raises(EgressBlocked):
        guard.check([{"type": "image_url", "image_url": "data:image/png;base64,AAAA"}])
    with pytest.raises(EgressBlocked):
        guard.check(b"raw bytes")


def test_scanned_text_mode_catches_ocr_damaged_numbers():
    masker = Masker(MemoryVault(), VOCAB)
    ic = fake_ic().replace("-", "")
    dotted = ic[:6] + "-" + ic[6:8] + "." + ic[8:]
    assert masker.mask("Driver 1C. " + dotted, noisy=True).text == "Driver 1C. [ID_NUMBER]"
    assert masker.mask(pieces("Tel +", "6", "0 1", "2-3", "45 ", "67a", "9"), noisy=True).text == "Tel [PHONE]"
    table = pieces("Contact +", "6", "0 1", "2-3", "45 ", "67", "89", "\n0.03 1.2")
    assert masker.mask(table, noisy=True).text == "Contact [PHONE]\n0.03 1.2"


def test_scanned_text_mode_leaves_shipping_numbers_alone():
    masker = Masker(MemoryVault(), VOCAB)
    text = "IM260001 B/L TJMR26001234 container CSQU3054383 K1/26/PKG/0001234 HS 72142000\nSI-26-1234 05/06/2026 1,234 3.482 16,483.79 TOTAL USD 24,438.55"
    assert masker.mask(text, noisy=True).text == text


def test_overlapping_masks_cover_both_pieces():
    phone = Span(0, 10, "PHONE", "x", "pattern")
    address = Span(6, 30, "ADDRESS", "y", "pattern")
    merged = _resolve([phone, address], [])
    assert [(s.start, s.end, s.kind) for s in merged] == [(0, 30, "ADDRESS")]
    longer = Span(0, 20, "PHONE", "x", "pattern")
    tail = Span(15, 22, "PERSON", "y", "rule")
    assert [(s.start, s.end, s.kind) for s in _resolve([longer, tail], [])] == [(0, 22, "PHONE")]


def test_label_rule_does_not_cut_a_word_to_dodge_the_colon():
    masker = Masker(MemoryVault(), VOCAB)
    assert masker.find("Driver Signature: ", noisy=True) == []


def test_scanned_phone_split_over_two_lines_is_masked():
    masker = Masker(MemoryVault(), VOCAB)
    assert masker.mask(pieces("call +", "6)", "\n", "12", "-34", "5 6", "789"), noisy=True).text == "call [PHONE]"


def test_bin_and_binti_names_are_masked_whole():
    masker = Masker(MemoryVault(), VOCAB)
    name = "Zorvat " + "bin " + "Qelmin"
    assert masker.mask("Driver Sign: " + name + " Vehicle", noisy=True).text.count("Zorvat") == 0
    out = masker.mask("collected by " + name + " today").text
    assert "Zorvat" not in out and "Qelmin" not in out
    assert "Pelican Shipping" in masker.mask("Pelican Shipping al Port").text


def test_dates_and_times_are_not_long_numbers():
    masker = Masker(MemoryVault(), VOCAB)
    text = "Sent: 2026-06-14 09:18 and 14-06-2026 0918hrs"
    assert masker.mask(text, noisy=True).text == text
    assert Guard(masker).findings(text) == {}


def test_trade_terms_are_not_learned_as_names():
    from fha.privacy.patterns import looks_like_person

    assert not looks_like_person("D&D", VOCAB)
    assert not looks_like_person("K1", VOCAB)
    assert not looks_like_person("PERSON_0068", VOCAB)
    assert looks_like_person("Sampel Kenari", VOCAB)
