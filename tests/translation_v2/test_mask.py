from source.services.translation_v2 import mask


def test_round_trip_with_renders():
    m, tmap = mask.mask("Gatorade beats water. Drink Gatorade.", ["Gatorade"])
    assert m == "⟦E0⟧ beats water. Drink ⟦E1⟧."
    out, lost = mask.restore("⟦E0⟧ நீரை வெல்லும். ⟦E1⟧ குடி.", tmap, {"Gatorade": "Gatorade"})
    assert out == "Gatorade நீரை வெல்லும். Gatorade குடி." and lost == []


def test_longest_match_and_word_bounds():
    m, tmap = mask.mask("NSF Certified for Sport, not NSF alone. Ice in Iceland is nice.",
                        ["NSF", "NSF Certified for Sport", "Ice"])
    assert list(tmap.values()) == ["NSF Certified for Sport", "NSF", "Ice"]
    assert "Iceland" in m and "nice" in m


def test_lost_and_duplicated_tokens():
    _, tmap = mask.mask("A Gatorade and B Gatorade", ["Gatorade"])
    _, lost = mask.restore("only ⟦E0⟧ ⟦E0⟧ here", tmap, {})
    assert sorted(lost) == ["⟦E0⟧", "⟦E1⟧"]


def test_stray_unknown_token_is_lost_and_removed():
    out, lost = mask.restore("text ⟦E7⟧ more", {}, {})
    assert lost == ["⟦E7⟧"] and "⟦" not in out


def test_present():
    assert mask.present("Drink Gatorade, skip Ice baths", ["Ice", "Gatorade", "Iceland"]) == ["Gatorade", "Ice"]


def test_no_entities():
    assert mask.mask("plain", []) == ("plain", {})
