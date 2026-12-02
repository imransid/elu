"""
CRM Sheet formatting — translate the bundled .xlsx template's visual design
(fills, fonts, alignment, column widths, merges, frozen panes, conditional
formatting) into Google Sheets API ``batchUpdate`` requests.

Used by ``crm_sync._build_crm`` so a freshly-built CRM looks identical to the
template, not just structurally correct. Reads styles with openpyxl; emits
``repeatCell`` / ``updateDimensionProperties`` / ``mergeCells`` /
``updateSheetProperties`` / ``addConditionalFormatRule`` requests.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from openpyxl.utils import (
    column_index_from_string,
    coordinate_to_tuple,
    range_boundaries,
)

_VALIGN = {"center": "MIDDLE", "top": "TOP", "bottom": "BOTTOM"}
_FORMAT_FIELDS = (
    "userEnteredFormat(backgroundColor,textFormat,horizontalAlignment,"
    "verticalAlignment,wrapStrategy)"
)
_FORMAT_FIELDS_NO_BG = (
    "userEnteredFormat(textFormat,horizontalAlignment,verticalAlignment,wrapStrategy)"
)


def _bg(cell) -> Optional[dict]:
    fill = cell.fill
    if fill is not None and fill.patternType == "solid":
        return argb_to_rgb(getattr(fill.fgColor, "rgb", None))
    return None


def argb_to_rgb(argb) -> Optional[dict]:
    """openpyxl ARGB/RGB hex ('FF0A1F44') → Sheets {red,green,blue} floats."""
    if not isinstance(argb, str):
        return None
    s = argb[2:] if len(argb) == 8 else argb
    if len(s) != 6:
        return None
    try:
        return {
            "red": round(int(s[0:2], 16) / 255.0, 4),
            "green": round(int(s[2:4], 16) / 255.0, 4),
            "blue": round(int(s[4:6], 16) / 255.0, 4),
        }
    except ValueError:
        return None


def cell_format(cell) -> Optional[dict]:
    """A Sheets userEnteredFormat for one cell, or None if it's visually default."""
    fmt: dict[str, Any] = {}
    fill = cell.fill
    if fill is not None and fill.patternType == "solid":
        rgb = argb_to_rgb(getattr(fill.fgColor, "rgb", None))
        if rgb:
            fmt["backgroundColor"] = rgb

    tf: dict[str, Any] = {}
    fo = cell.font
    if fo is not None:
        if fo.b:
            tf["bold"] = True
        if fo.sz:
            tf["fontSize"] = int(fo.sz)
        if fo.name:
            tf["fontFamily"] = fo.name
        rgb = argb_to_rgb(getattr(fo.color, "rgb", None) if fo.color else None)
        if rgb:
            tf["foregroundColor"] = rgb

    al = cell.alignment
    if al is not None:
        if al.horizontal:
            fmt["horizontalAlignment"] = al.horizontal.upper()
        if al.vertical:
            fmt["verticalAlignment"] = _VALIGN.get(al.vertical, "MIDDLE")
        if al.wrap_text:
            fmt["wrapStrategy"] = "WRAP"

    meaningful = (
        "backgroundColor" in fmt or tf.get("bold") or "foregroundColor" in tf
        or "horizontalAlignment" in fmt or "wrapStrategy" in fmt
    )
    if not meaningful:
        return None
    if tf:
        fmt["textFormat"] = tf
    return fmt


def _sig(fmt: Optional[dict]) -> Optional[str]:
    return json.dumps(fmt, sort_keys=True) if fmt else None


def format_requests(tws, gid: int, max_scan_row: Optional[int] = None) -> list[dict]:
    """repeatCell requests, grouping contiguous same-format cells horizontally
    and identical adjacent rows vertically to keep the request count small.
    ``max_scan_row`` limits scanning (the big uniform data region is handled
    separately by :func:`data_band_requests`)."""
    max_row = min(tws.max_row, max_scan_row) if max_scan_row else tws.max_row
    max_col = tws.max_column
    row_segs: dict[int, list] = {}
    for r in range(1, max_row + 1):
        segs = []
        run_start = 1
        run_fmt = cell_format(tws.cell(row=r, column=1))
        run_sig = _sig(run_fmt)
        for c in range(2, max_col + 1):
            fmt = cell_format(tws.cell(row=r, column=c))
            sig = _sig(fmt)
            if sig != run_sig:
                if run_sig is not None:
                    segs.append((run_start, c - 1, run_fmt))
                run_start, run_fmt, run_sig = c, fmt, sig
        if run_sig is not None:
            segs.append((run_start, max_col, run_fmt))
        row_segs[r] = segs

    reqs = []
    rows = sorted(row_segs)
    i = 0
    while i < len(rows):
        key = tuple((c1, c2, _sig(f)) for c1, c2, f in row_segs[rows[i]])
        j = i
        while (j + 1 < len(rows) and rows[j + 1] == rows[j] + 1
               and tuple((c1, c2, _sig(f)) for c1, c2, f in row_segs[rows[j + 1]]) == key):
            j += 1
        r1, r2 = rows[i], rows[j]
        for c1, c2, fmt in row_segs[rows[i]]:
            reqs.append({"repeatCell": {
                "range": {"sheetId": gid, "startRowIndex": r1 - 1, "endRowIndex": r2,
                          "startColumnIndex": c1 - 1, "endColumnIndex": c2},
                "cell": {"userEnteredFormat": fmt},
                "fields": _FORMAT_FIELDS,
            }})
        i = j + 1
    return reqs


def dimension_requests(tws, gid: int) -> list[dict]:
    """Column widths (xlsx char width → pixels ≈ width*7 + 5)."""
    reqs = []
    for dim in tws.column_dimensions.values():
        if not dim.width or not dim.min or not dim.max:
            continue
        px = int(round(dim.width * 7)) + 5
        for c in range(dim.min, dim.max + 1):
            reqs.append({"updateDimensionProperties": {
                "range": {"sheetId": gid, "dimension": "COLUMNS",
                          "startIndex": c - 1, "endIndex": c},
                "properties": {"pixelSize": px}, "fields": "pixelSize",
            }})
    return reqs


def freeze_request(tws, gid: int) -> Optional[dict]:
    fp = tws.freeze_panes
    if not fp:
        return None
    row, col = coordinate_to_tuple(fp)  # e.g. "F5" -> (5, 6)
    return {"updateSheetProperties": {
        "properties": {"sheetId": gid, "gridProperties": {
            "frozenRowCount": row - 1, "frozenColumnCount": col - 1}},
        "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
    }}


def merge_requests(tws, gid: int) -> list[dict]:
    reqs = []
    for m in tws.merged_cells.ranges:
        reqs.append({"mergeCells": {
            "range": {"sheetId": gid, "startRowIndex": m.min_row - 1, "endRowIndex": m.max_row,
                      "startColumnIndex": m.min_col - 1, "endColumnIndex": m.max_col},
            "mergeType": "MERGE_ALL",
        }})
    return reqs


def cf_requests(tws, gid: int, end_row: Optional[int] = None) -> list[dict]:
    """Conditional formatting → addConditionalFormatRule (CUSTOM_FORMULA).
    ``end_row`` (1-based) extends each rule's row range to cover all data rows."""
    reqs = []
    cf = tws.conditional_formatting
    for rng in cf._cf_rules:
        for sub in str(rng.sqref).split():
            try:
                c1, r1, c2, r2 = range_boundaries(sub)
            except Exception:  # noqa: BLE001
                continue
            if end_row and end_row > r2:
                r2 = end_row
            grid = {"sheetId": gid, "startRowIndex": r1 - 1, "endRowIndex": r2,
                    "startColumnIndex": c1 - 1, "endColumnIndex": c2}
            for rule in cf._cf_rules[rng]:
                if rule.type != "expression" or not rule.formula:
                    continue
                rgb = None
                if rule.dxf and rule.dxf.fill and rule.dxf.fill.bgColor:
                    rgb = argb_to_rgb(getattr(rule.dxf.fill.bgColor, "rgb", None))
                if not rgb:
                    continue
                reqs.append({"addConditionalFormatRule": {"index": 0, "rule": {
                    "ranges": [grid],
                    "booleanRule": {
                        "condition": {"type": "CUSTOM_FORMULA",
                                      "values": [{"userEnteredValue": "=" + rule.formula[0]}]},
                        "format": {"backgroundColor": rgb},
                    },
                }}})
    return reqs


def data_band_requests(tws, gid: int, r1: int, r2: int) -> list[dict]:
    """Format a large uniform data region efficiently: per-column text format
    (alignment/font) across all rows, plus one native banding for the zebra
    row stripes — instead of thousands of per-cell requests."""
    reqs = []
    max_col = tws.max_column

    def colfmt(c: int) -> Optional[dict]:
        f = cell_format(tws.cell(row=r1, column=c))
        if f and "backgroundColor" in f:
            f = {k: v for k, v in f.items() if k != "backgroundColor"}
        return f or None

    # group adjacent columns with identical (non-fill) format
    run_start, run_fmt = 1, colfmt(1)
    run_sig = _sig(run_fmt)
    segs = []
    for c in range(2, max_col + 1):
        f = colfmt(c)
        s = _sig(f)
        if s != run_sig:
            if run_sig is not None:
                segs.append((run_start, c - 1, run_fmt))
            run_start, run_fmt, run_sig = c, f, s
    if run_sig is not None:
        segs.append((run_start, max_col, run_fmt))
    for c1, c2, fmt in segs:
        reqs.append({"repeatCell": {
            "range": {"sheetId": gid, "startRowIndex": r1 - 1, "endRowIndex": r2,
                      "startColumnIndex": c1 - 1, "endColumnIndex": c2},
            "cell": {"userEnteredFormat": fmt}, "fields": _FORMAT_FIELDS_NO_BG,
        }})

    # zebra stripes via native banding (one request) or a single uniform fill
    bg1 = _bg(tws.cell(row=r1, column=3))
    bg2 = _bg(tws.cell(row=r1 + 1, column=3))
    full = {"sheetId": gid, "startRowIndex": r1 - 1, "endRowIndex": r2,
            "startColumnIndex": 0, "endColumnIndex": max_col}
    if bg1 and bg2 and bg1 != bg2:
        reqs.append({"addBanding": {"bandedRange": {
            "range": full,
            "rowProperties": {"firstBandColor": bg1, "secondBandColor": bg2},
        }}})
    elif bg1:
        reqs.append({"repeatCell": {"range": full,
                     "cell": {"userEnteredFormat": {"backgroundColor": bg1}},
                     "fields": "userEnteredFormat.backgroundColor"}})
    return reqs


def styling_requests(tws, gid: int,
                     data_region: Optional[tuple[int, int]] = None) -> tuple[list[dict], list[dict]]:
    """Return (low-risk requests, merge requests). Merges are split out so a
    merge conflict can't drop the rest of the styling. ``data_region`` (r1, r2)
    formats a big uniform table band-style instead of per cell."""
    low = []
    if data_region:
        r1, r2 = data_region
        low += format_requests(tws, gid, max_scan_row=r1 - 1)
        low += data_band_requests(tws, gid, r1, r2)
    else:
        low += format_requests(tws, gid)
    low += dimension_requests(tws, gid)
    fr = freeze_request(tws, gid)
    if fr:
        low.append(fr)
    low += cf_requests(tws, gid)
    return low, merge_requests(tws, gid)
