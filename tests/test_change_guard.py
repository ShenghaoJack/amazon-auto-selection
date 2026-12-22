import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location("change_guard", Path(__file__).resolve().parents[1] / "scripts" / "change_guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def test_snapshot_report_detects_added_changed_and_deleted_without_data(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "steps").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "core" / "example.py").write_text("def calculate():\n    return 1\n", encoding="utf-8")
    (tmp_path / "steps" / "removed.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "data" / "secret.py").write_text("do not snapshot", encoding="utf-8")
    guard.snapshot(tmp_path, "before")
    (tmp_path / "core" / "example.py").write_text("def calculate():\n    return 2\n", encoding="utf-8")
    (tmp_path / "steps" / "removed.py").unlink()
    (tmp_path / "steps" / "added.py").write_text("value = 3\n", encoding="utf-8")
    before, after = guard.read_snapshot(tmp_path, "before"), guard.files(tmp_path)
    report = guard.render_report(before, after, "before")
    assert "data/secret.py" not in before
    assert "core/example.py（修改）" in report
    assert "steps/removed.py（删除）" in report
    assert "steps/added.py（新增）" in report
    assert "calculate" in report and "-    return 1" in report and "+    return 2" in report
    assert "待审查者逐项填写" in report


def test_snapshot_name_and_existing_snapshot_are_protected(tmp_path):
    with pytest.raises(ValueError):
        guard.snapshot(tmp_path, "../escape")
    guard.snapshot(tmp_path, "original")
    with pytest.raises(FileExistsError):
        guard.snapshot(tmp_path, "original")


def test_impact_reports_candidates_and_explicit_truncation():
    content = {"core/a.py": b"KEY = 1\n", "webui/a.js": b"KEY = 2\n"}
    matches, truncated = guard.candidate_matches(content, ["KEY"], 1)
    assert matches == ["core/a.py:1  [KEY]"]
    assert truncated


def test_frontend_typescript_is_in_snapshot_and_impact(tmp_path):
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "App.tsx").write_text("export const Widget = 1;", encoding="utf-8")
    content = guard.files(tmp_path)
    assert "frontend/src/App.tsx" in content
    assert guard.candidate_matches(content, ["Widget"])[0] == ["frontend/src/App.tsx:1  [Widget]"]


def test_verify_rejects_paths_outside_tests(tmp_path):
    (tmp_path / "tests").mkdir()
    with pytest.raises(ValueError):
        guard.verify(tmp_path, [], ["../test_any.py"])


def test_bad_syntax_is_not_reported_as_verified(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(SyntaxError):
        guard.verify(tmp_path, ["core/bad.py"], [])
