"""扩搜样本适配。14 只提供月表，16 发现属性，17 按唯一变体标注，18 回填。"""
from __future__ import annotations

import hashlib
import re
import shutil
from collections import defaultdict
from pathlib import Path

import openpyxl
from openpyxl.styles import Font, PatternFill

from core.errors import StepDataError
from tools.attr_stability.catalog import resolve_definition_file
from tools.attr_stability.feature_groups import annotation_attributes
from .config import (
    OUTPUT_DIR_NAME, STANDARDIZED_FILENAME, STEP14_SHEET, STEP14_XLSX_REL,
    UNION_REL, UNIQUE_REL, annotation_source, monthly_path, read_json,
)

ASIN = "变体ASIN"
SUBTYPE = "产品细分类型"
BASE = "基础与销量信息"
DIMS = ("核心功能", "结构与规格", "材料材质", "技术方案")
LABELS = dict(zip(("功能", "结构", "材料", "技术"), DIMS))
LABELS.update({"结构形态": DIMS[1], "规格适配": DIMS[1], "规格与适配": DIMS[1], "材质": DIMS[2]})

# 兼容工作仓早期喂食器规格中未记录 dim 的属性。
OLD_ATTR_DIM_MAP: dict[str, str] = {
    # 核心功能 (14)
    "是否带慢食模式": "核心功能",
    "是否带过滤装置": "核心功能",
    "是否可洗碗机清洗": "核心功能",
    "是否可拆卸清洗": "核心功能",
    "是否防卡粮": "核心功能",
    "是否带断电续航": "核心功能",
    "是否带饮水": "核心功能",
    "是否带双向语音": "核心功能",
    "是否带夜视": "核心功能",
    "是否带防偷食": "核心功能",
    "是否带防夹手保护": "核心功能",
    "是否带缺粮提醒": "核心功能",
    "是否带加热": "核心功能",
    "是否带卡粮检测": "核心功能",
    # 结构与规格 (20)
    "产品类型": "结构与规格",
    "储粮容量": "结构与规格",
    "是否2合1一体式": "结构与规格",
    "备用电池类型": "结构与规格",
    "单份出粮重量": "结构与规格",
    "是否带防滑设计": "结构与规格",
    "每日最大喂食餐数": "结构与规格",
    "适用宠物种类": "结构与规格",
    "饮水容量": "结构与规格",
    "适配粮粒直径": "结构与规格",
    "食盆数量": "结构与规格",
    "食物类型": "结构与规格",
    "是否带锁盖": "结构与规格",
    "是否可调节高度": "结构与规格",
    "摄像头分辨率": "结构与规格",
    "电池续航时长": "结构与规格",
    "保鲜时长": "结构与规格",
    "摄像头数量": "结构与规格",
    "每餐份数调节范围": "结构与规格",
    "带宠物数量": "结构与规格",
    # 技术方案 (6)
    "供电方式": "技术方案",
    "供食驱动方式": "技术方案",
    "联网方式": "技术方案",
    "控制方式": "技术方案",
    "保鲜方式": "技术方案",
    "识别方式": "技术方案",
    # 材料材质 (2)
    "食碗材质": "材料材质",
    "机身主体材质": "材料材质",
}


def _table(sheet):
    stream = sheet.values
    columns = list(next(stream))
    if ASIN not in columns:
        # 已回填的交付第一行是维度，不能把 AI 属性泄漏进提取样本。
        columns = list(next(stream))[:columns.count(BASE)]
    if ASIN not in columns:
        raise StepDataError(f"{sheet.title} 缺少变体ASIN")
    for row in stream:
        # 流式 xlsx 尾部空单元格可能省略，保留整行的字段定义。
        item = dict.fromkeys(columns)
        item.update(zip(columns, row))
        asin = str(item.get(ASIN) or "").strip().upper()
        if asin:
            item[ASIN] = asin
            yield item


def _monthly(root):
    path = monthly_path(root)
    if not path.exists():
        path = root / OUTPUT_DIR_NAME / STANDARDIZED_FILENAME
    if not path.exists():
        raise StepDataError("未找到扩搜月表，请先执行步骤 14.6 或导入扩搜标准化交付。")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        monthly = {m: list(_table(wb[m])) for m in sorted(wb.sheetnames) if re.fullmatch(r"\d{4}-\d{2}", m)}
    finally:
        wb.close()
    unique = {}
    months = defaultdict(list)
    for m, rows in monthly.items():
        for row in rows:
            asin = row[ASIN]
            latest = row.copy()
            for k in ("标题", "五点描述", "详细参数", "图片链接", "SKU", "上架时间"):
                if not latest.get(k) and unique.get(asin, {}).get(k):
                    latest[k] = unique[asin][k]
            unique[asin] = latest
            months[asin].append(m)
    if not unique:
        raise StepDataError("扩搜月表没有可标注的变体")
    return monthly, unique, months


def prepare_samples(cat_root, union=False) -> Path:
    root = Path(cat_root)
    target = root / (UNION_REL if union else UNIQUE_REL)
    main = root / STEP14_XLSX_REL
    monthly = monthly_path(root)
    inputs = [monthly if monthly.exists() else root / OUTPUT_DIR_NAME / STANDARDIZED_FILENAME]
    if union:
        inputs.append(main)
    # 17 的续跑使用 xlsx 字节摘要。相同输入避免因 xlsx 内部时间戳变化而重新标注。
    stamp = target.with_suffix(".sha256")
    digest = hashlib.sha256()
    for file in inputs:
        if file.is_file():
            digest.update(file.read_bytes())
    if target.exists() and stamp.exists() and stamp.read_text() == digest.hexdigest():
        return target
    _, unique, _ = _monthly(root)
    if union:
        wb = openpyxl.load_workbook(main, read_only=True, data_only=True)
        try:
            primary = {r[ASIN]: r for r in _table(wb[STEP14_SHEET])}
        finally:
            wb.close()
        unique = {**primary, **{k: v for k, v in unique.items() if k not in primary}}
    columns = list(dict.fromkeys(k for row in unique.values() for k in row))
    out = openpyxl.Workbook(write_only=True)
    sheet = out.create_sheet(STEP14_SHEET)
    sheet.append(columns)
    for row in unique.values():
        sheet.append([row.get(k) for k in columns])
    target.parent.mkdir(parents=True, exist_ok=True)
    out.save(target)
    stamp.write_text(digest.hexdigest())
    return target


def _standard_rows(root, path):
    spec = read_json(resolve_definition_file(root, f"{root.name}-attribute-spec.json"), {})
    attrs = annotation_attributes(spec.get("attributes"))
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = {r[ASIN]: r for r in _table(book["属性标注"])}
    finally:
        book.close()
    columns = next(iter(rows.values()), {})
    dims = {}
    for a in attrs:
        key = a["name"]
        if key not in columns:
            continue
        dim = a.get("dim") or OLD_ATTR_DIM_MAP.get(key)
        dim = LABELS.get(dim, dim)
        if dim in DIMS:
            dims[key] = dim
    dims[SUBTYPE] = DIMS[1]
    if "产品类型" in columns:
        dims["产品类型"] = DIMS[1]
    return rows, dict(sorted(dims.items(), key=lambda kv: DIMS.index(kv[1])))


def publish_standardized(cat_root, step18_xlsx, *, llm=None, log=None) -> Path:
    root = Path(cat_root)
    monthly, unique, months = _monthly(root)
    rows, dims = _standard_rows(root, step18_xlsx)
    # 以步骤18标准化交付的有效商品为准：被删除的变体不再出现在月度标准化交付与唯一ASIN汇总。
    if rows:
        keep = set(rows)
        monthly = {m: [item for item in items if item.get(ASIN) in keep] for m, items in monthly.items()}
        unique = {asin: item for asin, item in unique.items() if asin in keep}
        months = {asin: ms for asin, ms in months.items() if asin in keep}
    # 优先保留步骤 18 面板中人工确认过的「产品细分类型」；仅当缺失或全部未明确时回退全自动归类。
    from .subtype_classifier import CACHE_FILENAME, UNKNOWN_VALUES, classify_subtypes
    existing_subtypes = sum(
        1 for r in rows.values()
        if str(r.get(SUBTYPE) or "").strip() not in UNKNOWN_VALUES
    )
    if existing_subtypes > 0:
        if log:
            log(f"复用步骤18已确认的「产品细分类型」（{existing_subtypes}/{len(rows)} 条）")
        dims["产品类型"] = DIMS[1]
        dims[SUBTYPE] = DIMS[1]
        dims = dict(sorted(dims.items(), key=lambda kv: DIMS.index(kv[1])))
    else:
        cache_path = root / "18_标准化" / CACHE_FILENAME
        assignments = classify_subtypes(
            root.name,
            rows,
            dims,
            unique_meta=unique,
            llm=llm,
            cache_path=cache_path,
            log=log,
        )
        if assignments:
            for asin, assigned in assignments.items():
                if asin in rows:
                    rows[asin][SUBTYPE] = assigned["产品细分类型"]
                    rows[asin]["产品类型"] = assigned["产品类型"]
            dims["产品类型"] = DIMS[1]
            dims[SUBTYPE] = DIMS[1]
            dims = dict(sorted(dims.items(), key=lambda kv: DIMS.index(kv[1])))
    base = list(next(iter(unique.values())))
    display = [f"{k}(AI标注)" if k in base else k for k in dims]
    path = root / OUTPUT_DIR_NAME / STANDARDIZED_FILENAME
    # 导入的整本交付可能另有人工制作的分析页，首次重新发布时保留原工作簿。
    original = (root / UNIQUE_REL).parent / "导入原件" / STANDARDIZED_FILENAME
    if path.is_file() and not monthly_path(root).exists() and not original.exists():
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, original)
    wb = openpyxl.Workbook(write_only=True)

    def write_sheet(title, items, summary=False):
        from openpyxl.cell import WriteOnlyCell
        ws = wb.create_sheet(title)
        ws.freeze_panes = "E3" if summary else "C3"
        extra = ["出现月份数", "出现月份列表"] if summary else []
        groups = [BASE] * (len(extra) + len(base)) + list(dims.values())
        colors = dict(zip((BASE, *DIMS), ("254365", "186456", "2D5791", "94631C", "634889")))
        for header in (groups, extra + base + display):
            cells = []
            for value, group in zip(header, groups):
                cell = WriteOnlyCell(ws, value)
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor=colors[group])
                cells.append(cell)
            ws.append(cells)
        for item in items:
            asin = item[ASIN]
            prefix = [len(months[asin]), "、".join(months[asin])] if summary else []
            attrs = rows.get(asin, {})
            ws.append(prefix + [item.get(k) for k in base] + [attrs.get(k) for k in dims])

    for month, items in monthly.items():
        write_sheet(month, items)
    write_sheet("唯一ASIN属性汇总", unique.values(), True)
    ws = wb.create_sheet("属性维度归类")
    ws.append(["序号", "维度归类", "属性名", "表内展示列名"])
    for i, (key, col) in enumerate(zip(dims, display), 1):
        ws.append([i, dims[key], key, col])
    temp = path.with_suffix(".tmp.xlsx")
    wb.save(temp)
    temp.replace(path)
    return path


def resolve_standardized(cat_root, *, llm=None, log=None) -> Path | None:
    """允许直接导入已有交付。仅用扩搜来源的 18 导出更新月表。"""
    from .subtype_classifier import CACHE_FILENAME
    root = Path(cat_root)
    path = root / OUTPUT_DIR_NAME / STANDARDIZED_FILENAME
    step18 = root / "18_标准化" / f"{root.name}-属性标注-标准化交付.xlsx"
    monthly = monthly_path(root)
    cache_path = root / "18_标准化" / CACHE_FILENAME
    needs_subtype = llm is not None and not cache_path.is_file()
    if step18.exists() and monthly.exists() and (
            not path.exists()
            or max(step18.stat().st_mtime, monthly.stat().st_mtime) > path.stat().st_mtime
            or needs_subtype):
        if annotation_source(read_json(root / "17_属性标注/input.json", {})) == UNIQUE_REL:
            return publish_standardized(root, step18, llm=llm, log=log)
    return path if path.is_file() else None
