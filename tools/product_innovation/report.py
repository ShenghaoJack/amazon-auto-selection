"""步骤19交付工作簿（7 张核心业务表，采用柔和浅色语义色块与横向透视排版；完整底稿保留在 innovation.json）。"""
from __future__ import annotations

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

DIM_ORDER = ("功能", "结构", "材料", "技术")
DIM_RANK = {d: i for i, d in enumerate(DIM_ORDER)}

DIM_FILLS = {
    "功能": PatternFill("solid", fgColor="E8F4FD"),
    "结构": PatternFill("solid", fgColor="EEF7E8"),
    "材料": PatternFill("solid", fgColor="F5ECFA"),
    "技术": PatternFill("solid", fgColor="FFF4E5"),
}

# 柔和语义色块（对齐 品牌扩搜-12个月变体销量拆分-属性标准化交付.xlsx）
FILL_HEADER = PatternFill("solid", fgColor="F2F2F2")
FILL_HEADER_PINK = PatternFill("solid", fgColor="FCE8EE")
FILL_HEADER_BLUE = PatternFill("solid", fgColor="E8F0FE")
FILL_GREEN = PatternFill("solid", fgColor="E6F4EA")
FILL_CYAN = PatternFill("solid", fgColor="DDF3F5")
FILL_BLUE = PatternFill("solid", fgColor="E8F0FE")
FILL_PURPLE = PatternFill("solid", fgColor="F3E8FD")
FILL_YELLOW = PatternFill("solid", fgColor="FEF7E0")
FILL_RED = PatternFill("solid", fgColor="FCE8E6")
FILL_GRAY = PatternFill("solid", fgColor="F1F3F4")
FILL_ZEBRA = PatternFill("solid", fgColor="FAFAFA")

FONT_HEADER = Font(name="Microsoft YaHei", size=10, bold=True, color="1F2937")
FONT_BODY = Font(name="Microsoft YaHei", size=10, color="1F2937")
FONT_BOLD = Font(name="Microsoft YaHei", size=10, bold=True, color="1F2937")
FONT_MUTED = Font(name="Microsoft YaHei", size=10, color="9AA0A6")

_THIN = Side(style="thin", color="D9D9D9")
_SEP = Side(style="thin", color="9CA3AF")
BORDER_CELL = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
BORDER_GROUP_LEFT = Border(left=_SEP, right=_THIN, top=_THIN, bottom=_THIN)

DECISION_SHORT = {
    "必备·锁定方案": ("必备·锁定", FILL_GREEN),
    "小样本必备·锁定方案": ("小样本必备·锁定", FILL_GREEN),
    "必备·多方案可选": ("必备·多方案", FILL_CYAN),
    "小样本必备·多方案可选": ("小样本必备·多方案", FILL_CYAN),
    "基础候选": ("基础候选", FILL_BLUE),
    "主流规格带": ("主流规格带", FILL_PURPLE),
    "可选": ("可选", FILL_BLUE),
    "差异": ("差异", FILL_YELLOW),
    "描述或缺少正例": ("不涉及", FILL_GRAY),
    "缺老品基线": ("缺老品", FILL_GRAY),
}

LEVEL_RANK = {
    "优先关注": 0, "单品试水": 1, "待核": 2, "伪创新(老品已具备)": 5,
    "优先验证": 0, "单品实验": 1, "待补对照证据": 2, "成长待核": 3, "缺老品基线": 4,
}
LEVEL_FILLS = {
    "优先关注": FILL_GREEN,
    "单品试水": FILL_BLUE,
    "待核": FILL_YELLOW,
    "优先验证": FILL_GREEN,
    "单品实验": FILL_BLUE,
    "待补对照证据": FILL_YELLOW,
    "成长待核": FILL_YELLOW,
    "缺老品基线": FILL_GRAY,
    "伪创新(老品已具备)": FILL_RED,
}
AI_VERIFY_FILLS = {
    "伪创新(老品普遍具备)": FILL_RED,
    "核验通过(老品不具备)": FILL_GREEN,
    "部分老品具备": FILL_YELLOW,
    "图文均未见": FILL_GRAY,
}

STATUS_FILLS = {
    "成长证据充分": FILL_GREEN,
    "成长": FILL_GREEN,
    "稳定成长": FILL_GREEN,
    "成长待核": FILL_YELLOW,
    "主力走平": FILL_BLUE,
    "未成长对照": FILL_GRAY,
    "早期观察": FILL_GRAY,
    "末月未观察到": FILL_GRAY,
}


def _safe_val(value):
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _display_width(text: str) -> int:
    """估算中英文混排显示宽度。"""
    w = 0
    for ch in text:
        w += 2 if ord(ch) > 127 else 1
    return w


def _setup_sheet(book: Workbook, name: str, freeze: str = "B2", tab_color: str = "4B8BBE"):
    sheet = book.create_sheet(name)
    sheet.freeze_panes = freeze
    sheet.sheet_view.showGridLines = True
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.sheet_properties.tabColor = tab_color
    return sheet


def _style_header_row(sheet, row_idx: int, fill: PatternFill = FILL_HEADER, height: int = 28):
    sheet.row_dimensions[row_idx].height = height
    for cell in sheet[row_idx]:
        cell.fill = fill
        cell.font = FONT_HEADER
        cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
        cell.border = BORDER_CELL


def _auto_fit_columns(sheet, min_w: int = 10, max_w: int = 44, overrides: dict[int, int] | None = None):
    overrides = overrides or {}
    for col_idx in range(1, sheet.max_column + 1):
        letter = get_column_letter(col_idx)
        if col_idx in overrides:
            sheet.column_dimensions[letter].width = overrides[col_idx]
            continue
        best = min_w
        for row_idx in range(1, sheet.max_row + 1):
            val = sheet.cell(row_idx, col_idx).value
            if val is None:
                continue
            longest = max((_display_width(ln) for ln in str(val).splitlines()), default=0)
            best = max(best, longest + 3)
        sheet.column_dimensions[letter].width = min(max_w, best)


def _estimate_height(values: list, col_widths: list[int], base: int = 22) -> int:
    max_lines = 1
    for val, width in zip(values, col_widths):
        if not isinstance(val, str) or not val:
            continue
        usable = max(8, width - 2)
        lines = 0
        for ln in val.splitlines():
            lines += max(1, (_display_width(ln) + usable - 1) // usable)
        max_lines = max(max_lines, lines)
    return max(base, min(280, max_lines * 16 + 8))


def _tab_standard(book, name, rows, fields, freeze="B2", header_fill=FILL_HEADER,
                  tab_color="4B8BBE", semantic_cols: dict[str, dict] | None = None,
                  bold_cols: set[str] | None = None, center_cols: set[str] | None = None,
                  width_overrides: dict[str, int] | None = None):
    sheet = _setup_sheet(book, name, freeze=freeze, tab_color=tab_color)
    keys = list(fields.keys())
    labels = list(fields.values())
    sheet.append(labels)
    _style_header_row(sheet, 1, fill=header_fill)

    semantic_cols = semantic_cols or {}
    bold_cols = bold_cols or set()
    center_cols = center_cols or set()
    width_overrides = width_overrides or {}

    for r_idx, item in enumerate(rows, 2):
        raw_vals = [item.get(k) for k in keys]
        sheet.append([_safe_val(v) if isinstance(v, str) else v for v in raw_vals])
        for c_idx, (k, val) in enumerate(zip(keys, raw_vals), 1):
            cell = sheet.cell(r_idx, c_idx)
            cell.border = BORDER_CELL
            cell.font = FONT_BOLD if k in bold_cols else FONT_BODY
            if val is None or val == "" or val == "—":
                if val is None or val == "":
                    cell.value = "—"
                cell.font = FONT_MUTED
                cell.alignment = Alignment(vertical="center", horizontal="center")
            elif isinstance(val, (int, float)) and not isinstance(val, bool):
                if k in {"vs_old", "vs_control", "rate_delta"}:
                    cell.number_format = "+0.0%;-0.0%;0.0%"
                elif k.endswith(("_rate", "_ratio", "_share")) or k in {"growth", "rate"}:
                    cell.number_format = "0.0%"
                elif isinstance(val, float):
                    cell.number_format = "#,##0.0"
                cell.alignment = Alignment(vertical="center", horizontal="right")
            else:
                horiz = "center" if k in center_cols else "left"
                cell.alignment = Alignment(vertical="center", horizontal=horiz, wrap_text=True)

            # 语义底色优先，否则柔和斑马纹
            if k in semantic_cols and str(val) in semantic_cols[k]:
                cell.fill = semantic_cols[k][str(val)]
            elif r_idx % 2 == 1:
                cell.fill = FILL_ZEBRA

    col_idx_overrides = {keys.index(k) + 1: w for k, w in width_overrides.items() if k in keys}
    _auto_fit_columns(sheet, min_w=10, max_w=42, overrides=col_idx_overrides)
    col_widths = [int(sheet.column_dimensions[get_column_letter(i)].width or 14)
                  for i in range(1, len(keys) + 1)]
    for r_idx in range(2, sheet.max_row + 1):
        vals = [sheet.cell(r_idx, c).value for c in range(1, len(keys) + 1)]
        sheet.row_dimensions[r_idx].height = _estimate_height(vals, col_widths)
    if sheet.max_row >= 1 and sheet.max_column >= 1:
        sheet.auto_filter.ref = sheet.dimensions
    return sheet


def _subtype_order(data) -> list[str]:
    order = [c["subtype"] for c in data.get("counts", []) if c.get("subtype")]
    seen = set(order)
    for src in (data.get("matrix", []), data.get("baseline", []), data.get("deltas", [])):
        for row in src:
            s = row.get("subtype")
            if s and s not in seen:
                order.append(s)
                seen.add(s)
    return order


def _sample_label(row: dict) -> str:
    parts = [f"老{row.get('old', 0)}", f"新{row.get('new', 0)}"]
    if row.get("unknown"):
        parts.append(f"年龄未知{row['unknown']}")
    return " / ".join(parts)


def _export_architecture(book: Workbook, data: dict, sub_order: list[str]):
    """Sheet 2: 四维架构与机会（对标参考表「产品类型功能分层汇总」格式）。"""
    sheet = _setup_sheet(book, "四维架构与机会", freeze="D2", tab_color="2E7D32")
    headers = [
        "产品细分类型",
        "分龄样本",
        "维度",
        "必备·锁定方案(≥80%)",
        "必备·多方案可选(≥80%)",
        "基础候选(60–79%)",
        "主流规格带",
        "关联新品与属性差异",
        "待验证的具体方案",
    ]
    sheet.append(headers)
    _style_header_row(sheet, 1, fill=FILL_HEADER_PINK, height=30)

    sub_rank = {s: i for i, s in enumerate(sub_order)}
    rows = sorted(
        data.get("matrix", []),
        key=lambda m: (sub_rank.get(m.get("subtype", ""), 999), DIM_RANK.get(m.get("dim", ""), 9)),
    )

    counts = {c["subtype"]: c for c in data.get("counts", [])}
    col_widths = [24, 16, 8, 34, 30, 34, 30, 24, 36]
    col_fills = {
        4: FILL_GREEN,
        5: FILL_CYAN,
        6: FILL_BLUE,
        7: FILL_PURPLE,
        9: FILL_YELLOW,
    }

    for r_idx, m in enumerate(rows, 2):
        opp_c, opp_p = int(m.get("confirmed") or 0), int(m.get("pending") or 0)
        opp_txt = f"成长{opp_c}条 / 待核{opp_p}条" if (opp_c or opp_p) else "—"
        if m.get("signal_asins") is not None:
            counts_txt = f"{m['signal_asins']}款 · {m.get('signal_families', '—')}家族 · {m.get('signal_count', '—')}条"
            opp_txt = f"{counts_txt}\n{opp_txt}" if (opp_c or opp_p) else counts_txt
        vals = [
            m.get("subtype") or "—",
            _sample_label(counts.get(m.get("subtype"), m)),
            m.get("dim") or "—",
            m.get("required") or "—",
            m.get("required_multi") or "—",
            m.get("common") or "—",
            m.get("specs") or "—",
            opp_txt,
            m.get("observations") or "—",
        ]
        sheet.append([_safe_val(v) if isinstance(v, str) else v for v in vals])
        for c_idx, v in enumerate(vals, 1):
            cell = sheet.cell(r_idx, c_idx)
            cell.border = BORDER_CELL
            if v == "—":
                cell.font = FONT_MUTED
                cell.alignment = Alignment(vertical="center", horizontal="center")
            elif c_idx in (1, 2, 3, 8):
                cell.font = FONT_BOLD if c_idx in (1, 3) else FONT_BODY
                cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
            else:
                cell.font = FONT_BODY
                cell.alignment = Alignment(vertical="center", horizontal="left", wrap_text=True)

            if c_idx == 3 and v in DIM_FILLS:
                cell.fill = DIM_FILLS[v]
            elif c_idx in col_fills and v != "—":
                cell.fill = col_fills[c_idx]
            elif c_idx == 8 and (opp_c > 0):
                cell.fill = FILL_GREEN
            elif c_idx == 8 and (opp_p > 0):
                cell.fill = FILL_YELLOW
        sheet.row_dimensions[r_idx].height = _estimate_height(vals, col_widths, base=24)

    for i, w in enumerate(col_widths, 1):
        sheet.column_dimensions[get_column_letter(i)].width = w
    if sheet.max_row >= 1:
        sheet.auto_filter.ref = sheet.dimensions


def _export_deltas(book: Workbook, data: dict, sub_order: list[str]):
    """Sheet 3: 四维差异。占比保留数值格式，缺失情况附在对应单元格。"""
    sub_rank = {s: i for i, s in enumerate(sub_order)}
    rows = sorted(
        data.get("deltas", []),
        key=lambda d: (
            sub_rank.get(d.get("subtype", ""), 999),
            LEVEL_RANK.get(d.get("level", ""), 9),
            DIM_RANK.get(d.get("dim", ""), 9),
            -(d.get("vs_old") if d.get("vs_old") is not None else -999),
        ),
    )
    fields = dict(
        subtype="产品细分类型",
        dim="维度",
        attr="属性",
        value="新品方案",
        level="机会等级",
        kind="变化类型",
        old_rate="老品普及率",
        group_rate="成长与待核组占比",
        control_rate="未成长新品占比",
        asins="代表变体ASIN",
        ai_verify="AI核验",
        ai_evidence="核验依据",
        task="建议验证方向",
    )
    sheet = _tab_standard(
        book,
        "四维差异",
        rows,
        fields,
        freeze="E2",
        header_fill=FILL_HEADER,
        tab_color="D97706",
        semantic_cols={"dim": DIM_FILLS, "level": LEVEL_FILLS, "ai_verify": AI_VERIFY_FILLS},
        bold_cols={"attr", "value"},
        center_cols={"dim", "level", "kind", "ai_verify"},
        width_overrides={
            "subtype": 22, "dim": 8, "attr": 18, "value": 20, "level": 16, "kind": 14,
            "old_rate": 12, "group_rate": 18, "control_rate": 15,
            "asins": 26, "ai_verify": 18, "ai_evidence": 34, "task": 30,
        },
    )
    for row_idx, delta in enumerate(rows, 2):
        for group in ("old", "group", "control"):
            known = delta.get(f"{group}_known")
            total = delta.get(f"{group}_n")
            if known is None or not total or known == total:
                continue
            cell = sheet.cell(row_idx, list(fields).index(f"{group}_rate") + 1)
            if not known:
                cell.value = "—"
                cell.font = FONT_MUTED
            cell.comment = Comment(f"该属性已知 {known}/{total} 款，未知 {total - known} 款。", "步骤19")


def _known_rate(dist: dict):
    if "known_rate" in dist:
        return dist["known_rate"]
    if dist.get("n") and dist.get("known") is not None:
        return dist["known"] / dist["n"]
    return None


def _export_coverage_pivot(book: Workbook, data: dict, sub_order: list[str]):
    """Sheet 4: 属性覆盖率（对标参考表「各产品类型属性覆盖率」横向宽表透视矩阵）。"""
    sheet = _setup_sheet(book, "属性覆盖率", freeze="F3", tab_color="1A73E8")
    counts_by_sub = {c["subtype"]: c for c in data.get("counts", [])}
    baseline = data.get("baseline", [])

    # 收集唯一属性（按 4 大维度分组 + 原出现顺序）
    attr_meta: dict[str, dict] = {}
    lookup: dict[tuple[str, str], dict] = {}
    for b in baseline:
        a = b.get("attr")
        s = b.get("subtype")
        if not a:
            continue
        if a not in attr_meta:
            attr_meta[a] = {"attr": a, "dim": b.get("dim", ""), "kind": b.get("attr_kind", "")}
        if s:
            lookup[(a, s)] = b

    ordered_attrs = sorted(
        attr_meta.values(),
        key=lambda x: (DIM_RANK.get(x["dim"], 9), x["attr"]),
    )

    # 双行表头：第 1 行为分组头（细分类型 + 老/新样本量），第 2 行为指标子列头
    row1 = ["正向命中数 / 全组样本数（无已知值显示 —，右侧详列已知率与主方案）", "", "", "", ""]
    row2 = ["序号", "维度", "属性名", "属性类型", "全量老品覆盖"]
    for s in sub_order:
        c = counts_by_sub.get(s, {})
        row1.extend([_safe_val(f"{s} ({_sample_label(c)})"), "", ""])
        row2.extend(["老品覆盖", "新品覆盖", "研发分层"])
    # 追加说明块，保留原透视表中每个细分及研发分层的列号。
    detail_start = len(row1) + 1
    detail_fields = ["老品已知率", "新品已知率", "老品主方案", "主方案品牌数", "主方案家族数"]
    detail_widths = [13, 13, 24, 15, 15]
    for s in sub_order:
        row1.extend([_safe_val(s)] + [""] * (len(detail_fields) - 1))
        row2.extend(detail_fields)

    sheet.append(row1)
    sheet.append(row2)
    _style_header_row(sheet, 1, fill=FILL_HEADER, height=36)
    _style_header_row(sheet, 2, fill=FILL_HEADER, height=24)

    # 合并分组表头并交替浅色底，区分相邻细分类型
    sheet.merge_cells("A1:E1")
    groups = [(6 + idx * 3, 3) for idx in range(len(sub_order))]
    groups.extend((detail_start + idx * len(detail_fields), len(detail_fields)) for idx in range(len(sub_order)))
    for idx, (start_col, width) in enumerate(groups):
        end_col = start_col + width - 1
        sheet.merge_cells(start_row=1, start_column=start_col, end_row=1, end_column=end_col)
        g_fill = FILL_HEADER_BLUE if idx % 2 == 0 else FILL_HEADER_PINK
        for col in range(start_col, end_col + 1):
            c1 = sheet.cell(1, col)
            c2 = sheet.cell(2, col)
            c1.fill = g_fill
            c2.fill = g_fill
            if col == start_col:
                c1.border = BORDER_GROUP_LEFT
                c2.border = BORDER_GROUP_LEFT

    # 写入数据行（每个属性 1 行）
    for seq, meta in enumerate(ordered_attrs, 1):
        a = meta["attr"]
        dim = meta["dim"]
        kind = meta["kind"]

        # 计算全量老品覆盖率（跨细分汇总 hits / n）
        tot_hits = 0
        tot_n = 0
        has_known = False
        for s in sub_order:
            rec = lookup.get((a, s))
            if rec and rec.get("old", {}).get("n"):
                tot_hits += int(rec["old"].get("hits") or 0)
                tot_n += int(rec["old"].get("n") or 0)
                has_known |= rec["old"].get("known") != 0
        all_old_rate = (tot_hits / tot_n) if tot_n and has_known else None

        row_vals: list = [seq, dim, _safe_val(a), kind, all_old_rate]
        details = []
        sub_cells_meta: list[tuple[float | None, float | None, str, PatternFill | None]] = []
        for s in sub_order:
            rec = lookup.get((a, s))
            if not rec:
                row_vals.extend([None, None, "—"])
                sub_cells_meta.append((None, None, "—", FILL_GRAY))
                details.extend([None] * len(detail_fields))
            else:
                old, new = rec.get("old", {}), rec.get("new", {})
                o_rate = old.get("rate") if old.get("known") != 0 else None
                n_rate = new.get("rate") if new.get("known") != 0 else None
                top = old.get("top")
                details.extend([_known_rate(old), _known_rate(new), _safe_val(top),
                                old.get("top_brands") if top else None, old.get("top_families") if top else None])
                dec = rec.get("decision", "")
                short_dec, fill = DECISION_SHORT.get(dec, (dec or "—", None))
                row_vals.extend([o_rate, n_rate, short_dec])
                sub_cells_meta.append((o_rate, n_rate, short_dec, fill))

        r_idx = seq + 2
        sheet.append(row_vals + details)
        sheet.row_dimensions[r_idx].height = _estimate_height(details, detail_widths * len(sub_order))
        for idx, value in enumerate(details):
            cell = sheet.cell(r_idx, detail_start + idx)
            offset = idx % len(detail_fields)
            cell.border = BORDER_GROUP_LEFT if offset == 0 else BORDER_CELL
            cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
            cell.font = FONT_BODY
            if value is None or value == "":
                cell.value = "—"
                cell.font = FONT_MUTED
            elif offset < 2:
                cell.number_format = "0.0%"

        # 左侧 5 列样式
        for c_idx in range(1, 6):
            cell = sheet.cell(r_idx, c_idx)
            cell.border = BORDER_CELL
            cell.font = FONT_BOLD if c_idx == 3 else FONT_BODY
            if c_idx == 1:
                cell.alignment = Alignment(vertical="center", horizontal="center")
            elif c_idx == 2:
                cell.alignment = Alignment(vertical="center", horizontal="center")
                if dim in DIM_FILLS:
                    cell.fill = DIM_FILLS[dim]
            elif c_idx == 3:
                cell.alignment = Alignment(vertical="center", horizontal="left")
            elif c_idx == 4:
                cell.alignment = Alignment(vertical="center", horizontal="center")
            elif c_idx == 5:
                if all_old_rate is None:
                    cell.value = "—"
                    cell.font = FONT_MUTED
                    cell.alignment = Alignment(vertical="center", horizontal="center")
                else:
                    cell.number_format = "0.0%"
                    cell.alignment = Alignment(vertical="center", horizontal="right")

        # 右侧各细分类型 3 列块样式
        for idx, (o_rate, n_rate, short_dec, fill) in enumerate(sub_cells_meta):
            base_c = 6 + idx * 3
            for offset, val in enumerate((o_rate, n_rate)):
                cell = sheet.cell(r_idx, base_c + offset)
                cell.border = BORDER_GROUP_LEFT if offset == 0 else BORDER_CELL
                if val is None:
                    cell.value = "—"
                    cell.font = FONT_MUTED
                    cell.alignment = Alignment(vertical="center", horizontal="center")
                else:
                    cell.font = FONT_BODY
                    cell.number_format = "0.0%"
                    cell.alignment = Alignment(vertical="center", horizontal="right")
            dec_cell = sheet.cell(r_idx, base_c + 2)
            dec_cell.border = BORDER_CELL
            dec_cell.alignment = Alignment(vertical="center", horizontal="center")
            dec_cell.font = FONT_MUTED if short_dec in ("不涉及", "缺老品", "—") else FONT_BODY
            if fill is not None:
                dec_cell.fill = fill

    # 列宽设置
    left_widths = {1: 6, 2: 8, 3: 20, 4: 11, 5: 13}
    for c_idx, w in left_widths.items():
        sheet.column_dimensions[get_column_letter(c_idx)].width = w
    for idx in range(len(sub_order)):
        base_c = 6 + idx * 3
        sheet.column_dimensions[get_column_letter(base_c)].width = 10
        sheet.column_dimensions[get_column_letter(base_c + 1)].width = 10
        sheet.column_dimensions[get_column_letter(base_c + 2)].width = 15
        for offset, width in enumerate(detail_widths):
            col = detail_start + idx * len(detail_fields) + offset
            sheet.column_dimensions[get_column_letter(col)].width = width

    if sheet.max_row >= 2 and sheet.max_column >= 1:
        sheet.auto_filter.ref = f"A2:{get_column_letter(sheet.max_column)}{sheet.max_row}"


CHANGE_FILLS = {
    "新增配置": FILL_GREEN,
    "新品新增": FILL_GREEN,
    "方案切换": FILL_BLUE,
    "规格拓展": FILL_PURPLE,
    "规格变化": FILL_PURPLE,
    "配置强化": FILL_CYAN,
    "精简配置": FILL_YELLOW,
    "配置精简": FILL_YELLOW,
}


def _fmt_price_band(p_min, p_max, p_avg):
    if p_avg is None:
        return "—"
    if p_min is not None and p_max is not None and round(p_min) != round(p_max):
        return f"${p_min:.0f}–${p_max:.0f} (均${p_avg:.0f})"
    return f"${p_avg:.0f}"


def _export_brand_ladders(book: Workbook, data: dict):
    """Sheet 6: 品牌产品阶梯（品牌 × 细分产品类型，按均价升序展示产品阶梯与四维配置升级）。"""
    ba = data.get("brand_analysis") or {}
    ladders = ba.get("ladders") or []
    rows = []
    for r in ladders:
        dc = r.get("dim_configs") or {}
        listed_span = (
            f"{r['first_listed']}~{r['last_listed']}"
            if r.get("first_listed") and r.get("last_listed") and r["first_listed"] != r["last_listed"]
            else (r.get("first_listed") or "—")
        )
        rows.append(
            dict(
                brand=r.get("brand") or "—",
                tier=f"T{r.get('tier_rank', 1)}",
                subtype=r.get("subtype") or "—",
                sample=f"{r.get('total', 0)} ({_sample_label(r)})",
                price_band=_fmt_price_band(r.get("price_min"), r.get("price_max"), r.get("price_avg")),
                sales_total=r.get("sales_total"),
                sales_share=r.get("sales_share"),
                listed_span=listed_span,
                dim_func=dc.get("功能") or "—",
                dim_struct=dc.get("结构") or "—",
                dim_mat=dc.get("材料") or "—",
                dim_tech=dc.get("技术") or "—",
                step_up=r.get("step_up_summary") or ("基准阶梯" if r.get("tier_rank") == 1 else "—"),
            )
        )
    _tab_standard(
        book,
        "品牌产品阶梯",
        rows,
        dict(
            brand="品牌",
            tier="阶梯",
            subtype="产品细分类型",
            sample="总样本与分龄",
            price_band="价格带(均价)",
            sales_total="12月销量",
            sales_share="品牌销量占比",
            listed_span="上架跨度",
            dim_func="功能维主流配置",
            dim_struct="结构维主流配置",
            dim_mat="材料维主流配置",
            dim_tech="技术维主流配置",
            step_up="相对上一阶梯的四维变化",
        ),
        freeze="D2",
        header_fill=FILL_HEADER_BLUE,
        tab_color="6366F1",
        bold_cols={"brand", "subtype"},
        center_cols={"tier", "sample", "listed_span"},
        width_overrides={
            "brand": 16,
            "tier": 7,
            "subtype": 22,
            "sample": 20,
            "price_band": 18,
            "sales_total": 11,
            "sales_share": 12,
            "listed_span": 16,
            "dim_func": 28,
            "dim_struct": 30,
            "dim_mat": 22,
            "dim_tech": 28,
            "step_up": 40,
        },
    )


def _export_brand_evolution(book: Workbook, data: dict):
    """Sheet 7: 品牌四维演进（汇总跨细分阶梯变化 + 同细分老品→新品四维属性变化）。"""
    ba = data.get("brand_analysis") or {}
    rows = []
    for c in ba.get("step_ups") or []:
        rows.append(
            dict(
                brand=c.get("brand") or "—",
                scope="跨细分阶梯变化",
                target=f"{c.get('from_subtype', '')} → {c.get('to_subtype', '')}",
                dim=c.get("dim") or "—",
                attr=c.get("attr") or "—",
                change_type=c.get("change_type") or "—",
                from_val=c.get("from_val") or "—",
                to_val=c.get("to_val") or "—",
                rate_delta=c.get("rate_delta"),
                asins="—",
            )
        )
    for e in ba.get("evolution") or []:
        p_note = ""
        if e.get("old_avg_price") and e.get("new_avg_price"):
            p_note = f" (${e['old_avg_price']:.0f}→${e['new_avg_price']:.0f})"
        rows.append(
            dict(
                brand=e.get("brand") or "—",
                scope="同细分老品→新品",
                target=f"{e.get('subtype', '')}{p_note}",
                dim=e.get("dim") or "—",
                attr=e.get("attr") or "—",
                change_type=e.get("change_type") or "—",
                from_val=e.get("old_val") or "—",
                to_val=e.get("new_val") or "—",
                rate_delta=e.get("rate_delta"),
                asins=e.get("new_asins") or "—",
            )
        )
    _tab_standard(
        book,
        "品牌四维演进",
        rows,
        dict(
            brand="品牌",
            scope="变化视角",
            target="细分/阶梯路径",
            dim="维度",
            attr="属性",
            change_type="变化类型",
            from_val="基准方案(低阶/老品)",
            to_val="变化后方案(高阶/新品)",
            rate_delta="覆盖率变化",
            asins="代表新品 ASIN",
        ),
        freeze="D2",
        header_fill=FILL_HEADER_PINK,
        tab_color="8B5CF6",
        semantic_cols={"dim": DIM_FILLS, "change_type": CHANGE_FILLS},
        bold_cols={"brand", "attr"},
        center_cols={"scope", "dim", "change_type"},
        width_overrides={
            "brand": 16,
            "scope": 16,
            "target": 30,
            "dim": 8,
            "attr": 20,
            "change_type": 12,
            "from_val": 22,
            "to_val": 22,
            "rate_delta": 12,
            "asins": 26,
        },
    )


def sample_rows(data: dict) -> list[dict]:
    """全类目含未细分样本。去重数直接沿用分析端，不能将各维度的关联款数相加。"""
    rows = list(data.get("counts") or [])
    summary = data.get("summary") or {}
    if summary.get("signal_asins") is not None:
        rows.append(dict(summary, subtype="全类目合计", total=summary.get("variants"),
                         state=f"含未细分 {summary['untyped']} 款" if summary.get("untyped") else "全部样本"))
    return rows


def export(data, path):
    from . import refresh_metrics

    data = refresh_metrics(data)
    book = Workbook()
    book.remove(book.active)
    sub_order = _subtype_order(data)

    # 1. 细分概览
    overview = _tab_standard(
        book,
        "细分概览",
        sample_rows(data),
        dict(
            subtype="产品细分类型",
            old="老品",
            new="新品",
            brands="老品品牌数",
            listed_avg_date="平均上架日期",
            listed_avg_days="平均上架天数",
            rating_avg="平均评分",
            rating_count="有评分款数",
            confirmed="成长证据充分",
            pending="成长待核",
            controls="未成长对照",
            unknown="年龄未知",
            state="样本情况",
            total="总样本",
            early="早期观察",
            missing_last="末月未观察到",
            signal_asins="关联新品（去重款数）",
            signal_families="关联家族（去重）",
            signal_count="有效属性差异（条）",
        ),
        freeze="B2",
        header_fill=FILL_HEADER,
        tab_color="4B8BBE",
        bold_cols={"subtype"},
        center_cols={"state"},
        width_overrides={"subtype": 24, "state": 18, "listed_avg_date": 14,
                         "listed_avg_days": 14, "rating_avg": 10, "rating_count": 12},
    )
    if overview.max_row > 1 + len(data.get("counts", [])):
        # 合计行留在筛选范围外，避免排序后混入各细分。
        overview.auto_filter.ref = f"A1:{get_column_letter(overview.max_column)}{overview.max_row - 1}"
        for cell in overview[overview.max_row]:
            cell.fill = FILL_HEADER_BLUE

    # 2. 四维架构与机会（对标 产品类型功能分层汇总）
    _export_architecture(book, data, sub_order)

    # 3. 四维差异（12 列精简语义表）
    _export_deltas(book, data, sub_order)

    # 4. 属性覆盖率（对标 各产品类型属性覆盖率 横向宽表透视）
    _export_coverage_pivot(book, data, sub_order)

    # 5. 新品成长（极简 12 列，直接对齐 tools/newproduct_analysis）
    _tab_standard(
        book,
        "新品成长",
        data.get("variants", []),
        dict(
            asin="变体ASIN",
            subtype="产品细分类型",
            brand="品牌",
            status="复核结果",
            np_verdict="变体结论",
            family_label="家族结论",
            scale_tier="规模档位",
            months="有效月数",
            first="首期roll3",
            last="末期roll3",
            last_sales="末月销量",
            reasons="诊断与说明",
        ),
        freeze="D2",
        header_fill=FILL_HEADER,
        tab_color="0F766E",
        semantic_cols={"status": STATUS_FILLS, "np_verdict": STATUS_FILLS, "family_label": STATUS_FILLS},
        bold_cols={"asin"},
        center_cols={"status", "np_verdict", "family_label", "scale_tier"},
        width_overrides={
            "asin": 14, "subtype": 22, "brand": 16, "status": 14, "np_verdict": 12,
            "family_label": 14, "scale_tier": 16, "months": 10, "first": 11, "last": 11,
            "last_sales": 11, "reasons": 36,
        },
    )

    # 6. 品牌产品阶梯（品牌下不同细分产品类型的价格阶梯与四维配置）
    _export_brand_ladders(book, data)

    # 7. 品牌四维演进（跨细分阶梯升级 + 同细分老品→新品四维变化）
    _export_brand_evolution(book, data)

    book.save(path)
    book.close()
