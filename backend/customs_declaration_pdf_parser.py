from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from io import BytesIO
from typing import Any

import pdfplumber
import pypdfium2 as pdfium

from backend.ocr_service import ocr_lines


TARGET_TITLE = "中华人民共和国海关出口货物报关单"
CUSTOMS_NO_PATTERN = re.compile(r"海关编号\s*[：:]?\s*\*?\s*(\d{18})\s*\*?")
CONTRACT_PATTERN = re.compile(
    r"合同协议号[^\n]*\n\s*([A-Z]{2,6}[A-Z0-9-]{5,})", re.IGNORECASE
)
CONTRACT_VALUE_PATTERN = re.compile(r"\b((?:FBA|RVG)[A-Z0-9-]{6,})\b", re.IGNORECASE)
DATE_PATTERN = re.compile(r"(?<!\d)(20\d{6})(?!\d)")


def compact(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def first_match(pattern: re.Pattern[str], texts: list[str]) -> str | None:
    for value in texts:
        match = pattern.search(value)
        if match:
            return match.group(1).strip()
    return None


def extract_declaration_date(texts: list[str]) -> date | None:
    for value in texts:
        if "申报日期" not in value:
            continue
        # 目标报关单首页的申报日期区域只有一个独立的YYYYMMDD日期。
        candidates = DATE_PATTERN.findall(value)
        if len(candidates) == 1:
            return datetime.strptime(candidates[0], "%Y%m%d").date()
        label_match = re.search(
            r"申报日期[^\n]*\n[^\n]*?(20\d{6})(?!\d)", value, re.DOTALL
        )
        if label_match:
            return datetime.strptime(label_match.group(1), "%Y%m%d").date()
    return None


def parse_customs_declaration_pdf(content: bytes, file_name: str) -> dict[str, Any]:
    if not file_name.lower().endswith(".pdf"):
        raise ValueError("配套文件必须是 .pdf")
    try:
        with pdfplumber.open(BytesIO(content)) as pdf:
            target_pages: list[int] = []
            target_texts: list[str] = []
            for page_number, page in enumerate(pdf.pages, start=1):
                page_text = page.extract_text(x_tolerance=2, y_tolerance=3) or ""
                if TARGET_TITLE in compact(page_text):
                    target_pages.append(page_number)
                    target_texts.append(page_text)
    except Exception as exc:
        raise ValueError(f"PDF文件无法读取: {exc}") from exc

    if not target_pages:
        try:
            pdf_document = pdfium.PdfDocument(content)
            for page_index in range(len(pdf_document)):
                image = pdf_document[page_index].render(scale=2.0).to_pil()
                rotations = (90, 270, 0, 180) if image.height > image.width else (0, 180, 90, 270)
                for rotation in rotations:
                    candidate = image.rotate(rotation, expand=True) if rotation else image
                    page_text = "\n".join(ocr_lines(candidate))
                    if TARGET_TITLE in compact(page_text):
                        target_pages.append(page_index + 1)
                        target_texts.append(page_text)
                        break
                # 海关编号、申报日期和合同号均位于报关单首页，识别到后无需继续OCR附件页。
                if target_texts:
                    break
        except Exception as exc:
            raise ValueError(f"扫描PDF OCR识别失败: {exc}") from exc

    if not target_pages:
        raise ValueError(f"PDF中未找到“{TARGET_TITLE}”页面（文本层和OCR均未识别）")
    customs_declaration_no = first_match(CUSTOMS_NO_PATTERN, target_texts)
    contract_no = first_match(CONTRACT_PATTERN, target_texts) or first_match(
        CONTRACT_VALUE_PATTERN, target_texts
    )
    declaration_date = extract_declaration_date(target_texts)
    if not customs_declaration_no:
        raise ValueError("海关出口货物报关单页面未识别到18位海关编号")
    if not declaration_date:
        raise ValueError("海关出口货物报关单页面未识别到申报日期")
    if not contract_no:
        raise ValueError("海关出口货物报关单页面未识别到合同协议号")

    return {
        "customs_declaration_no": customs_declaration_no,
        "declaration_date": declaration_date,
        "contract_no": contract_no.upper(),
        "pdf_file_name": file_name,
        "pdf_source_hash": hashlib.sha256(content).hexdigest(),
        "pdf_target_pages": target_pages,
    }
