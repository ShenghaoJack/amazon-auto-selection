import hashlib
import json
from types import SimpleNamespace

import pytest

from tools.attr_stability.step18_evidence import load_step17_rounds
from tools.attr_stability.step18_workspace import WorkspaceConflict


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False).encode("utf-8-sig")
    path.write_bytes(content)
    return {"sources": {"result": hashlib.sha256(content).hexdigest()}}


def test_rounds_follow_voter_labels_not_vote_order_or_current_value(tmp_path):
    directory = tmp_path / "17_属性标注"
    path = directory / "稳定性结果.json"
    state = _write(path, {
        "used_runs": ["a2", "a1"],
        "cells": {
            "5|attr.容量": {"agree": False, "values": [
                {"by": ["a2", "a3_conflict"], "value": "2 L"},
                {"by": ["a1"], "value": "1 L"},
            ], "third_judgment": {"value": "2L", "basis": "2L tank"}},
            "5|attr.容量_依据": {"values": [{"by": ["a1"], "value": "1 L tank"}]},
            "8|attr.容量": {"values": [
                {"by": ["a1"], "value": "<缺键>"}, {"by": ["a2"], "value": 0},
                {"by": ["a3_conflict"], "value": False}, {"by": [4], "value": "4 L"},
            ]},
            "8|attr.类型": {"values": [
                {"by": ["a1"], "value": {}}, {"by": ["fallback"], "value": "未明确"},
            ]},
        },
    })
    workspace = SimpleNamespace(root=tmp_path)
    votes = load_step17_rounds(workspace, state)
    assert votes["5", "容量"] == {"agree": False, "round1": "1 L", "round2": "2 L",
                                "round3": "2L", "round3_basis": "2L tank"}
    assert ("5", "容量_依据") not in votes
    assert votes["8", "容量"] == {"agree": None, "round1": "", "round2": "0",
                                "round3": "否", "round4": "4 L"}
    assert votes["8", "类型"]["round1"] == ""
    _write(path, {"cells": {}})
    with pytest.raises(WorkspaceConflict):
        load_step17_rounds(workspace, state)


def test_legacy_third_vote_never_crosses_cache_generations(tmp_path):
    workspace = SimpleNamespace(root=tmp_path)
    directory = tmp_path / "17_属性标注"
    path = directory / "稳定性结果.json"
    result = {"used_runs": ["first", "second"], "cells": {"2|attr.材质": {
        "agree": False, "values": [{"by": ["first"], "value": "钢"}, {"by": ["second"], "value": "铁"}],
    }}}
    state = _write(path, result)
    folder = directory / "runs" / "a3_conflicts"
    answers = {"answers": {"2": {"材质": {"value": "铁"}}}}
    _write(folder / "old" / "000000.json", answers)
    assert load_step17_rounds(workspace, state)["2", "材质"]["round3"] == "铁"
    modern = _write(path, {**result, "conflict_adjudication": {}})
    assert not load_step17_rounds(workspace, modern)["2", "材质"]["round3"]
    _write(folder / "second" / "000000.json", answers)
    state = _write(path, result)
    assert not load_step17_rounds(workspace, state)["2", "材质"]["round3"]
