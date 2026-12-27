"""Read Step 17 votes for Step 18 without adding them to versioned cells."""
from __future__ import annotations

import hashlib
import json
import re

from .attr_stability import MISSING_KEY


def _text(raw):
    from .step18_workspace import value

    try:
        result = value(raw)
    except ValueError:
        return ""
    return "" if result == MISSING_KEY else result


def _add_third(slot, answer):
    if isinstance(answer, dict) and (vote := _text(answer.get("value"))):
        slot["round3"] = vote
        if basis := _text(answer.get("basis")):
            slot["round3_basis"] = basis


def round_summary(record):
    """Explicit gaps distinguish missing rounds from a vote of 未明确."""
    numbers = {1, 2, 3}
    for key in record:
        match = re.fullmatch(r"round([1-9]\d*)", key)
        if match:
            numbers.add(int(match[1]))
    return " / ".join(f"第{i}次={record.get(f'round{i}') or '未记录'}" for i in sorted(numbers))


def _legacy_third_votes(folder, votes):
    """Prior releases stored arbitration separately. Never mix cache generations."""
    try:
        batches = sorted(folder.glob("*/*.json"))
    except OSError:
        return
    if len({file.parent for file in batches}) != 1:
        return
    for path in batches:
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        # Current fingerprinted caches are not evidence for an older result.
        if not isinstance(data, dict) or "fingerprint" in data or not isinstance(data.get("answers"), dict):
            continue
        for rid, answers in data["answers"].items():
            if not isinstance(answers, dict):
                continue
            for name, answer in answers.items():
                slot = votes.get((rid, name))
                if not slot or slot["round3"] or slot["agree"] is not False:
                    continue
                choices = {slot["round1"], slot["round2"]}
                if (len(choices) == 2 and "" not in choices and isinstance(answer, dict)
                        and _text(answer.get("value")) in choices):
                    _add_third(slot, answer)


def load_step17_rounds(workspace, state):
    """Map (xl_row, attribute) to actual nominations, independent of vote order."""
    from .step18_workspace import WorkspaceConflict

    directory = workspace.root / "17_属性标注"
    expected = (state.get("sources") or {}).get("result")
    try:
        content = (directory / "稳定性结果.json").read_bytes()
    except OSError as exc:
        if expected:
            raise WorkspaceConflict("无法读取步骤17标注记录，请重新加载") from exc
        return {}
    if expected and hashlib.sha256(content).hexdigest() != expected:
        raise WorkspaceConflict("步骤17标注结果已变化，请重新导入后再重判")
    raw = json.loads(content)
    cells = raw.get("cells")
    if not isinstance(cells, dict):
        return {}

    # Filtering out a failed run must not renumber a2 as the first pass.
    tags = {str(tag): f"round{i}" for i, tag in enumerate(raw.get("used_runs") or [], 1)}
    votes = {}
    for key, info in cells.items():
        rid, sep, name = key.partition("|attr.")
        if not sep or not rid or not name or name.endswith(("_来源", "_依据")) or not isinstance(info, dict):
            continue
        slot = {"round1": "", "round2": "", "round3": "", "agree": info.get("agree")}
        votes[rid, name] = slot
        for item in info.get("values") or []:
            if not isinstance(item, dict) or not (vote := _text(item.get("value"))):
                continue
            labels = item.get("by", [])
            for label in labels if isinstance(labels, list) else [labels]:
                tag = str(label)
                if tag == "fallback":
                    continue
                number = re.fullmatch(r"a?([1-9]\d*)", tag)
                field = "round" + number[1] if number else tags.get(tag)
                if tag == "a3_conflict":
                    field = "round3"
                if field:
                    slot[field] = vote
        _add_third(slot, info.get("third_judgment"))
    if "conflict_adjudication" not in raw:
        _legacy_third_votes(directory / "runs" / "a3_conflicts", votes)
    return votes
