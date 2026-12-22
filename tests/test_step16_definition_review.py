import copy
import json
from types import SimpleNamespace

from steps.step16_attribute_annotation import Step16AttributeAnnotation
from tools.attr_stability.definition_review import definition_findings, review_definitions


def examples():
    return [
        {'name': '是否防滑', 'hint': '形态：多选；外置垫 / 底部脚垫'},
        {'name': '是否一体', 'hint': '形态：是否；出现 2-in-1 / 组合式 等词写 是；未提写未明确'},
        {'name': '材质', 'hint': '形态：多选；分别记录材质'},
        {'name': '是否锁盖', 'hint': '形态：是否；明确锁盖写是，未提写未明确'},
    ]


def test_flags_conflicts_without_mutating_attributes():
    attrs = examples(); before = copy.deepcopy(attrs)
    result = definition_findings(attrs)
    assert [x['属性'] for x in result] == ['是否防滑', '是否一体']
    assert result[0]['问题'][0]['类型'] == '名称与取值形态冲突'
    assert result[1]['问题'][0]['类型'] == '笼统词可能直接触发肯定'
    assert attrs == before


def test_model_suggestions_are_bounded_untrusted_and_never_apply():
    attrs = examples(); before = copy.deepcopy(attrs)
    class Model:
        def chat_json(self, prompt, **kwargs):
            assert '对象或关系不明时为未明确' in prompt
            return {'reviews': [{'属性': '是否防滑', '建议名称': '防滑方式', '建议说明': '多选', '处理建议': '人工确认'},
                                {'属性': '不存在', '建议名称': '错误'}, {'属性': '是否防滑', '建议名称': '重复'}]}
    result = review_definitions(attrs, Model())
    assert result[0]['建议'][0]['建议名称'] == '防滑方式'
    assert result[1]['建议'] == [] and attrs == before


def test_model_failure_keeps_deterministic_findings():
    class Model:
        def chat_json(self, *args, **kwargs): raise TimeoutError()
    assert review_definitions(examples(), Model()) == definition_findings(examples())


def test_boolean_examples_also_checked_when_shape_claims_yes_no():
    attrs = [{'name': '是否防滑', 'hint': '形态：是否；典型取值 外置垫 / 脚垫 / 未明确'},
             {'name': '是否锁盖', 'hint': '形态：是否；典型取值 是 / 否 / 未明确'}]
    result = definition_findings(attrs)
    assert len(result) == 1 and result[0]['问题'][0]['类型'] == '名称与典型取值冲突'


def test_review_file_keeps_existing_audit_and_definition_context(tmp_path):
    step = Step16AttributeAnnotation(); step._cat = 'Example'; step.log = lambda *a: None
    step._merge_audit = []; step._delete_audit = []; step._definition_review = definition_findings(examples())
    path = step._write_merge_review(SimpleNamespace(paths=SimpleNamespace(cat_root=tmp_path)), examples())
    out = json.loads(open(path, encoding='utf-8').read())
    assert len(out['定义问题']) == 2 and out['定义问题'][0]['原说明']
    assert out['合并'] == [] and out['删除'] == []
