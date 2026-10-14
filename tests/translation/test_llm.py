from types import SimpleNamespace

import pytest

from source.services.translation.llm import (
    BudgetExceeded, CostMeter, LLM, LLMError, cost_usd,
)


def test_cost_usd_uses_long_context_rate_above_200k():
    short = cost_usd("gemini-2.5-pro", 100_000, 10_000)
    long = cost_usd("gemini-2.5-pro", 300_000, 10_000)
    assert short == pytest.approx((100_000 * 1.25 + 10_000 * 10) / 1e6)
    assert long == pytest.approx((300_000 * 2.50 + 10_000 * 15) / 1e6)


def test_meter_groups_by_route_and_enforces_cap():
    m = CostMeter(max_usd=0.05)
    m.add("A:translate:tamil", "gemini-2.5-pro", 10_000, 1_000, 2.0)
    m.add("B:book:tamil", "gemini-2.5-pro", 10_000, 1_000, 3.0)
    assert set(m.by_route()) == {"A", "B"}
    assert m.by_route()["A"]["calls"] == 1
    m.check()  # 0.045 < 0.05
    m.add("A:review:tamil", "gemini-2.5-pro", 10_000, 1_000, 1.0)
    with pytest.raises(BudgetExceeded):
        m.check()


class _GenaiResp:
    def __init__(self, text, pin=100, pout=50, thoughts=10, finish="STOP"):
        self.text = text
        self.candidates = [SimpleNamespace(finish_reason=SimpleNamespace(name=finish))]
        self.usage_metadata = SimpleNamespace(
            prompt_token_count=pin, candidates_token_count=pout, thoughts_token_count=thoughts)


def _factory(script):
    """Return a gemini_factory whose client yields items from script (exceptions are raised)."""
    calls = []

    def factory(api_key):
        def generate_content(model, contents, config):
            calls.append((api_key, contents))
            item = script.pop(0)
            if isinstance(item, Exception):
                raise item
            if isinstance(item, tuple):
                return _GenaiResp(*item[:1], finish=item[1])
            return _GenaiResp(item)
        return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    return factory, calls


def test_gemini_retries_then_falls_back_to_second_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY", "k1")
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY1", "k2")
    factory, calls = _factory([RuntimeError("503")] * 3 + ["ok"])
    llm = LLM(CostMeter(), judge_model="gemini-2.5-pro", gemini_factory=factory, sleep=lambda s: None)
    assert llm.gemini("p", "s", 0.5, tag="A:x") == "ok"
    assert [k for k, _ in calls] == ["k1", "k1", "k1", "k2"]
    assert llm.meter.by_tag["A:x"]["output_tokens"] == 60  # candidates + thoughts


def test_gemini_max_tokens_raises_immediately_without_retry_and_is_metered(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY", "k1")
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY1", "k2")
    factory, calls = _factory([("partial", "MAX_TOKENS"), "ok"])
    sleeps = []
    llm = LLM(CostMeter(), judge_model="gemini-2.5-pro", gemini_factory=factory, sleep=sleeps.append)
    with pytest.raises(LLMError, match="MAX_TOKENS"):
        llm.gemini("p", "s", 0.5, tag="A:x")
    assert len(calls) == 1 and sleeps == []
    assert llm.meter.by_tag["A:x"]["calls"] == 1


def test_gemini_safety_stop_counts_as_failed_attempt_then_retries(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY", "k1")
    monkeypatch.delenv("GOOGLE_GENAI_API_KEY1", raising=False)
    factory, calls = _factory([("blocked", "SAFETY"), "ok"])
    sleeps = []
    llm = LLM(CostMeter(), judge_model="gemini-2.5-pro", gemini_factory=factory, sleep=sleeps.append)
    assert llm.gemini("p", "s", 0.5, tag="A:x") == "ok"
    assert len(calls) == 2 and sleeps == [5]


def test_gemini_safety_every_attempt_raises_and_skips_final_sleep(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY", "k1")
    monkeypatch.delenv("GOOGLE_GENAI_API_KEY1", raising=False)
    factory, calls = _factory([("x", "SAFETY")] * 3)
    sleeps = []
    llm = LLM(CostMeter(), judge_model="gemini-2.5-pro", gemini_factory=factory, sleep=sleeps.append)
    with pytest.raises(LLMError):
        llm.gemini("p", "s", 0.5, tag="A:x")
    assert len(calls) == 3 and sleeps == [5, 10]


def test_gemini_raises_after_all_keys_fail(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY", "k1")
    monkeypatch.delenv("GOOGLE_GENAI_API_KEY1", raising=False)
    factory, _ = _factory([RuntimeError("boom")] * 3)
    llm = LLM(CostMeter(), judge_model="gemini-2.5-pro", gemini_factory=factory, sleep=lambda s: None)
    with pytest.raises(LLMError):
        llm.gemini("p", "s", 0.5, tag="A:x")


def test_gemini_json_retries_once_on_bad_json(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY", "k1")
    factory, calls = _factory(["not json", '{"a": 1}'])
    llm = LLM(CostMeter(), judge_model="gemini-2.5-pro", gemini_factory=factory, sleep=lambda s: None)
    assert llm.gemini_json("p", "s", 0.5, tag="A:x") == {"a": 1}
    assert "Return valid JSON only." in calls[1][1]


def test_gemini_json_model_override_is_called_and_metered_at_its_price(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY", "k1")
    models = []

    def factory(api_key):
        def generate_content(model, contents, config):
            models.append(model)
            return _GenaiResp('{"a": 1}', pin=100_000, pout=0, thoughts=0)
        return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))

    llm = LLM(CostMeter(), judge_model="gemini-2.5-pro", gemini_factory=factory, sleep=lambda s: None)
    assert llm.gemini_json("p", "s", 0.0, tag="A:x", model="gemini-2.5-flash") == {"a": 1}
    assert llm.gemini_json("p", "s", 0.0, tag="A:y") == {"a": 1}
    assert models == ["gemini-2.5-flash", "gemini-2.5-pro"]
    assert llm.meter.by_tag["A:x"]["usd"] == pytest.approx(0.03)
    assert llm.meter.by_tag["A:y"]["usd"] == pytest.approx(0.125)


def test_gemini_checks_budget_before_calling(monkeypatch):
    monkeypatch.setenv("GOOGLE_GENAI_API_KEY", "k1")
    factory, calls = _factory(["ok"])
    meter = CostMeter(max_usd=0.0)
    llm = LLM(meter, judge_model="gemini-2.5-pro", gemini_factory=factory, sleep=lambda s: None)
    with pytest.raises(BudgetExceeded):
        llm.gemini("p", "s", 0.5, tag="A:x")
    assert calls == []


def test_judge_model_defaults_from_env(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    llm = LLM(CostMeter())
    assert llm.judge_model == "gemini-2.5-pro" and llm.same_model_judge
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    llm = LLM(CostMeter())
    assert llm.judge_model == "claude-opus-5-5" and not llm.same_model_judge


def test_claude_judge_parses_structured_output():
    sent = {}

    def create(**kw):
        sent.update(kw)
        return SimpleNamespace(
            stop_reason="end_turn", model="claude-opus-5-5",
            content=[SimpleNamespace(type="thinking", thinking=""),
                     SimpleNamespace(type="text", text='{"ok": true}')],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=200))

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    llm = LLM(CostMeter(), judge_model="claude-opus-5-5", claude_factory=lambda: client)
    assert llm.judge_json("p", "s", {"type": "object"}, tag="judge:A:tamil") == {"ok": True}
    assert "temperature" not in sent
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert llm.meter.by_tag["judge:A:tamil"]["usd"] == pytest.approx((1000 * 4 + 200 * 20) / 1e6)


def test_claude_refusal_raises():
    resp = SimpleNamespace(stop_reason="refusal", model="claude-opus-5-5", content=[],
                           usage=SimpleNamespace(input_tokens=1, output_tokens=0),
                           stop_details=SimpleNamespace(category="other", explanation="x"))
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: resp)))
    llm = LLM(CostMeter(), judge_model="claude-opus-5-5", claude_factory=lambda: client)
    with pytest.raises(LLMError):
        llm.judge_json("p", "s", {"type": "object"}, tag="judge:x")


def test_meter_reads_are_safe_during_concurrent_adds():
    import threading

    m = CostMeter()
    errors: list[BaseException] = []
    stop = threading.Event()
    n_threads, per_thread = 4, 300

    def writer(t):
        try:
            for i in range(per_thread):
                m.add(f"A:w{t}:{i}", "gemini-2.5-pro", 10, 10, 0.0)  # every add is a new tag
        except BaseException as e:
            errors.append(e)

    def reader():
        try:
            while not stop.is_set():
                m.check()
                m.by_route()
                m.total_usd
        except BaseException as e:
            errors.append(e)

    r = threading.Thread(target=reader)
    writers = [threading.Thread(target=writer, args=(t,)) for t in range(n_threads)]
    r.start()
    for w in writers:
        w.start()
    for w in writers:
        w.join()
    stop.set()
    r.join()

    assert errors == []
    assert m.by_route()["A"]["calls"] == n_threads * per_thread
    assert len(m.by_tag) == n_threads * per_thread
