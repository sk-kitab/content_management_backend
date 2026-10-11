from source.services.summarisation import summary_service as svc
from source.services.translation.languages import get


def _recorder():
    sent = []

    def call(user_prompt, system):
        sent.append((user_prompt, system))
        return f"out{len(sent)}"
    return call, sent


def test_english_prompts_unchanged_by_default(monkeypatch):
    call, sent = _recorder()
    monkeypatch.setattr(svc, "_call_gemini", call)
    assert svc.generate_summary("BOOK") == ("out1", "out2")
    assert sent[0] == ("Here is the Book\nBOOK", svc._KEY_IDEA_PROMPT)
    assert sent[1][1] == svc._BS_PROMPT
    assert "out1" in sent[1][0]


def test_output_language_appends_instruction_to_both_prompts():
    call, sent = _recorder()
    ta = get("tamil")
    svc.generate_summary("BOOK", output_language=ta, call=call)
    for _, system in sent:
        assert system.endswith("Use Western digits.")
        assert "Do not write the English headings." in system
        assert f'"Key Idea {{number}} of {{total}}" as "{ta.format_key_idea("{number}", "{total}")}"' in system
        assert f'"What you\'ll learn" as "{ta.learn_heading}"' in system
        assert f'the final summary heading as "{ta.final_heading}"' in system
        assert "Tamil (Tamil script)" in system
