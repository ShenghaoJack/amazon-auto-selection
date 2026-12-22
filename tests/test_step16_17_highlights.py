import pandas as pd

from steps.step16_attribute_annotation import Step16AttributeAnnotation, sample_cols_text
from steps.step17_attr_annotation import TEXT_ANNOTATION_FIELDS, REQUIRED_INPUT_FIELDS
from tools.attr_stability.attr_runner import CallableProducer, fill_missing_sources, run_round, _normalize_sources
from tools.attr_stability.attr_stability import AttrSpec, RuleSource, check_source_value
from tools.attr_stability.conflict_adjudication import _accepted
from tools.attr_stability.gapfill import build_gap_fill_prompt
from tools.attr_stability.num_check import _EV_COLS


def test_step16_samples_highlight_and_tolerates_old_input():
    step = Step16AttributeAnnotation()
    data = pd.DataFrame([{'标题': 'Blender', '亮点': '700-watt base', '五点描述': 'Portable'}])
    sample = step._build_attr_sample(data)
    assert '亮点: 700-watt base' in sample
    assert '亮点' in sample_cols_text()
    assert '标题: Blender' in step._build_attr_sample(data.drop(columns=['亮点']))


def test_step17_sends_highlights_and_preserves_source_and_basis(tmp_path):
    assert '亮点' in TEXT_ANNOTATION_FIELDS and '亮点' not in REQUIRED_INPUT_FIELDS
    original = {'xl_row': 1, '标题': 'blender', '亮点': '700-watt base', '五点描述': ''}
    rules = RuleSource()
    rules.attrs = {'功率': AttrSpec(name='功率', values=['700 W'])}
    calls = []

    def model(prompt):
        calls.append(prompt)
        assert '700-watt base' in prompt
        return {'rows': [{'xl_row': 1, 'category_check': {'判定': '属于本类目'},
                          'attributes': {'功率': '700 W', '功率_来源': '亮点', '功率_依据': '700-watt base'}}]}

    producer = CallableProducer(model, [original], str(tmp_path), 'a', '规则', workers=1,
                                input_fields=['xl_row', *TEXT_ANNOTATION_FIELDS])
    result = run_round(producer, rules, n_runs=2, input_rows=[original], require_complete=True,
                       require_basis=True, strict_gate=False, log=lambda _: None)
    assert len(calls) == 2
    assert result.deliverable[0]['attributes']['功率_来源'] == '亮点'
    assert result.deliverable[0]['attributes']['功率_依据'] == '700-watt base'


def test_highlights_work_in_evidence_and_review_paths():
    rows = {1: {'attributes': {'功率': '700 W', '功率_来源': '', '功率_依据': '亮点：700-watt base'}}}
    originals = {1: {'亮点': '700-watt base'}}
    count, review = fill_missing_sources(rows, originals, {'功率'})
    assert count == 1 and not review and rows[1]['attributes']['功率_来源'] == '亮点'
    assert check_source_value('亮点') is None
    assert _normalize_sources('标题下亮点') == '亮点'
    assert _accepted({'value': '700 W', 'source': '亮点', 'basis': '亮点：700-watt base'}, originals[1])
    assert '亮点' in _EV_COLS
    assert '700-watt base' in build_gap_fill_prompt(originals[1], ['功率'])
