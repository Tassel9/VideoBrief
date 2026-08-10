"""Typed, deterministic queries over authorized XLSX row chunks.

The module deliberately returns an evidence contract instead of prose.  The
agent may generate one final answer from this result, but it must not infer
answerability from natural-language refusal keywords.
"""
from __future__ import annotations

import math
import re
from statistics import mean
from typing import Any, Dict, Iterable, List, Optional, Tuple


ANSWERABILITY = {"sufficient", "insufficient", "conflict", "unsupported_scope"}
OPERATIONS = {
    "cell_lookup", "row_filter", "aggregate", "argmax", "argmin",
    "comparison", "correlation", "formula_explain", "workbook_metadata",
    "visual_lookup",
}
_CELL_RE = re.compile(r"\b([A-Z]{1,3})(\d+)\b", re.IGNORECASE)
_NUMBER_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?%?")

_OP_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("visual_lookup", re.compile(r"图表|图片|图像|chart|image|visual", re.I)),
    ("workbook_metadata", re.compile(r"工作簿|工作表|隐藏|命名区域|筛选|保护|条件格式|数据验证|sheet|hidden|named range|filter|protected|conditional format|validation", re.I)),
    ("formula_explain", re.compile(r"公式|formula|calculate[sd]? by", re.I)),
    ("correlation", re.compile(r"相关(?:性|系数)?|correlation", re.I)),
    ("argmax", re.compile(r"最高|最大|最多|排名第一|highest|largest|maximum|top\s*1", re.I)),
    ("argmin", re.compile(r"最低|最小|最少|排名最后|lowest|smallest|minimum|bottom\s*1", re.I)),
    ("comparison", re.compile(r"差值|相差|对比|比较|同比|环比|difference|compare|comparison|change", re.I)),
    ("aggregate", re.compile(r"合计|总和|总计|平均|均值|数量|多少|sum|average|mean|count|how many", re.I)),
]


def infer_operation(query: str, requested: str = "") -> str:
    operation = str(requested or "").strip().lower().replace("/", "")
    if operation in OPERATIONS:
        return operation
    for name, pattern in _OP_PATTERNS:
        if pattern.search(query or ""):
            return name
    return "cell_lookup" if _requested_locator(query) != ("", "") else "row_filter"


def query_spreadsheet_chunks(
    query: str,
    chunks: Iterable[Dict[str, Any]],
    *,
    max_rows: int = 50,
    operation: str = "",
) -> Dict[str, Any]:
    """Execute one typed operation and return rows, evidence and answerability."""
    selected_operation = infer_operation(query, operation)
    parsed = [_parse_chunk(chunk) for chunk in chunks]
    rows = [row for row in parsed if row is not None]
    rows.sort(key=lambda row: (row["sheet_name"], row["row_number"], row["cell_range"]))
    if not rows:
        return _result(selected_operation, "insufficient", "no_structured_rows")

    requested_sheet, requested_range = _requested_locator(query)
    scoped = [
        row for row in rows
        if (not requested_sheet or requested_sheet.lower() in row["sheet_name"].lower())
        and (not requested_range or _ranges_overlap(row["cell_range"], requested_range))
    ]
    if not scoped:
        return _result(
            selected_operation,
            "insufficient",
            "locator_not_found",
            requested_sheet=requested_sheet,
            requested_range=requested_range,
        )

    headers = _header_map(scoped)
    normalized_rows = [_normalize_row(row, headers) for row in scoped]
    conflict = _coordinate_conflict(normalized_rows)
    if conflict:
        return _result(
            selected_operation,
            "conflict",
            "conflicting_cell_values",
            warnings=[conflict],
        )

    if selected_operation in {"workbook_metadata", "visual_lookup"}:
        return _metadata_result(selected_operation, normalized_rows, requested_sheet, requested_range)

    query_lower = query.lower()
    data_rows = [row for row in normalized_rows if not row["is_header"]]
    operation_rows = (
        normalized_rows
        if selected_operation in {"formula_explain", "cell_lookup"}
        else data_rows
    )
    scored = sorted(operation_rows, key=lambda row: _row_relevance(query_lower, row), reverse=True)
    positive = [row for row in scored if _row_relevance(query_lower, row) > 0]
    selected = positive or scored
    if not selected:
        return _result(selected_operation, "insufficient", "no_matching_rows")

    relevant_headers = [
        header for header in _all_headers(normalized_rows)
        if header.lower() in query_lower
    ]
    aggregates: Dict[str, Any] = {}
    warnings: List[str] = []
    if selected_operation == "aggregate":
        aggregates = _aggregate(query_lower, selected, relevant_headers)
    elif selected_operation in {"argmax", "argmin"}:
        aggregates = _arg_extreme(selected, relevant_headers, selected_operation)
    elif selected_operation == "comparison":
        aggregates = _comparison(selected, relevant_headers)
    elif selected_operation == "correlation":
        aggregates = _correlation(selected, relevant_headers)
    elif selected_operation == "formula_explain":
        aggregates = _formulas(selected)

    if selected_operation not in {"row_filter", "cell_lookup"} and not aggregates:
        return _result(
            selected_operation,
            "insufficient",
            "operation_has_no_usable_values",
            rows=_public_rows(selected[:max(max_rows, 1)]),
            warnings=["The requested operation could not be computed from indexed cell values."],
        )

    limit = max(max_rows, 1)
    public_rows = _public_rows(selected[:limit])
    return _result(
        selected_operation,
        "sufficient",
        "structured_evidence_found",
        matched=True,
        query_mode="structured_spreadsheet",
        requested_sheet=requested_sheet,
        requested_range=requested_range,
        headers=_all_headers(normalized_rows),
        rows=public_rows,
        aggregates=aggregates,
        evidence=[
            {"sheet_name": row["sheet_name"], "cell_range": row["cell_range"]}
            for row in selected[:limit]
        ],
        truncated=len(selected) > limit,
        warnings=warnings,
    )


def _result(operation: str, answerability: str, reason_code: str, **values: Any) -> Dict[str, Any]:
    if answerability not in ANSWERABILITY:
        raise ValueError(f"invalid answerability: {answerability}")
    result = {
        "matched": False,
        "operation": operation,
        "answerability": answerability,
        "reason_code": reason_code,
        # Compatibility during document-benchmark-v3 migration.
        "reason": reason_code,
        "rows": [],
        "aggregates": {},
        "evidence": [],
        "truncated": False,
        "warnings": [],
    }
    result.update(values)
    return result


def _parse_chunk(chunk: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    content = str(chunk.get("content") or "").strip()
    metadata = dict(chunk.get("metadata") or {})
    if not content or str(metadata.get("file_type") or "").lower() != "xlsx":
        return None
    values: Dict[str, str] = {}
    coordinates: Dict[str, str] = {}
    formulas = dict(metadata.get("formulas") or {})
    for entry in content.split(" | "):
        if ": " not in entry:
            continue
        label, value = entry.split(": ", 1)
        if "formula=" in value and "; value=" in value:
            formula, value = value.split("; value=", 1)
            coordinate_hint = label.strip()
            formulas.setdefault(coordinate_hint, formula.removeprefix("formula="))
        coordinate_match = re.search(r"\(([A-Z]{1,3}\d+)\)$", label, re.I)
        coordinate = coordinate_match.group(1).upper() if coordinate_match else label.strip().upper()
        header = label[: coordinate_match.start()].strip() if coordinate_match else label.strip()
        values[header] = value.strip()
        coordinates[header] = coordinate
    cell_range = str(metadata.get("cell_range") or "")
    row_match = _CELL_RE.search(cell_range)
    return {
        "sheet_name": str(metadata.get("sheet_name") or ""),
        "cell_range": cell_range,
        "row_number": int(row_match.group(2)) if row_match else 0,
        "values": values,
        "coordinates": coordinates,
        "formulas": formulas,
        "metadata": metadata,
    }


def _header_map(rows: List[Dict[str, Any]]) -> Dict[Tuple[str, str], str]:
    headers: Dict[Tuple[str, str], str] = {}
    first_by_sheet: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        first_by_sheet.setdefault(row["sheet_name"], row)
    for sheet, row in first_by_sheet.items():
        for label, value in row["values"].items():
            cell = _CELL_RE.search(row["coordinates"].get(label, label))
            if cell:
                headers[(sheet, cell.group(1).upper())] = value
    return headers


def _normalize_row(row: Dict[str, Any], headers: Dict[Tuple[str, str], str]) -> Dict[str, Any]:
    values: Dict[str, str] = {}
    is_header = True
    for label, value in row["values"].items():
        coordinate = row["coordinates"].get(label, label)
        cell = _CELL_RE.search(coordinate)
        resolved = label
        if cell and re.fullmatch(r"[A-Z]{1,3}\d+", label, re.I):
            resolved = headers.get((row["sheet_name"], cell.group(1).upper()), label)
            is_header = is_header and value == resolved
        else:
            is_header = False
        values[resolved] = value
    return {**row, "values": values, "is_header": is_header}


def _public_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "sheet_name": row["sheet_name"],
            "cell_range": row["cell_range"],
            "values": row["values"],
            "formulas": row.get("formulas") or {},
        }
        for row in rows
    ]


def _all_headers(rows: List[Dict[str, Any]]) -> List[str]:
    return list(dict.fromkeys(key for row in rows for key in row["values"].keys()))


def _row_relevance(query: str, row: Dict[str, Any]) -> int:
    haystack = " ".join([row["sheet_name"], *row["values"].keys(), *row["values"].values()]).lower()
    tokens = re.findall(r"[a-z0-9_./-]{2,}|[\u4e00-\u9fff]{2,}", query)
    return sum(1 for token in tokens if token in haystack)


def _numeric_columns(rows: List[Dict[str, Any]], headers: List[str]) -> Dict[str, List[Tuple[float, Dict[str, Any]]]]:
    candidates = headers or _all_headers(rows)
    output: Dict[str, List[Tuple[float, Dict[str, Any]]]] = {}
    for header in candidates:
        values = [(_number(row["values"].get(header)), row) for row in rows]
        output[header] = [(number, row) for number, row in values if number is not None]
    return {header: values for header, values in output.items() if values}


def _aggregate(query: str, rows: List[Dict[str, Any]], headers: List[str]) -> Dict[str, Any]:
    if re.search(r"平均|均值|average|mean", query, re.I):
        operation = "average"
    elif re.search(r"数量|多少|count|how many", query, re.I):
        operation = "count"
    else:
        operation = "sum"
    output: Dict[str, Any] = {}
    columns = _numeric_columns(rows, headers)
    if operation == "count" and not columns:
        return {"rows": {"operation": "count", "value": len(rows), "row_count": len(rows)}}
    for header, pairs in columns.items():
        numbers = [number for number, _ in pairs]
        value = len(numbers) if operation == "count" else mean(numbers) if operation == "average" else sum(numbers)
        output[header] = {"operation": operation, "value": round(value, 6), "row_count": len(numbers)}
    return output


def _arg_extreme(rows: List[Dict[str, Any]], headers: List[str], operation: str) -> Dict[str, Any]:
    output: Dict[str, Any] = {}
    for header, pairs in _numeric_columns(rows, headers).items():
        number, row = (max if operation == "argmax" else min)(pairs, key=lambda pair: pair[0])
        output[header] = {
            "operation": operation,
            "value": number,
            "row": _public_rows([row])[0],
        }
    return output


def _comparison(rows: List[Dict[str, Any]], headers: List[str]) -> Dict[str, Any]:
    output: Dict[str, Any] = {}
    for header, pairs in _numeric_columns(rows, headers).items():
        if len(pairs) >= 2:
            output[header] = {
                "operation": "comparison",
                "value": round(pairs[0][0] - pairs[1][0], 6),
                "left": pairs[0][0],
                "right": pairs[1][0],
            }
    return output


def _correlation(rows: List[Dict[str, Any]], headers: List[str]) -> Dict[str, Any]:
    columns = _numeric_columns(rows, headers)
    names = list(columns)
    if len(names) < 2:
        return {}
    left, right = names[:2]
    pairs: List[Tuple[float, float]] = []
    for row in rows:
        x, y = _number(row["values"].get(left)), _number(row["values"].get(right))
        if x is not None and y is not None:
            pairs.append((x, y))
    if len(pairs) < 2:
        return {}
    xs, ys = [x for x, _ in pairs], [y for _, y in pairs]
    x_mean, y_mean = mean(xs), mean(ys)
    numerator = sum((x - x_mean) * (y - y_mean) for x, y in pairs)
    denominator = math.sqrt(sum((x - x_mean) ** 2 for x in xs) * sum((y - y_mean) ** 2 for y in ys))
    if denominator == 0:
        return {}
    return {"correlation": {"operation": "correlation", "columns": [left, right], "value": round(numerator / denominator, 6), "row_count": len(pairs)}}


def _formulas(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    formulas = {
        f"{row['sheet_name']}!{coordinate}": formula
        for row in rows for coordinate, formula in (row.get("formulas") or {}).items()
    }
    return {"formulas": {"operation": "formula_explain", "values": formulas}} if formulas else {}


def _metadata_result(operation: str, rows: List[Dict[str, Any]], requested_sheet: str, requested_range: str) -> Dict[str, Any]:
    manifests = [row["metadata"].get("workbook_manifest") for row in rows if row["metadata"].get("workbook_manifest")]
    if manifests:
        return _result(operation, "sufficient", "workbook_metadata_found", matched=True, aggregates={"manifest": manifests[0]}, evidence=[{"sheet_name": requested_sheet, "cell_range": requested_range}])
    if operation == "visual_lookup":
        visuals = [row["metadata"] for row in rows if row["metadata"].get("ocr_provider") or row["metadata"].get("visual_type")]
        if visuals:
            return _result(operation, "sufficient", "visual_evidence_found", matched=True, rows=visuals)
    return _result(
        operation,
        "unsupported_scope",
        "workbook_semantics_not_indexed",
        warnings=["The indexed chunks do not contain the requested workbook manifest or visual evidence."],
    )


def _coordinate_conflict(rows: List[Dict[str, Any]]) -> str:
    seen: Dict[Tuple[str, str], str] = {}
    for row in rows:
        for label, value in row["values"].items():
            coordinate = row["coordinates"].get(label, label)
            key = (row["sheet_name"], coordinate)
            if key in seen and seen[key] != value:
                return f"{row['sheet_name']}!{coordinate} has contradictory values"
            seen[key] = value
    return ""


def _number(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    match = _NUMBER_RE.search(value.replace(" ", ""))
    if not match:
        return None
    token = match.group(0)
    percentage = token.endswith("%")
    number = float(token.rstrip("%").replace(",", ""))
    return number / 100.0 if percentage else number


def _requested_locator(query: str) -> Tuple[str, str]:
    match = re.search(r"([^\s!，。]+)!\$?([A-Z]{1,3}\d+)(?::\$?([A-Z]{1,3}\d+))?", query, re.I)
    if not match:
        return "", ""
    return match.group(1).strip("'\""), f"{match.group(2).upper()}:{(match.group(3) or match.group(2)).upper()}"


def _ranges_overlap(left: str, right: str) -> bool:
    def bounds(value: str) -> Tuple[int, int, int, int]:
        cells = _CELL_RE.findall(value)
        if not cells:
            return 0, 0, 0, 0
        start, end = cells[0], cells[-1]
        return _column_number(start[0]), int(start[1]), _column_number(end[0]), int(end[1])

    l1, r1, l2, r2 = bounds(left)
    q1, s1, q2, s2 = bounds(right)
    return not (l2 < q1 or q2 < l1 or r2 < s1 or s2 < r1)


def _column_number(value: str) -> int:
    total = 0
    for char in value.upper():
        total = (total * 26) + ord(char) - 64
    return total
