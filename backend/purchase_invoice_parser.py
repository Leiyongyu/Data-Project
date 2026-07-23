from __future__ import annotations

import hashlib
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any
from uuid import uuid4

import pdfplumber


INVOICE_NO_PATTERN = re.compile(r"发票号码\s*[：:]\s*(\d{15,25})")
INVOICE_DATE_PATTERN = re.compile(
    r"开票日期\s*[：:]\s*(\d{4})年(\d{1,2})月(\d{1,2})日"
)
SELLER_NAME_PATTERN = re.compile(r"销\s*名称\s*[：:]\s*([^\n]+)")
TAX_ID_PATTERN = re.compile(
    r"统一社会信用代码/纳税人识别号\s*[：:]\s*([0-9A-Z]{15,20})",
    re.IGNORECASE,
)
ITEM_PATTERN = re.compile(
    r"^(?P<project_name>.+?)\s+"
    r"(?P<specification>\S+)\s+"
    r"(?P<unit>\S+)\s+"
    r"(?P<quantity>-?[\d,]+(?:\.\d+)?)\s+"
    r"(?P<unit_price>-?[\d,]+(?:\.\d+)?)\s+"
    r"(?P<amount>-?[\d,]+(?:\.\d+)?)\s+"
    r"(?P<tax_rate>\d+(?:\.\d+)?%|免税|不征税|零税率|\*+)\s+"
    r"(?P<tax_amount>-?[\d,]+(?:\.\d+)?)$"
)
SPACED_SPEC_PREFIX_PATTERN = re.compile(
    r"^(?P<project>.*?)(?P<first>[A-Z0-9]{3,4})\s+"
    r"(?P<second>[A-Z0-9]{3,4})(?P<continuation>[\u4e00-\u9fff]*)$",
    re.IGNORECASE,
)


def decimal_value(value: str) -> Decimal:
    try:
        return Decimal(value.replace(",", ""))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"无法识别数值“{value}”") from exc


def parse_invoice_items(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    inside_items = False
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if "项目名称" in line and "规格型号" in line and "税率/征收率" in line:
            inside_items = True
            continue
        if not inside_items:
            continue
        if re.match(r"^合\s*计", line) or "价税合计" in line:
            break
        match = ITEM_PATTERN.match(line)
        if match:
            values = match.groupdict()
            rows.append(
                {
                    "item_sequence": len(rows) + 1,
                    "project_name": values["project_name"].strip(),
                    "specification": values["specification"].strip(),
                    "unit": values["unit"].strip(),
                    "quantity": decimal_value(values["quantity"]),
                    "unit_price": decimal_value(values["unit_price"]),
                    "amount": decimal_value(values["amount"]),
                    "tax_rate": values["tax_rate"].strip(),
                    "tax_amount": decimal_value(values["tax_amount"]),
                }
            )
        elif rows and len(line) <= 10 and " " not in line:
            # 电子发票窄列会把项目名称末尾换到下一行，例如“空调出风”+“口”。
            rows[-1]["project_name"] += line
    # 部分发票的规格型号自身包含空格，例如“6311 7258 278”。PDF文本抽取后，
    # 通用行正则会把前两段误归入项目名称、仅把最后一段当作规格。结合项目名称
    # 末尾的换行续字重新组装，确保库存SKU与报关资料中的同一型号能够精确匹配。
    for row in rows:
        specification = str(row["specification"] or "").strip()
        if not re.fullmatch(r"[A-Z0-9]{3,4}", specification, re.IGNORECASE):
            continue
        match = SPACED_SPEC_PREFIX_PATTERN.match(str(row["project_name"]).strip())
        if not match:
            continue
        row["project_name"] = (
            match.group("project").rstrip() + match.group("continuation")
        )
        row["specification"] = (
            f"{match.group('first')} {match.group('second')} {specification}"
        )
    return rows


def parse_purchase_invoice_pdf(
    content: bytes, file_name: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not file_name.lower().endswith(".pdf"):
        raise ValueError("上传文件必须是 .pdf")
    try:
        with pdfplumber.open(BytesIO(content)) as pdf:
            page_texts = [
                page.extract_text(x_tolerance=2, y_tolerance=3) or ""
                for page in pdf.pages
            ]
    except Exception as exc:
        raise ValueError(f"发票PDF无法读取: {exc}") from exc
    text = "\n".join(page_texts)
    invoice_match = INVOICE_NO_PATTERN.search(text)
    date_match = INVOICE_DATE_PATTERN.search(text)
    seller_match = SELLER_NAME_PATTERN.search(text)
    tax_ids = TAX_ID_PATTERN.findall(text)
    if not invoice_match:
        raise ValueError("发票PDF未识别到发票号码")
    if not date_match:
        raise ValueError("发票PDF未识别到开票日期")
    if not seller_match:
        raise ValueError("发票PDF未识别到销售方名称")
    if len(tax_ids) < 2:
        raise ValueError("发票PDF未识别到销售方纳税人识别号")

    invoice_no = invoice_match.group(1)
    invoice_date = datetime.strptime(
        "-".join(date_match.groups()), "%Y-%m-%d"
    ).date()
    seller_name = seller_match.group(1).strip()
    seller_tax_id = tax_ids[-1].upper()
    item_rows = []
    for page_number, page_text in enumerate(page_texts, start=1):
        for row in parse_invoice_items(page_text):
            row["source_page"] = page_number
            item_rows.append(row)
    if not item_rows:
        raise ValueError("发票PDF未解析到商品明细")
    # 多页发票的序号同样按PDF中的商品出现顺序连续生成。
    for sequence, row in enumerate(item_rows, start=1):
        row["item_sequence"] = sequence

    upload_batch_id = str(uuid4())
    source_hash = hashlib.sha256(content).hexdigest()
    records = []
    for row in item_rows:
        records.append(
            {
                "invoice_no": invoice_no,
                "invoice_date": invoice_date,
                "seller_name": seller_name,
                "seller_tax_id": seller_tax_id,
                **row,
                "upload_batch_id": upload_batch_id,
                "uploaded_file_name": file_name,
                "source_hash": source_hash,
            }
        )
    return records, {
        "kind": "purchase_invoice",
        "file_name": file_name,
        "source_hash": source_hash,
        "upload_batch_id": upload_batch_id,
        "invoice_no": invoice_no,
        "invoice_date": invoice_date,
        "seller_name": seller_name,
        "seller_tax_id": seller_tax_id,
        "rows": len(records),
    }
