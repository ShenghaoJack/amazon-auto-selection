# -*- coding: utf-8 -*-
"""只读：复核刚才回填的 20 行，打印其"正面证据"与"频段证据"的原文片段。"""
from __future__ import annotations

import os
import re

import openpyxl

DESK = r"C:\Users\Jack_New\Desktop\亚马逊选品类目分类\类目分组\Automatic Cat Feeders"
FN = "Automatic Cat Feeders-最终销量拆分结果-产品属性提炼版-单位统一_已填充About.xlsx"
P = os.path.join(DESK, FN)
TEXT_COLS = ["商品标题", "产品卖点", "详细参数", "图片OCR摘要", "图片核心卖点",
             "图片理解结论", "SKU", "属性证据摘要"]
FILLED = ["B0DCJX824R", "B0H36L66M3", "B0G4MBJN3F", "B0DRCZJ314", "B0H1FKNPH9",
          "B0FT7KFT6P", "B0FJR33KG8", "B0GXB6XY7W", "B0DQ4V35F6", "B0GJRY41RV",
          "B0GDFFTQT3", "B0GVN4JNC6", "B0GWD1WCW7", "B0GWD1FB7X", "B0H29MPNBP",
          "B0FX3VTK9T", "B0DCG888KS", "B0DCFVZ9BF", "B0G6FTLHHY", "B0FXBDHXNR"]
PAT = re.compile(r".{0,45}(wi[\s-]?fi|wlan|\bapp\b|smart\s*app|app[\s-]?control|"
                 r"app-controlled|2\.4\s*g|5\s*g|dual[\s-]?band|双频).{0,45}", re.I)

wb = openpyxl.load_workbook(P, read_only=True, data_only=True)
ws = wb["Sheet1"]
it = ws.iter_rows(values_only=True)
hdr = [str(x) for x in next(it)]
rows = list(it)
wb.close()
C = {h: i for i, h in enumerate(hdr)}


def g(r, k):
    i = C.get(k)
    v = r[i] if i is not None else None
    return "" if v is None else str(v).strip()


for r in rows:
    a = g(r, "变体 ASIN")
    if a not in FILLED:
        continue
    net = g(r, "联网方式（GHz）")
    print("=" * 104)
    print("%-13s [%s] 联网=%-18s APP=%s | %s" % (a, g(r, "产品类型"), net,
                                                 g(r, "APP远程控制"), g(r, "商品标题")[:52]))
    for c in TEXT_COLS:
        if c not in C:
            continue
        for m in PAT.finditer(g(r, c)):
            s = m.group(0).replace("\n", " ").strip()
            print("    [%-6s] %s" % (c[:6], s[:140]))
