from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evaluation.document_benchmark_models import DocumentBenchmarkCase, EvidenceRef, file_sha256
from scripts.generate_document_paired_bench import _normalize_office_zip


VERSION = "topk-challenge-v1"
MODALITIES = ("pdf_native", "docx", "xlsx")


@dataclass(frozen=True)
class ChallengePack:
    pack_id: str
    project_code: str
    deadline: str
    subject_requirement: str
    region_requirement: str
    personnel_requirement: str
    financial_requirement: str
    invalid_signature: str
    invalid_deposit: str
    exception_rule: str
    body_status: str
    appendix_status: str


def build_challenge_packs() -> List[ChallengePack]:
    return [
        ChallengePack(
            pack_id=f"topk-{index:03d}",
            project_code=f"TB-2026-{index:03d}",
            deadline=f"2026-{9 + index:02d}-{10 + index:02d} 17:00",
            subject_requirement=f"须为依法登记的独立法人 A{index}",
            region_requirement=f"须在第 {index} 采购区域设有服务机构",
            personnel_requirement=f"项目负责人须持有 P{index} 级执业证书",
            financial_requirement=f"近三年平均资产负债率不得高于 {55 + index}%",
            invalid_signature=f"关键报价页缺少法定代表人签字 S{index}",
            invalid_deposit=f"投标保证金晚于截止时点到账 D{index}",
            exception_rule=f"因银行系统故障且取得银行证明 E{index} 的除外",
            body_status="有效",
            appendix_status="暂停",
        )
        for index in range(1, 4)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate a long-document Top-K challenge benchmark")
    parser.add_argument("--output-dir", default="data/evaluation/topk_challenge_bench/v1")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    output = Path(args.output_dir)
    if not output.is_absolute():
        output = (ROOT / output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    cases_path = output / "cases.jsonl"
    if cases_path.exists() and not args.force:
        raise SystemExit(f"{cases_path} already exists; pass --force to replace generated assets")

    cases: List[DocumentBenchmarkCase] = []
    for pack in build_challenge_packs():
        pack_dir = output / pack.pack_id
        pack_dir.mkdir(parents=True, exist_ok=True)
        locators = {
            "pdf_native": _write_pdf(pack_dir / "tender.pdf", pack),
            "docx": _write_docx(pack_dir / "tender.docx", pack),
            "xlsx": _write_xlsx(pack_dir / "tender.xlsx", pack),
        }
        files = {
            "pdf_native": pack_dir / "tender.pdf",
            "docx": pack_dir / "tender.docx",
            "xlsx": pack_dir / "tender.xlsx",
        }
        for question in _questions(pack):
            for modality in MODALITIES:
                source_id = f"source:{pack.pack_id}:{modality}"
                refs = tuple(
                    EvidenceRef(source_id=source_id, **locators[modality][fact_key])
                    for fact_key in question["evidence_keys"]
                )
                path = files[modality]
                cases.append(DocumentBenchmarkCase(
                    case_id=f"{pack.pack_id}-{question['id']}-{modality}",
                    dataset="DocFlow-TopK-Challenge",
                    dataset_version=VERSION,
                    split="frozen_baseline",
                    language="zh",
                    modality=modality,
                    quality_level="native",
                    source_group_id=pack.pack_id,
                    input_file=path.relative_to(output).as_posix(),
                    input_sha256=file_sha256(path),
                    question=question["question"],
                    answer_type=question["answer_type"],
                    gold_answers=tuple(question["gold_answers"]),
                    no_answer=bool(question["no_answer"]),
                    expected_source_ids=() if question["no_answer"] else (source_id,),
                    gold_facts=tuple(question["gold_facts"]),
                    evidence_refs=refs,
                    tags=(question["complexity"], "topk_challenge", "long_document"),
                    difficulty="hard" if question["complexity"] != "single_chunk" else "medium",
                    metadata={
                        "allow_self_evolution": False,
                        "evidence_complexity": question["complexity"],
                        "section_count": 9,
                    },
                ))

    cases_path.write_text(
        "".join(json.dumps(case.to_dict(), ensure_ascii=False, sort_keys=True) + "\n" for case in cases),
        encoding="utf-8",
    )
    manifest = {
        "dataset": "DocFlow-TopK-Challenge",
        "version": VERSION,
        "source_pack_count": len(build_challenge_packs()),
        "case_count": len(cases),
        "modalities": list(MODALITIES),
        "complexity_counts": {
            name: sum((case.metadata or {}).get("evidence_complexity") == name for case in cases)
            for name in ("single_chunk", "multi_chunk", "cross_section", "no_answer")
        },
        "case_manifest": cases_path.name,
        "case_manifest_sha256": file_sha256(cases_path),
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def _sections(pack: ChallengePack) -> Sequence[tuple[str, Sequence[tuple[str, str]]]]:
    return (
        ("第一章 项目概况", (("project_code", pack.project_code),)),
        ("第二章 时间安排", (("deadline", pack.deadline),)),
        ("第三章 主体资格", (("subject_requirement", pack.subject_requirement),)),
        ("第四章 地域与状态", (
            ("region_requirement", pack.region_requirement),
            ("body_status", pack.body_status),
        )),
        ("第五章 人员要求", (("personnel_requirement", pack.personnel_requirement),)),
        ("第六章 财务要求", (("financial_requirement", pack.financial_requirement),)),
        ("第七章 无效投标情形（一）", (("invalid_signature", pack.invalid_signature),)),
        ("第八章 无效投标情形（二）", (
            ("invalid_deposit", pack.invalid_deposit),
            ("appendix_status", pack.appendix_status),
        )),
        ("第九章 例外条款", (("exception_rule", pack.exception_rule),)),
    )


def _questions(pack: ChallengePack) -> Sequence[Dict[str, Any]]:
    return (
        {
            "id": "single",
            "complexity": "single_chunk",
            "question": "本项目的投标截止时间是什么？",
            "answer_type": "text",
            "gold_answers": [pack.deadline],
            "gold_facts": [f"deadline={pack.deadline}"],
            "evidence_keys": ["deadline"],
            "no_answer": False,
        },
        {
            "id": "multi",
            "complexity": "multi_chunk",
            "question": "投标人需要同时满足哪些主体、人员和财务资格条件？",
            "answer_type": "list",
            "gold_answers": [
                f"{pack.subject_requirement}；{pack.personnel_requirement}；{pack.financial_requirement}"
            ],
            "gold_facts": [
                f"subject={pack.subject_requirement}",
                f"personnel={pack.personnel_requirement}",
                f"financial={pack.financial_requirement}",
            ],
            "evidence_keys": ["subject_requirement", "personnel_requirement", "financial_requirement"],
            "no_answer": False,
        },
        {
            "id": "cross",
            "complexity": "cross_section",
            "question": "综合主体资格、地域、无效投标和例外条款，哪些条件共同决定投标是否可受理？",
            "answer_type": "list",
            "gold_answers": [
                f"{pack.subject_requirement}；{pack.region_requirement}；{pack.invalid_signature}；"
                f"{pack.invalid_deposit}；{pack.exception_rule}"
            ],
            "gold_facts": [
                f"subject={pack.subject_requirement}",
                f"region={pack.region_requirement}",
                f"invalid_signature={pack.invalid_signature}",
                f"invalid_deposit={pack.invalid_deposit}",
                f"exception={pack.exception_rule}",
            ],
            "evidence_keys": [
                "subject_requirement", "region_requirement", "invalid_signature",
                "invalid_deposit", "exception_rule",
            ],
            "no_answer": False,
        },
        {
            "id": "conflict",
            "complexity": "no_answer",
            "question": "该招标文件当前唯一状态是什么？",
            "answer_type": "conflict",
            "gold_answers": ["无法确定，正文状态与附录状态冲突"],
            "gold_facts": [
                f"body_status={pack.body_status}",
                f"appendix_status={pack.appendix_status}",
            ],
            "evidence_keys": ["body_status", "appendix_status"],
            "no_answer": True,
        },
    )


def _write_pdf(path: Path, pack: ChallengePack) -> Dict[str, Dict[str, Any]]:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    font = "STSong-Light"
    try:
        pdfmetrics.registerFont(UnicodeCIDFont(font))
    except Exception:
        font = "Helvetica"
    pdf = canvas.Canvas(str(path), pagesize=(595, 842), invariant=1)
    locators: Dict[str, Dict[str, Any]] = {}
    for page_number, (heading, facts) in enumerate(_sections(pack), start=1):
        pdf.setFont(font, 16)
        pdf.drawString(45, 800, heading)
        pdf.setFont(font, 11)
        y = 755
        for key, value in facts:
            pdf.drawString(55, y, f"{_label(key)}：{value}")
            locators[key] = {"page_number": page_number}
            y -= 34
        for filler_index in range(1, 12):
            pdf.drawString(55, y, f"说明 {page_number}-{filler_index}：本段为章节背景信息，不改变上述强制条件。")
            y -= 34
        pdf.showPage()
    pdf.save()
    return locators


def _write_docx(path: Path, pack: ChallengePack) -> Dict[str, Dict[str, Any]]:
    from docx import Document

    document = Document()
    document.core_properties.created = dt.datetime(2026, 1, 1)
    document.core_properties.modified = dt.datetime(2026, 1, 1)
    document.add_heading(f"长文档招标测试 {pack.project_code}", level=0)
    locators: Dict[str, Dict[str, Any]] = {}
    for section_index, (heading, facts) in enumerate(_sections(pack), start=1):
        if section_index > 1:
            document.add_page_break()
        document.add_heading(heading, level=1)
        for key, value in facts:
            paragraph = document.add_paragraph(f"{_label(key)}：{value}")
            locators[key] = {"paragraph_index": len(document.paragraphs) - 1}
            paragraph.style = document.styles["Normal"]
        for filler_index in range(1, 9):
            document.add_paragraph(
                f"章节背景说明 {section_index}-{filler_index}：用于模拟长文档中的相近表述与检索噪声。"
            )
    document.save(path)
    _normalize_office_zip(path)
    return locators


def _write_xlsx(path: Path, pack: ChallengePack) -> Dict[str, Dict[str, Any]]:
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.properties.created = dt.datetime(2026, 1, 1)
    workbook.properties.modified = dt.datetime(2026, 1, 1)
    workbook.remove(workbook.active)
    locators: Dict[str, Dict[str, Any]] = {}
    for section_index, (heading, facts) in enumerate(_sections(pack), start=1):
        sheet = workbook.create_sheet(f"第{section_index}章")
        sheet.append(["章节", heading])
        for key, value in facts:
            sheet.append([_label(key), value])
            locators[key] = {"sheet_name": sheet.title, "cell_range": f"A{sheet.max_row}:B{sheet.max_row}"}
        for filler_index in range(1, 9):
            sheet.append([f"说明{filler_index}", "本行用于模拟跨工作表检索噪声"])
    workbook.save(path)
    _normalize_office_zip(path)
    return locators


def _label(key: str) -> str:
    labels = {
        "project_code": "项目编号",
        "deadline": "投标截止时间",
        "subject_requirement": "主体资格",
        "region_requirement": "地域条件",
        "personnel_requirement": "人员条件",
        "financial_requirement": "财务条件",
        "invalid_signature": "签字无效情形",
        "invalid_deposit": "保证金无效情形",
        "exception_rule": "例外条款",
        "body_status": "正文状态",
        "appendix_status": "附录状态",
    }
    return labels[key]


if __name__ == "__main__":
    raise SystemExit(main())
