import pytest

from source.services.translation.llm import CostMeter
from source.services.translation_v2 import sarvam
from tests.translation_v2.fakes import FakeSarvamPost


def client(post, meter=None):
    return sarvam.SarvamClient(meter or CostMeter(), api_key="k", post=post, sleep=lambda s: None)


def test_pack_respects_limit_and_order():
    texts = ["a" * 900, "b" * 900, "c" * 900, "d" * 10]
    groups = sarvam.pack(texts, 2000)
    assert groups == [[0, 1], [2, 3]]
    for g in groups:
        assert len(sarvam.DELIM.join(texts[i] for i in g)) <= 2000


def test_split_long_on_sentences():
    text = ("This is one sentence. " * 150).strip()
    pieces = sarvam.split_long(text, 2000)
    assert all(len(p) <= 2000 for p in pieces) and " ".join(pieces) == text


def test_split_long_hard_splits_a_giant_sentence():
    text = "word " * 600
    pieces = sarvam.split_long(text.strip(), 2000)
    assert all(len(p) <= 2000 for p in pieces) and len(pieces) == 2


def test_translate_packs_and_splits_back():
    post = FakeSarvamPost()
    out = client(post).translate(["Hello there.", "Good bye.", ""], "ta-IN", tag="sarvam|b|tamil")
    assert out == ["சொல் சொல்.", "சொல் சொல்.", ""]
    assert len(post.payloads) == 1
    p = post.payloads[0]
    assert p["model"] == "sarvam-translate:v1" and p["mode"] == "formal" and p["source_language_code"] == "en-IN"


def test_piece_count_mismatch_falls_back_to_singles():
    post = FakeSarvamPost(script=[(200, {"translated_text": "merged into one"})])
    out = client(post).translate(["One.", "Two."], "ta-IN", tag="t")
    assert out == ["சொல்.", "சொல்."] and len(post.payloads) == 3


def test_long_paragraph_is_split_and_rejoined():
    post = FakeSarvamPost(transform=lambda s: s.upper())
    text = ("Short sentence here. " * 120).strip()
    out = client(post).translate([text], "ta-IN", tag="t")
    assert out == [text.upper()] and len(post.payloads) == 2


def test_retry_on_429_then_success():
    post = FakeSarvamPost(script=[(429, {"error": {"code": "rate_limit_exceeded_error"}})])
    assert client(post).translate(["Hi."], "ta-IN", tag="t") == ["சொல்."]
    assert len(post.payloads) == 2


def test_quota_error_raises():
    post = FakeSarvamPost(script=[(403, {"error": {"code": "insufficient_quota_error"}})])
    with pytest.raises(sarvam.SarvamQuotaError):
        client(post).translate(["Hi."], "ta-IN", tag="t")


def test_gives_up_after_four_5xx():
    post = FakeSarvamPost(script=[(500, {})] * 4)
    with pytest.raises(sarvam.SarvamError):
        client(post).translate(["Hi."], "ta-IN", tag="t")


def test_cost_is_metered_by_chars():
    meter = CostMeter()
    client(FakeSarvamPost(), meter).translate(["x" * 1000], "ta-IN", tag="sarvam|b|tamil")
    row = meter.by_tag["sarvam|b|tamil"]
    assert row["input_tokens"] == 1000
    assert row["usd"] == pytest.approx(1000 / 10_000 * sarvam.SARVAM_USD_PER_10K_CHARS)


def test_empty_translation_is_retried_then_succeeds():
    meter = CostMeter()
    post = FakeSarvamPost(script=[(200, {"translated_text": ""})])
    assert client(post, meter).translate(["Hi."], "ta-IN", tag="t") == ["சொல்."]
    assert len(post.payloads) == 2


def test_four_empty_translations_raise_and_are_not_metered():
    meter = CostMeter()
    post = FakeSarvamPost(script=[(200, {"translated_text": "   "})] * 4)
    with pytest.raises(sarvam.SarvamError, match="empty translation"):
        client(post, meter).translate(["Hi."], "ta-IN", tag="t")
    assert len(post.payloads) == 4
    assert "t" not in meter.by_tag


def test_transport_error_is_retried_then_succeeds():
    import httpx
    inner = FakeSarvamPost()
    calls = []

    def post(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise httpx.ConnectError("connection refused")
        return inner(payload)

    assert client(post).translate(["Hi."], "ta-IN", tag="t") == ["சொல்."]
    assert len(calls) == 2


def test_transport_errors_give_up_after_four_attempts():
    import httpx
    calls = []

    def post(payload):
        calls.append(payload)
        raise httpx.ReadTimeout("timed out")

    with pytest.raises(sarvam.SarvamError, match="ReadTimeout"):
        client(post).translate(["Hi."], "ta-IN", tag="t")
    assert len(calls) == 4
