from __future__ import annotations

import hashlib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from typing import Any, Literal
from uuid import uuid4

import pandas as pd


EXPORT_COLUMNS = {
    "申报年月": "declaration_month",
    "申报批次": "declaration_batch",
    "序号": "sequence_no",
    "关联号": "correlation_no",
    "出口发票号码": "export_invoice_no",
    "出口货物报关单号": "customs_declaration_no",
    "代理出口货物证明号": "agent_export_certificate_no",
    "出口日期": "export_date",
    "出口商品代码": "export_product_code",
    "出口商品名称": "export_product_name",
    "计量单位": "measurement_unit",
    "出口数量": "export_quantity",
    "美元离岸价": "fob_value_usd",
    "申报商品代码": "declared_product_code",
    "退（免）税业务类型": "tax_refund_business_type",
    "备注": "remark",
}

PURCHASE_COLUMNS = {
    "申报年月": "declaration_month",
    "申报批次": "declaration_batch",
    "序号": "sequence_no",
    "关联号": "correlation_no",
    "税种": "tax_type",
    "可退税额": "refundable_tax_amount",
    "供货方纳税号": "supplier_tax_id",
    "进货凭证号": "purchase_voucher_no",
    "开票日期": "invoice_date",
    "出口商品代码": "export_product_code",
    "出口商品名称": "export_product_name",
    "计量单位": "measurement_unit",
    "数量": "quantity",
    "计税金额": "taxable_amount",
    "征税率(%)": "levy_rate_percent",
    "退税率(%)": "refund_rate_percent",
    "备注": "remark",
}

NUMERIC_FIELDS = {
    "export_quantity", "fob_value_usd", "refundable_tax_amount", "quantity",
    "taxable_amount", "levy_rate_percent", "refund_rate_percent",
}
DATE_FIELDS = {"export_date", "invoice_date"}


def clean(value: Any) -> Any:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def text(value: Any) -> str | None:
    value = clean(value)
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def number(value: Any) -> Decimal | None:
    value = clean(value)
    if value is None:
        return None
    try:
        return Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError):
        return None


def date_value(value: Any) -> date | None:
    value = clean(value)
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parsed = pd.to_datetime(value, errors="coerce")
    return None if pd.isna(parsed) else parsed.date()


def derive_contract_no(invoice_no: str | None) -> str | None:
    if not invoice_no:
        return None
    value = invoice_no.strip().upper()
    if value.startswith("INV15") or value.startswith("INV19"):
        return "FBA" + value[3:]
    if value.startswith("INV10645-"):
        return "RVG" + value[3:]
    return None


def parse_detail_workbook(
    content: bytes,
    file_name: str,
    kind: Literal["export", "purchase"],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    frame = pd.read_excel(BytesIO(content), sheet_name="Sheet1", header=0, dtype=object)
    if kind == "purchase":
        columns = list(frame.columns)
        if len(columns) < 3:
            raise ValueError("进货明细Sheet1列数不足")
        columns[2] = "序号"
        frame.columns = columns
        mapping = PURCHASE_COLUMNS
    else:
        mapping = EXPORT_COLUMNS
    missing = set(mapping) - set(frame.columns)
    if missing:
        raise ValueError(f"Sheet1缺少必要字段: {', '.join(sorted(missing))}")
    frame = frame.dropna(how="all")
    source_hash = hashlib.sha256(content).hexdigest()
    upload_batch_id = str(uuid4())
    records = []
    for frame_index, row in frame.iterrows():
        record: dict[str, Any] = {}
        for chinese_name, field_name in mapping.items():
            value = row.get(chinese_name)
            if field_name in NUMERIC_FIELDS:
                record[field_name] = number(value)
            elif field_name in DATE_FIELDS:
                record[field_name] = date_value(value)
            else:
                record[field_name] = text(value)
        if not record.get("correlation_no"):
            continue
        if kind == "export":
            record["contract_no"] = derive_contract_no(record.get("export_invoice_no"))
        else:
            record["contract_no"] = None
            record["detail_key"] = f"MANUAL:{record['correlation_no']}"
            record["source_type"] = "MANUAL_EXCEL"
            record["inventory_allocation_id"] = None
            record["allocation_sequence"] = 1
        record.update(
            {
                "upload_batch_id": upload_batch_id,
                "uploaded_file_name": file_name,
                "source_hash": source_hash,
                "source_sheet": "Sheet1",
                "source_row": int(frame_index) + 2,
            }
        )
        records.append(record)
    if not records:
        raise ValueError("Sheet1未解析到有效数据")
    return records, {
        "kind": kind,
        "file_name": file_name,
        "source_hash": source_hash,
        "upload_batch_id": upload_batch_id,
        "rows": len(records),
    }
