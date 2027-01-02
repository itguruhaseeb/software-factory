import json

from factory import features as F


def write(tmp_path, items):
    (tmp_path / F.FILE).write_text(json.dumps({"features": items}))


def test_load_and_next_failing(tmp_path):
    write(tmp_path, [
        {"id": "F1", "description": "a", "steps": ["s"], "passes": True},
        {"id": "F2", "description": "b", "steps": ["s"], "passes": False},
        {"id": "F3", "description": "c", "steps": ["s"], "passes": False, "tries": 3},
        {"id": "F4", "description": "d", "steps": ["s"], "passes": False},
    ])
    feats = F.load(tmp_path)
    assert [f.id for f in F.next_failing(feats, limit=5, max_tries=3)] == ["F2", "F4"]
    assert [f.id for f in F.next_failing(feats, limit=1, max_tries=3)] == ["F2"]


def test_duplicate_ids_rejected(tmp_path):
    write(tmp_path, [{"id": "F1", "description": "a"}, {"id": "F1", "description": "b"}])
    try:
        F.load(tmp_path)
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_tampering_detected():
    before = [F.Feature("F1", "a", ["s"]), F.Feature("F2", "b", ["s"])]
    removed = [F.Feature("F1", "a", ["s"])]
    rewritten = [F.Feature("F1", "a", ["easier"]), F.Feature("F2", "b", ["s"])]
    self_passed = [F.Feature("F1", "a", ["s"], passes=True), F.Feature("F2", "b", ["s"])]
    assert "feature F2 was removed" in F.check_no_tampering(before, removed)
    assert "feature F1 was rewritten" in F.check_no_tampering(before, rewritten)
    assert "feature F1 was marked passing outside the gate" in F.check_no_tampering(before, self_passed)
    assert F.check_no_tampering(before, before) == []


def test_added_features_are_tampering():
    before = [F.Feature("F1", "a", ["s"])]
    added = [F.Feature("F1", "a", ["s"]), F.Feature("F2", "easy win", ["s"])]
    assert F.check_no_tampering(before, added) == ["feature F2 was added"]


def test_save_roundtrip(tmp_path):
    feats = [F.Feature("F1", "a", ["s"], tries=2, last_reason="tests failed")]
    F.save(tmp_path, feats)
    F.save_state(tmp_path, feats, {"F1": "fail"})
    loaded = F.load(tmp_path)[0]
    assert (loaded.tries, loaded.last_reason) == (2, "tests failed")


def test_plan_and_bookkeeping_live_in_two_files(tmp_path):
    """feature_list.json holds the plan and the pass marks only, so review branches never conflict on it."""
    feats = [F.Feature("F1", "a", ["s"], tries=2, last_reason="tests failed")]
    F.save(tmp_path, feats)
    F.save_state(tmp_path, feats, {"F1": "fail"})
    plan = json.loads((tmp_path / F.FILE).read_text())["features"][0]
    assert set(plan) == {"id", "category", "description", "steps", "passes"}
    state = json.loads((tmp_path / F.STATE_FILE).read_text())["features"]["F1"]
    assert state["tries"] == 2 and state["last_result"] == "fail"


def test_old_files_with_tries_still_load(tmp_path):
    write(tmp_path, [{"id": "F1", "description": "a", "steps": ["s"], "tries": 2, "last_reason": "old"}])
    f = F.load(tmp_path)[0]
    assert (f.tries, f.last_reason) == (2, "old")


def test_bad_files_give_clear_errors(tmp_path):
    import pytest
    (tmp_path / F.FILE).write_text("{not json")
    with pytest.raises(F.FeatureListError, match="not valid JSON"):
        F.load(tmp_path)
    (tmp_path / F.FILE).write_text('{"features": [{"description": "no id"}]}')
    with pytest.raises(F.FeatureListError, match='"id"'):
        F.load(tmp_path)


def test_next_id():
    assert F.next_id([]) == "F001"
    assert F.next_id([F.Feature("F001", "a"), F.Feature("F007", "b"), F.Feature("login", "c")]) == "F008"


def test_the_tries_can_come_from_somewhere_else(tmp_path):
    """state = "branch": the bookkeeping is not a file next to the feature list."""
    write(tmp_path, [{"id": "F1", "description": "a", "steps": ["s"]}, {"id": "F2", "description": "b"}])
    (tmp_path / F.STATE_FILE).write_text(json.dumps({"features": {"F1": {"tries": 9}}}))
    kept_elsewhere = F.parse_state(json.dumps({"features": {"F2": {"tries": 2, "last_reason": "a test failed"}}}))
    feats = F.load(tmp_path, state=kept_elsewhere)
    assert [(f.id, f.tries, f.last_reason) for f in feats] == [("F1", 0, ""), ("F2", 2, "a test failed")]
    assert [f.tries for f in F.load(tmp_path)] == [9, 0]                    # left out: the file in the folder, as before
    assert [f.tries for f in F.load(tmp_path, state={})] == [0, 0]          # an empty one is not "left out"
    for text in (None, "", "{not json", "[]", '{"features": []}'):          # text that cannot be used counts as empty
        assert F.parse_state(text) == {}
    assert [f.id for f in F.parse('[{"id": "F1", "description": "a"}]')] == ["F1"]
