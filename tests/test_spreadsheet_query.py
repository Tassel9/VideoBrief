from mcp.spreadsheet_query import query_spreadsheet_chunks


def _chunk(row, content):
    return {
        "content": content,
        "metadata": {
            "file_type": "xlsx",
            "sheet_name": "Sales",
            "cell_range": f"A{row}:C{row}",
        },
    }


def test_structured_spreadsheet_query_filters_locator_and_aggregates():
    chunks = [
        _chunk(1, "A1: Product | B1: Amount | C1: Region"),
        _chunk(2, "Product (A2): Alpha | Amount (B2): $1,200.00 | Region (C2): East"),
        _chunk(3, "Product (A3): Beta | Amount (B3): $800.00 | Region (C3): West"),
    ]

    result = query_spreadsheet_chunks("Sales!A1:C3 Amount sum", chunks)

    assert result["matched"] is True
    assert result["aggregates"]["Amount"]["value"] == 2000.0
    assert result["rows"][0]["cell_range"] in {"A2:C2", "A3:C3"}


def test_structured_spreadsheet_query_reports_missing_locator():
    result = query_spreadsheet_chunks(
        "Missing!A1:B2 sum",
        [_chunk(1, "A1: Product | B1: Amount")],
    )

    assert result["matched"] is False
    assert result["reason"] == "locator_not_found"
    assert result["answerability"] == "insufficient"


def test_typed_operations_return_evidence_and_row_identity():
    chunks = [
        _chunk(1, "A1: Product | B1: Amount | C1: Units"),
        _chunk(2, "Product (A2): Alpha | Amount (B2): 100 | Units (C2): 10"),
        _chunk(3, "Product (A3): Beta | Amount (B3): 200 | Units (C3): 20"),
        _chunk(4, "Product (A4): Gamma | Amount (B4): 300 | Units (C4): 30"),
    ]

    highest = query_spreadsheet_chunks("Which product has the highest Amount?", chunks)
    correlation = query_spreadsheet_chunks("correlation between Amount and Units", chunks)

    assert highest["operation"] == "argmax"
    assert highest["answerability"] == "sufficient"
    assert highest["aggregates"]["Amount"]["row"]["values"]["Product"] == "Gamma"
    assert correlation["aggregates"]["correlation"]["value"] == 1.0
    assert correlation["evidence"]


def test_formula_and_unsupported_workbook_semantics_are_explicit():
    formula = _chunk(2, "A2: Total | B2: formula==SUM(B3:B4); value=300")
    formula["metadata"]["formulas"] = {"B2": "=SUM(B3:B4)"}

    explained = query_spreadsheet_chunks("explain the formula", [formula])
    metadata = query_spreadsheet_chunks("is the sheet protected?", [formula])

    assert explained["operation"] == "formula_explain"
    assert explained["answerability"] == "sufficient"
    assert explained["aggregates"]["formulas"]["values"]["Sales!B2"] == "=SUM(B3:B4)"
    assert metadata["answerability"] == "unsupported_scope"
    assert metadata["reason_code"] == "workbook_semantics_not_indexed"
