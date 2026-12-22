import copy
import json
from pathlib import Path

import pytest

from tools.attr_stability.feature_groups import (expand_attributes, group_boolean_attributes,
                                                 restore_confirmed_groups)
from tools.attr_stability.spec_io import (assert_rule_alignment, commit_attr_spec,
                                           validate_attr_spec, verify_annotation_contract,
                                           make_annotation_contract)
from tools.attr_stability.step18_workspace import Workspace


def attrs():
    return [{'name': '是否甲', 'hint': '形态：是否；甲独立三态', 'source': 'llm', 'runs': 4},
            {'name': '是否乙', 'hint': '形态：是否；乙独立三态', 'source': 'llm', 'runs': 3},
            {'name': '是否丙', 'hint': '形态：是否；丙独立三态', 'source': 'llm', 'runs': 3},
            {'name': '尺寸', 'hint': '实际尺寸', 'source': 'llm', 'runs': 3}]


class Model:
    def __init__(self, response): self.response = response
    def chat_json(self, *args, **kwargs): return self.response


def test_group_ratio_preserves_children_and_their_entire_definitions():
    initial = attrs()
    proposal = {'groups': [{'name': '设备功能', 'members': ['是否甲', '是否乙', '是否丙'], 'reason': '同一设备'}]}
    grouped, audit = group_boolean_attributes(initial, Model(proposal))
    assert len(grouped) == 2 and len(audit) == 1
    assert {a['name']: a for a in expand_attributes(grouped)} == {a['name']: a for a in initial}
    assert initial == attrs()
    assert grouped[0]['group_members'][0]['hint'] == '形态：是否；甲独立三态'


def test_manual_and_wrong_shape_and_invalid_proposals_are_not_absorbed():
    initial = attrs()
    initial[1]['modified'] = True
    initial[2]['hint'] = '形态：多选；不同状态'
    proposal = {'groups': [{'name': '功能', 'members': ['是否甲', '是否乙'], 'reason': 'x'},
                           {'name': '功能2', 'members': ['是否甲', '是否丙'], 'reason': 'x'},
                           {'name': '功能3', 'members': ['是否甲', '不存在'], 'reason': 'x'}]}
    assert group_boolean_attributes(initial, Model(proposal)) == (initial, [])


def test_spec_commit_marks_combined_columns_and_rejects_child_only_delivery(tmp_path):
    root = tmp_path / 'data' / 'Sample-US-202610'
    group, _ = group_boolean_attributes(attrs(), Model({'groups': [
        {'name': '设备功能', 'members': ['是否甲', '是否乙', '是否丙'], 'reason': '同一设备'}]}))
    result = commit_attr_spec(root, {'cat': root.name, 'status': 'pending_confirm', 'attributes': group})
    spec = result['spec']
    rules = json.loads(Path(result['rules_path']).read_text(encoding='utf-8'))
    assert len(spec['attributes']) == 2
    assert {a['name'] for a in rules['attributes']} == {'设备功能', '尺寸'}
    combined_rule = next(a for a in rules['attributes'] if a['name'] == '设备功能')
    assert combined_rule['rule'] == 'multi'
    assert combined_rule['params']['join_sep'] == '、'
    from tools.attr_stability.std_rules import rule_multi
    assert rule_multi('是否甲+是否丙', {'subcol': '设备功能', **combined_rule['params']}, {})[0]['设备功能'] == '是否甲、是否丙'
    assert rule_multi('是否甲、是否丙', {'subcol': '设备功能', **combined_rule['params']}, {})[0]['设备功能'] == '是否甲、是否丙'
    assert rule_multi('不锈钢+塑料', {'subcol': '主体材质', 'join_sep': '+'}, {})[0]['主体材质'] == '不锈钢+塑料'
    combined = spec['attributes'][0]
    assert '形态：多选' in combined['hint']
    assert '甲独立三态' not in combined['hint']
    from tools.attr_stability.feature_groups import annotation_hint
    assert '甲独立三态' in annotation_hint(combined)
    from steps.step17_attr_annotation import Step17AttrAnnotation
    step = Step17AttrAnnotation()
    step._spec_attributes = spec['attributes']
    block = step._build_attr_hint_block(None)
    assert '甲独立三态' in block and '乙独立三态' in block
    assert '甲独立三态' in annotation_hint(combined)
    assert '用“、”连接' in spec['attributes'][0]['hint']
    assert '各子项分别标注' not in spec['attributes'][0]['hint']
    assert_rule_alignment(spec, rules)
    spec['status'] = 'confirmed'
    source = tmp_path / 'upstream.xlsx'; source.write_bytes(b'test')
    rows = [{'xl_row': 2}]
    contract = make_annotation_contract(spec, rows, source_path=source)
    contract['completed'] = True
    delivered = {'xl_row': 2, 'attributes': {}}
    for a in spec['attributes']:
        delivered['attributes'][a['name']] = '未明确'
        delivered['attributes'][a['name'] + '_来源'] = ''
    verify_annotation_contract(spec, rules, {'annotation_contract': contract, 'deliverable': [delivered]}, rows, source_path=source)
    del delivered['attributes']['设备功能']
    with pytest.raises(ValueError, match='缺少必填属性'):
        verify_annotation_contract(spec, rules, {'annotation_contract': contract, 'deliverable': [delivered]}, rows, source_path=source)


def test_validation_rejects_duplicate_child_and_top_level_collision():
    group = {'name': '功能', 'group_members': [{'name': '是否甲'}, {'name': '是否乙'}]}
    with pytest.raises(ValueError, match='冲突'):
        validate_attr_spec({'attributes': [group, {'name': '是否甲'}]})
    duplicate = copy.deepcopy(group); duplicate['name'] = '功能二'
    with pytest.raises(ValueError, match='重复'):
        validate_attr_spec({'attributes': [group, duplicate]})


def test_rerun_restores_prior_group_and_does_not_lose_absent_child():
    group = {'name': '功能', 'hint': '功能组', 'group_members': [attrs()[0], attrs()[1]]}
    refreshed = [attrs()[0], attrs()[2], attrs()[3]]
    out = restore_confirmed_groups(refreshed, [group])
    assert {a['name'] for a in expand_attributes(out)} == {a['name'] for a in attrs()}
    assert [a['name'] for a in out[0]['group_members']] == ['是否甲', '是否乙']


def test_new_group_name_cannot_collide_with_existing_child():
    previous = {'name': '旧组', 'group_members': [{'name': '设备功能'}, {'name': '是否甲'}]}
    incoming = [previous, {'name': '是否乙'}, {'name': '是否丙'}, {'name': '是否丁'}]
    proposal = {'groups': [{'name': '设备功能', 'members': ['是否乙', '是否丙'], 'reason': '同类'}]}
    assert group_boolean_attributes(incoming, Model(proposal)) == (incoming, [])


def test_step18_import_and_export_uses_combined_column(tmp_path):
    root = tmp_path / 'data' / 'Sample-US-202610'
    group, _ = group_boolean_attributes(attrs(), Model({'groups': [
        {'name': '设备功能', 'members': ['是否甲', '是否乙', '是否丙'], 'reason': '同一设备'}]}))
    committed = commit_attr_spec(root, {'cat': root.name, 'status': 'pending_confirm', 'attributes': group})
    spec = committed['spec']; spec['status'] = 'confirmed'
    spec_path = Path(committed['path']); spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding='utf-8')
    source = root / '14_流量拆分/流量拆分数据-需人工补充.xlsx'
    source.parent.mkdir(parents=True); source.write_bytes(b'upstream')
    rows = [{'xl_row': 2, '标题': '样本'}]
    indir = root / '17_属性标注'; indir.mkdir()
    (indir / 'input.json').write_text(json.dumps({'rows': rows}, ensure_ascii=False), encoding='utf-8')
    contract = make_annotation_contract(spec, rows, source_path=source); contract['completed'] = True
    cell_values = {'设备功能': '是否甲+是否丙', '尺寸': '2cm'}
    cells = {}
    for name, value in cell_values.items():
        cells.update({name: value, name + '_来源': '标题', name + '_依据': name + '的原文'})
    result = {'annotation_contract': contract, 'deliverable': [{'xl_row': 2, 'attributes': cells}]}
    (indir / '稳定性结果.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    workspace = Workspace(root, spec_path=spec_path, rules_path=committed['rules_path'])
    baseline = workspace._baseline()
    assert {a['name'] for a in baseline['attributes']} == set(cell_values)
    for name, value in cell_values.items():
        assert baseline['rows'][0]['attributes'][name] == {'value': value, 'source': '标题', 'basis': name + '的原文'}
    initial = workspace.open()
    preview = workspace.propose({'expected_version': initial['version'], 'requirement': '归类',
                                 'selection': {'attributes': ['设备功能'], 'values': {'设备功能': ['是否甲+是否丙']}},
                                 'mapping': {'设备功能': {'是否甲+是否丙': '是否甲'}}, 'mode': 'text'})
    applied = workspace.apply(preview['id'], initial['version'])
    assert applied['rows'][0]['attributes']['设备功能']['value'] == '是否甲'
    assert not {'是否甲', '是否乙', '是否丙'} & applied['rows'][0]['attributes'].keys()
    import openpyxl
    exported = workspace.export(applied['version'])
    book = openpyxl.load_workbook(root / '18_标准化' / exported['filename'], read_only=True)
    rows_out = list(book['属性标注'].iter_rows(values_only=True))
    book.close()
    headers = list(rows_out[0])
    assert '设备功能' in headers
    assert not {'是否甲', '是否乙', '是否丙'} & set(headers)
    assert rows_out[1][headers.index('设备功能')] == '是否甲'


def test_web_saves_combined_attribute_without_losing_children(tmp_path, monkeypatch):
    from webui import server
    from tools.attr_stability.spec_io import spec_revision
    root = tmp_path / 'data' / 'Sample-US-202610'
    group, _ = group_boolean_attributes(attrs(), Model({'groups': [
        {'name': '设备功能', 'members': ['是否甲', '是否乙', '是否丙'], 'reason': '同一设备'}]}))
    for child, dim in zip(group[0]['group_members'], ['结构形态', '核心功能', '技术方案']):
        child['dim'] = dim
    group[1]['dim'] = '规格适配'
    group.append({'name': '产品类型', 'hint': '旧分类'})
    committed = commit_attr_spec(root, {'cat': root.name, 'status': 'pending_confirm', 'attributes': group})
    spec = committed['spec']; handler = server.Handler.__new__(server.Handler)
    monkeypatch.setattr(handler, '_attr_spec_resolve', lambda _: (root.name, Path(committed['path'])))
    monkeypatch.setattr(handler, '_commit_attr_spec', lambda _file, draft, revision:
                        commit_attr_spec(root, draft, expected_revision=revision))
    monkeypatch.setattr(server, 'push_cat', lambda *args, **kwargs: None)
    for method in ('_excluded_list', '_candidates_list', '_spec_runs_info', '_stab_min_rate_info'):
        monkeypatch.setattr(handler, method, lambda *_: [])
    response = handler._api_attr_spec({'file': ['unused']})
    payload = response['attributes']
    assert [c['name'] for c in payload] == ['设备功能', '尺寸']
    assert [c['dim'] for c in payload] == ['结构与规格', '结构与规格']
    assert payload[0]['combined'] is True
    assert response['revision'] == spec_revision(spec)
    assert [c['name'] for c in payload[0]['group_members']] == ['是否甲', '是否乙', '是否丙']
    payload[0]['group_members'][0]['hint'] = '人工修订子项依据'
    payload[0]['group_members'][0]['dim'] = '材料材质'
    payload[0]['dim'] = '技术方案'
    handler._api_attr_spec_save({'attributes': payload, 'expected_revision': spec_revision(spec)})
    updated = json.loads(Path(committed['path']).read_text(encoding='utf-8'))
    assert updated['attributes'][0]['dim'] == '技术方案'
    from tools.attr_stability.feature_groups import step16_attributes
    children = updated['attributes'][0]['group_members']
    assert children[0]['hint'] == '人工修订子项依据'
    assert children[0]['dim'] == '材料材质'
    assert children[0]['modified'] is True
    assert children[1:] == step16_attributes(group[0]['group_members'])[1:]
    stale = copy.deepcopy(payload)
    stale[0]['group_members'].pop()
    with pytest.raises(ValueError, match='子项已变化'):
        handler._api_attr_spec_save({'attributes': stale, 'expected_revision': spec_revision(updated)})
    assert [a['name'] for a in updated['attributes']] == [a['name'] for a in payload]
    with pytest.raises(ValueError, match='步骤18'):
        handler._api_attr_spec_save({'attributes': payload + [{'name': '产品类型'}],
                                     'expected_revision': spec_revision(updated)})


def test_step16_groups_are_preserved_and_type_exclusion_is_precise():
    from tools.attr_stability.feature_groups import step16_attributes
    old = [{'name': '旧组', 'group_members': [
        {'name': '是否带水位窗', 'dim': '结构形态', 'runs': 3},
        {'name': '是否带自动冲洗', 'dim': '核心功能'},
        {'name': '滤网材质', 'dim': '材质'},
        {'name': '联网方式类型', 'dim': '技术方案'},
    ]}] + [{'name': n} for n in ('产品类型（一级）', '产品细分类型', '产品形态', 'product_type')]
    flat = step16_attributes(old)
    assert len(flat) == 1 and flat[0]['name'] == '旧组'
    children = flat[0]['group_members']
    assert [a['dim'] for a in children] == ['结构与规格', '核心功能', '材料材质', '技术方案']
    assert children[0]['runs'] == 3
    assert children[-1]['name'] == '联网方式类型'
    assert old[0]['group_members'][0]['dim'] == '结构形态'


def test_web_can_ungroup_without_losing_child_metadata(tmp_path, monkeypatch):
    from webui import server
    from tools.attr_stability.spec_io import spec_revision
    root = tmp_path / 'data' / 'Sample-US-202610'
    grouped, _ = group_boolean_attributes(attrs(), Model({'groups': [
        {'name': '设备功能', 'members': ['是否甲', '是否乙', '是否丙'], 'reason': '同一设备'}]}))
    committed = commit_attr_spec(root, {'cat': root.name, 'status': 'pending_confirm', 'attributes': grouped})
    handler = server.Handler.__new__(server.Handler)
    monkeypatch.setattr(handler, '_attr_spec_resolve', lambda _: (root.name, Path(committed['path'])))
    monkeypatch.setattr(handler, '_commit_attr_spec', lambda _file, draft, revision:
                        commit_attr_spec(root, draft, expected_revision=revision))
    monkeypatch.setattr(server, 'push_cat', lambda *args, **kwargs: None)
    ungrouped = [{'name': c['name'], 'hint': c['hint']} for c in grouped[0]['group_members']] + [grouped[1]]
    handler._api_attr_spec_save({'attributes': ungrouped, 'expected_revision': spec_revision(committed['spec'])})
    updated = json.loads(Path(committed['path']).read_text(encoding='utf-8'))
    assert [a['name'] for a in updated['attributes']] == [a['name'] for a in attrs()]
    assert all(a['source'] == 'llm' and not a['modified'] for a in updated['attributes'])
    assert [a['runs'] for a in updated['attributes']] == [a['runs'] for a in attrs()]


def test_confirm_migrates_confirmed_legacy_spec_after_review(tmp_path, monkeypatch):
    from webui import server
    from tools.attr_stability.spec_io import spec_revision
    root = tmp_path / "Sample-US"
    group = {"name": "可视结构", "group_members": [
        {"name": "是否带水位窗", "hint": "水位证据", "dim": "结构形态"},
        {"name": "是否带感应出水", "hint": "感应证据", "dim": "技术方案"},
    ]}
    original = commit_attr_spec(root, {"cat": root.name, "status": "confirmed", "attributes": [
        group, {"name": "产品类型", "hint": "旧分类"}
    ]})
    path = Path(original["path"])
    old_bytes = path.read_bytes()
    handler = server.Handler.__new__(server.Handler)
    monkeypatch.setattr(handler, "_attr_spec_resolve", lambda _: (root.name, path))
    monkeypatch.setattr(handler, "_commit_attr_spec", lambda _file, draft, revision:
                        commit_attr_spec(root, draft, expected_revision=revision))
    monkeypatch.setattr(server, "push_cat", lambda *args, **kwargs: None)
    for method in ("_excluded_list", "_candidates_list", "_spec_runs_info", "_stab_min_rate_info"):
        monkeypatch.setattr(handler, method, lambda *_: [])
    projected = handler._api_attr_spec({"file": ["unused"]})
    assert projected["status"] == "pending_confirm"
    assert path.read_bytes() == old_bytes
    confirmed = handler._api_attr_spec_confirm({"expected_revision": spec_revision(original["spec"])})
    assert confirmed["count"] == 1
    final = json.loads(path.read_text(encoding="utf-8"))
    assert final["status"] == "confirmed"
    assert [(a["name"], a["dim"]) for a in final["attributes"]] == [("可视结构", "结构与规格")]
    assert [c["name"] for c in final["attributes"][0]["group_members"]] == ["是否带水位窗", "是否带感应出水"]


def test_combined_separator_migrates_without_changing_material_rule(tmp_path):
    root = tmp_path / 'Mixed-US-202610'
    group = {'name': '清洁功能', 'group_members': [
        {'name': '可拆洗', 'hint': '依据原文'}, {'name': '自动冲洗', 'hint': '依据原文'}]}
    draft = {'cat': root.name, 'status': 'pending_confirm',
             'attributes': [group, {'name': '主体材质', 'hint': '材料'}]}
    first = commit_attr_spec(root, draft)
    rule_path = Path(first['rules_path'])
    rules = json.loads(rule_path.read_text(encoding='utf-8'))
    for rule in rules['attributes']:
        if rule['name'] == '清洁功能':
            rule['params']['join_sep'] = '+'
        if rule['name'] == '主体材质':
            rule.update(rule='multi', params={'join_sep': '+'})
    rules['vocab_status'] = 'confirmed'
    rule_path.write_text(json.dumps(rules, ensure_ascii=False), encoding='utf-8')
    from tools.attr_stability.spec_io import spec_revision
    draft = copy.deepcopy(first['spec'])
    draft['status'] = 'confirmed'
    commit_attr_spec(root, draft, expected_revision=spec_revision(first['spec']))
    updated = json.loads(rule_path.read_text(encoding='utf-8'))
    by_name = {r['name']: r for r in updated['attributes']}
    assert by_name['清洁功能']['params']['join_sep'] == '、'
    assert by_name['主体材质']['params']['join_sep'] == '+'
    assert 'vocab_status' not in updated
