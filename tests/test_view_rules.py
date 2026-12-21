from classroom_core.view_rules import ViewRules, apply_rules


def test_schuljahr_und_eindeutige_metadaten():
    sheet = {"key": "blatt", "title": "Blatt"}
    exercise = {"key": "a", "title": "A", "subject": "Mathe", "topic": "Zahlen", "display": "exercises"}
    entries = [sheet, exercise]
    lesson = {"date": "2026-07-30", "sections": [{"entries": entries}]}
    rules = ViewRules(year="2025", subject="Mathe", topic="Zahlen", category="sheets")
    assert apply_rules([lesson], rules)[0]["sections"][0]["entries"] == [{"title": "Blatt"}]
    assert not apply_rules([{**lesson, "date": "2026-07-31"}], rules)
    entries.append({"key": "b", "title": "B", "subject": "Info"})
    assert not apply_rules([lesson], ViewRules(subject="Info", topic="Zahlen"))
    assert not apply_rules([lesson], rules)
    assert sheet == {"key": "blatt", "title": "Blatt"}
