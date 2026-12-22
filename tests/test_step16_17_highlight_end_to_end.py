import json
from pathlib import Path

import openpyxl

from steps.step16_attribute_annotation import Step16AttributeAnnotation
from steps.step17_attr_annotation import Step17AttrAnnotation, UPSTREAM_SPLIT
from test_step16_18_attribute_lifecycle import _setup, _FakeModel, _confirm


def test_actual_step16_and_17_pipeline_with_optional_highlights(tmp_path, monkeypatch):
    ctx, root, handler, body, _ = _setup(tmp_path, monkeypatch)
    handler._user = {'name': 'isolated-test', 'role': 'admin'}
    workbook_path = Path(ctx.resolve_artifact(UPSTREAM_SPLIT))
    wb = openpyxl.load_workbook(workbook_path)
    sheet = wb['AI已补充']
    sheet.cell(1, 6, '亮点')
    sheet.cell(1, 7, '价格')
    sheet.cell(2, 1, 'plain bowl')
    sheet.cell(2, 2, '')
    sheet.cell(2, 3, '')
    sheet.cell(2, 6, 'food grade plastic')
    sheet.cell(2, 7, 15)
    sheet.cell(3, 6, '')
    sheet.cell(3, 7, 25)
    wb.save(workbook_path)
    wb.close()

    class Model(_FakeModel):
        def chat_json(self, prompt, **kw):
            if prompt.startswith('你是亚马逊类目产品属性分析助手。'):
                self.calls.append(prompt)
                return {'attributes': [{'name': '材质', 'hint': '从商品文字判断材质；未提及则未明确'}]}
            if '"rows"' not in prompt:
                return super().chat_json(prompt, **kw)
            self.calls.append(prompt)
            return {'rows': [
                {'xl_row': 2, 'category_check': {'判定': '属于本类目'},
                 'attributes': {'材质': '塑料', '材质_来源': '亮点', '材质_依据': 'food grade plastic'}},
                {'xl_row': 3, 'category_check': {'判定': '属于本类目'},
                 'attributes': {'材质': '木制', '材质_来源': '标题', '材质_依据': 'wood board'}}]}

    model = Model(ctx.config)
    model.config = ctx.config
    ctx._llm = model
    ctx.config.set('ATTR_STAB_GEN_VOCAB', False)
    step16 = Step16AttributeAnnotation()
    step16._extract_spec_attrs = step16._extract_spec_attrs_by_price_band_legacy
    step16.validate_upstream(ctx)
    step16.run(ctx)
    assert any('亮点: food grade plastic' in p for p in model.calls)
    _confirm(handler, body)
    step17 = Step17AttrAnnotation()
    step17.validate_upstream(ctx)
    step17.run(ctx)
    result = json.loads((root / '17_属性标注' / '稳定性结果.json').read_text(encoding='utf8'))
    first = next(d['attributes'] for d in result['deliverable'] if d['xl_row'] == 2)
    assert (first['材质'], first['材质_来源'], first['材质_依据']) == ('塑料', '亮点', 'food grade plastic')
    assert any('food grade plastic' in p and '"rows"' in p for p in model.calls)
    from tools.attr_stability.step18_workspace import Workspace
    workspace = Workspace(root)
    state = workspace.open()
    first_row = next(r for r in state['rows'] if r['id'] == '2')
    assert first_row['input']['亮点'] == 'food grade plastic'
    assert first_row['attributes']['材质']['source'] == '亮点'
    assert first_row['attributes']['材质']['basis'] == 'food grade plastic'
    workspace.export(state['version'])
    exported = openpyxl.load_workbook(root / '18_标准化' / f'{ctx.config.cat}-属性标注-标准化交付.xlsx', read_only=True)
    try:
        headers = [cell.value for cell in exported['属性标注'][1]]
        index = headers.index('材质') + 1
        assert exported['属性标注'].cell(2, index).value == '塑料'
        assert exported['来源'].cell(2, index).value == '亮点'
        assert exported['依据'].cell(2, index).value == 'food grade plastic'
    finally:
        exported.close()
    out = openpyxl.load_workbook(root / '17_属性标注' / f'{ctx.config.cat}-属性标注-单遍原始.xlsx', read_only=True)
    try:
        rows = list(out['属性标注'].values)
        assert rows[1][rows[0].index('亮点')] == 'food grade plastic'
        assert rows[1][rows[0].index('材质')] == '塑料'
    finally:
        out.close()


def test_legacy_workbook_and_resume_fingerprint(tmp_path, monkeypatch):
    from tools.attr_stability.attr_runner import CallableProducer
    from steps.step17_attr_annotation import TEXT_ANNOTATION_FIELDS

    ctx, root, _, _, _ = _setup(tmp_path, monkeypatch)
    step = Step17AttrAnnotation()
    step._cat = ctx.config.cat
    rows = step._load_rows(ctx, str(root / '17_属性标注'))
    assert '亮点' not in rows[0]  # 旧工作簿真实缺列
    new = CallableProducer(lambda _: {}, rows, str(root), 'new', '规则', workers=1,
                           input_fields=['xl_row', *TEXT_ANNOTATION_FIELDS])
    old = CallableProducer(lambda _: {}, rows, str(root), 'old', '规则', workers=1,
                           input_fields=['xl_row', '标题', '五点描述', '详细参数', 'SKU'])
    assert new._input_key() != old._input_key()
    assert '"亮点":""' in new.build_prompt(rows, None)

