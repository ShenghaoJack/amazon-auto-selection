from tools.attr_stability.volume_hint_guard import (
    SAFE_VOLUME_RULE, inspect_volume_hint, prepare_volume_hints,
)


def test_generated_capacity_hint_fixes_bare_oz_and_preserves_mass_as_evidence():
    attrs = [{'name': '容量', 'source': 'llm', 'modified': False,
              'hint': '形态：数值；统一用L，原文为杯/加仑/盎司时换算（1盎司≈0.0296L），依据4L/3kg/10lb。'}]
    result, audit = prepare_volume_hints(attrs)
    hint = result[0]['hint']
    assert '液量盎司时换算' in hint
    assert '1盎司≈0.0296L' not in hint
    assert '3kg/10lb' in hint and SAFE_VOLUME_RULE in hint
    assert result[0]['use_full_hint'] is True
    assert audit[0]['原说明'] == attrs[0]['hint']
    assert audit[0]['审查后的说明'] == hint
    assert 'use_full_hint' not in attrs[0]


def test_old_unqualified_oz_rule_is_not_preserved():
    hint = '统一用L；原文 oz 按 1 fl oz=29.6mL 换算，原文磅按1 lb=0.454kg仅作参考不换算为体积。'
    result, audit = prepare_volume_hints([{'name': '储粮容量', 'hint': hint}])
    assert len(audit) == 1
    assert '原文 oz 按' not in result[0]['hint']
    assert '仅明确液量盎司时按体积换算' in result[0]['hint']
    assert SAFE_VOLUME_RULE in result[0]['hint']


def test_invalid_mass_volume_equation_removed_even_after_chinese():
    result, audit = prepare_volume_hints([{'name': '容量', 'hint': '示例质量1kg=1L，2lb≈0.9L。'}])
    assert len(audit) == 1
    assert '1kg=1L' not in result[0]['hint']
    assert '2lb≈0.9L' not in result[0]['hint']
    assert SAFE_VOLUME_RULE in result[0]['hint']


def test_explicit_fluid_oz_and_weight_attributes_do_not_trigger():
    assert not inspect_volume_hint('容量', '容积统一L，1 fl oz=29.6mL。')
    assert not inspect_volume_hint('重量', '重量统一kg，2kg=4.4lb。')
    assert not inspect_volume_hint('容量', '容积L；原文磅1lb=0.454kg仅作参考不换算为体积。')
    assert not inspect_volume_hint('单份出粮重量', '统一用g，依据6g或7g；只有cup而无克重时写未明确。')


def test_manual_and_user_modified_hints_are_only_flagged():
    hint = '容量统一L，1oz=29.6mL。'
    attrs = [{'name': '人工', 'hint': hint, 'source': 'manual'},
             {'name': '修改', 'hint': hint, 'source': 'llm', 'modified': True}]
    result, audit = prepare_volume_hints(attrs)
    assert result == attrs
    assert len(audit) == 2
    assert all(x['建议状态'] == '人工说明待核' for x in audit)
