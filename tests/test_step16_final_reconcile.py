import json

from tools.attr_stability.final_reconcile import reconcile_final_attributes


class Model:
    def __init__(self, proposals, reviews=None):
        self.answers = [proposals, reviews]
        self.calls = 0

    def chat_json(self, prompt, **kwargs):
        if self.calls >= len(self.answers):
            self.calls += 1
            cases = json.loads(prompt.split('\n')[-1])
            return {'checks': [{'id': c['id'], 'checked_ids': [m['member_id'] for m in c['members']],
                                'safe': True, 'reason': '无反例'} for c in cases]}
        result = self.answers[self.calls]
        self.calls += 1
        if isinstance(result, Exception):
            raise result
        return result


def test_verified_group_merges_and_preserves_old_name_and_source_definitions():
    attrs = [{'name': '储量', 'hint': '旧定义', 'is_new': False, 'runs': 6},
             {'name': '容积', 'hint': '新定义', 'is_new': True, 'runs': 3},
             {'name': '材质', 'hint': '独立定义'}]
    model = Model({'groups': [{'members': ['储量', '容积'], 'keep': '容积'}]},
                  {'reviews': [{'id': '1', 'checked_ids': ['2', '1'],
                                'equivalent': True, 'reason': '同一指标'}]})
    result, audit = reconcile_final_attributes(attrs, model)
    assert [a['name'] for a in result] == ['储量', '材质']
    assert '旧定义' in result[0]['hint'] and '新定义' in result[0]['hint']
    assert result[0]['use_full_hint'] and result[0]['aliases'] == ['容积']
    assert audit[0]['规范名'] == '储量' and attrs[0]['hint'] == '旧定义'


def test_manual_mixed_boolean_incomplete_or_duplicate_reviews_cannot_merge():
    attrs = [{'name': '甲'}, {'name': '乙'}, {'name': '是否甲'},
             {'name': '人工', 'source': 'manual'}, {'name': '修改', 'modified': True}]
    proposals = {'groups': [
        {'members': ['甲', '人工'], 'keep': '甲'},
        {'members': ['甲', '是否甲'], 'keep': '甲'},
        {'members': ['甲', '修改'], 'keep': '甲'},
        {'members': ['甲', '乙'], 'keep': '甲'}]}
    for reviews in (
        {'reviews': [{'id': '1', 'checked_ids': ['1'], 'equivalent': True, 'reason': 'a'}]},
        {'reviews': [{'id': '1', 'checked_ids': ['1', '2'], 'equivalent': False, 'reason': '不同'}]},
        {'reviews': [{'id': '1', 'checked_ids': ['1', '2'], 'equivalent': True, 'reason': 'a'},
                     {'id': '1', 'checked_ids': ['1', '2'], 'equivalent': True, 'reason': 'b'}]},
    ):
        out, audit = reconcile_final_attributes(attrs, Model(proposals, reviews))
        assert out == attrs and audit == []


def test_failed_review_does_not_change_attributes():
    attrs = [{'name': '甲'}, {'name': '乙'}]
    model = Model({'groups': [{'members': ['甲', '乙'], 'keep': '甲'}]}, RuntimeError('timeout'))
    assert reconcile_final_attributes(attrs, model) == (attrs, [])


def test_rejected_large_group_can_merge_verified_subset_only():
    attrs = [{'name': n} for n in ['甲范围', '甲上限', '甲最大', '乙每日']]
    model = Model({'groups': [{'members': [a['name'] for a in attrs], 'keep': '甲范围'}]},
                  {'reviews': [{'id': '1', 'checked_ids': ['1', '2', '3', '4'],
                                'equivalent': False, 'reason': '范围与上限不同',
                                'safe_subgroups': [{'member_ids': ['2', '3'], 'reason': '同一上限'}]}]})
    out, audit = reconcile_final_attributes(attrs, model)
    assert [a['name'] for a in out] == ['甲范围', '甲上限', '乙每日']
    assert audit[0]['并入'] == ['甲最大']


def test_empty_model_proposal_recalls_case_variants_but_requires_review():
    attrs = [{'name': '是否带App远程控制'}, {'name': '是否带APP远程控制'}]
    model = Model({'groups': []}, {'reviews': [{'id': '1', 'checked_ids': ['1', '2'],
                                                 'equivalent': True, 'reason': '同一对象及判定边界'}]})
    out, audit = reconcile_final_attributes(attrs, model)
    assert len(out) == 1 and len(audit) == 1 and model.calls == 3
    rejected = Model({'groups': []}, {'reviews': [{'id': '1', 'checked_ids': ['1', '2'],
                                                    'equivalent': False, 'reason': '条件不同'}]})
    assert reconcile_final_attributes(attrs, rejected) == (attrs, [])


def test_counterexample_reviewer_can_veto_an_initial_merge():
    attrs = [{'name': '甲'}, {'name': '乙'}]
    proposal = {'groups': [{'members': ['甲', '乙'], 'keep': '甲'}]}
    review = {'reviews': [{'id': '1', 'checked_ids': ['1', '2'], 'equivalent': True, 'reason': '相似'}]}
    model = Model(proposal, review)
    model.answers.append({'checks': [{'id': '1', 'checked_ids': ['1', '2'],
                                      'safe': False, 'reason': '存在不同状态'}]})
    assert reconcile_final_attributes(attrs, model) == (attrs, [])
