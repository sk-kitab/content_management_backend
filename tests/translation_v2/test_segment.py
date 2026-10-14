from source.services.translation.languages import get
from source.services.translation_v2 import segment


def test_ids_kinds_and_labels(chapters):
    paras = segment.segment(chapters)
    by = {p.para_id: p for p in paras}
    assert [p.para_id for p in paras] == ["c0.p0", "c0.p1", "c0.p2", "c1.p0", "c1.p1", "c1.p2", "c2.p0", "c2.p1"]
    assert by["c0.p0"].label == "learn" and by["c0.p0"].text == "Discover how rest works."
    assert by["c1.p0"].label == "key_idea:1:1" and by["c1.p0"].text == "Sleep beats every gadget."
    assert by["c1.p0"].prefix == "### **" and by["c1.p0"].suffix == "**"
    assert by["c2.p0"].label == "final" and by["c2.p0"].kind == "structural" and not by["c2.p0"].translatable
    assert by["c1.p2"].kind == "verbatim" and not by["c1.p2"].translatable   # "---" has no letters


def test_hash_stable_and_local(chapters):
    a = segment.segment(chapters)
    b = segment.segment(chapters)
    assert [p.source_hash for p in a] == [p.source_hash for p in b]
    chapters["1"]["content"] = "Sleep is the only recovery tool.\n\n---"
    c = segment.segment(chapters)
    changed = [x.para_id for x, y in zip(a, c) if x.source_hash != y.source_hash]
    assert changed == ["c1.p1"]
    assert segment.book_hash(a) != segment.book_hash(c)


def test_assemble_round_trip_english(chapters):
    paras = segment.segment(chapters)
    out = segment.assemble(paras, {p.para_id: p.text for p in paras}, None)
    assert out == chapters


def test_assemble_localises_headings(chapters):
    tamil = get("tamil")
    paras = segment.segment(chapters)
    finals = {p.para_id: "உரை" for p in paras if p.translatable}
    out = segment.assemble(paras, finals, tamil)
    assert out["1"]["title"] == f"### **{tamil.format_key_idea(1, 1)}: உரை**"
    assert out["0"]["title"] == f"### **{tamil.learn_heading}: உரை**"
    assert out["2"]["title"] == f"### **{tamil.final_heading}**"
    assert out["1"]["content"] == "உரை\n\n---"     # verbatim paragraph passes through


def test_title_only_chapter_with_empty_content():
    paras = segment.segment({"0": {"title": '### **Final "Big-Idea" Summary**', "content": ""}})
    assert [p.para_id for p in paras] == ["c0.p0"]
    assert segment.assemble(paras, {}, get("tamil")) == {"0": {"title": f"### **{get('tamil').final_heading}**", "content": ""}}


def test_list_shaped_chapters_are_normalised():
    raw = [{"chapter": 1, "title": "Intro", "content": "Hello world."}]
    paras = segment.segment(raw)
    assert [p.para_id for p in paras] == ["c1.p0", "c1.p1"]


def test_partial_bold_is_not_a_wrapper():
    paras = segment.segment({"0": {"title": "T", "content": "**Bold** and then plain."}})
    body = paras[1]
    assert body.prefix == "" and body.text == "**Bold** and then plain."


def test_to_markdown(chapters):
    md = segment.to_markdown(chapters)
    assert md.startswith("### **What You'll Take Away?") and "Rest well" in md
