from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from io import BytesIO
from typing import Any
from uuid import uuid4

import pandas as pd
from PIL import Image

from backend.ocr_service import ocr_image


CUSTOMS_NO_PATTERN = re.compile(r"^\d{18}$")
EXPORT_DATE_PATTERN = re.compile(r"^20\d{2}-\d{2}-\d{2}$")


def text(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, float):
        if not value.is_integer():
            return str(value).strip()
        value = int(value)
    result = str(value).strip()
    return result or None


def normalized_header(value: Any) -> str:
    return re.sub(r"\s+", "", text(value) or "")


def date_value(value: Any) -> date | None:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and 20000 <= float(value) <= 80000:
        parsed = pd.to_datetime(value, unit="D", origin="1899-12-30", errors="coerce")
        return None if pd.isna(parsed) else parsed.date()
    parsed = pd.to_datetime(value, errors="coerce")
    return None if pd.isna(parsed) else parsed.date()


def locate_columns(frame: pd.DataFrame) -> tuple[int, int, int]:
    for row_index in range(min(len(frame), 30)):
        columns: dict[str, int] = {}
        for column_index, value in enumerate(frame.iloc[row_index].tolist()):
            header = normalized_header(value)
            if header in {"报关单号", "出口日期"}:
                columns[header] = column_index
        if "报关单号" in columns and "出口日期" in columns:
            return row_index, columns["报关单号"], columns["出口日期"]
    raise ValueError("Excel前30行未找到“报关单号”和“出口日期”表头")


def parse_customs_export_date_workbook(
    content: bytes,
    file_name: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not file_name.lower().endswith((".xlsx", ".xlsm")):
        raise ValueError("上传文件必须是 .xlsx 或 .xlsm")
    excel_file = pd.ExcelFile(BytesIO(content))
    source_sheet = excel_file.sheet_names[0]
    frame = pd.read_excel(excel_file, sheet_name=source_sheet, header=None, dtype=object)
    header_row, customs_column, date_column = locate_columns(frame)
    source_hash = hashlib.sha256(content).hexdigest()
    upload_batch_id = str(uuid4())
    records_by_customs_no: dict[str, dict[str, Any]] = {}

    for row_index in range(header_row + 1, len(frame)):
        source_row = row_index + 1
        customs_no = text(frame.iat[row_index, customs_column])
        raw_export_date = frame.iat[row_index, date_column]
        if not customs_no and date_value(raw_export_date) is None:
            continue
        if not customs_no or not CUSTOMS_NO_PATTERN.fullmatch(customs_no):
            raise ValueError(f"第{source_row}行报关单号必须是18位数字，当前值为：{customs_no or '空'}")
        export_date = date_value(raw_export_date)
        if export_date is None:
            raise ValueError(f"第{source_row}行报关单号{customs_no}缺少有效出口日期")
        records_by_customs_no[customs_no] = {
            "customs_declaration_no": customs_no,
            "export_date": export_date,
            "upload_batch_id": upload_batch_id,
            "uploaded_file_name": file_name,
            "source_hash": source_hash,
            "source_sheet": source_sheet,
            "source_row": source_row,
        }

    records = list(records_by_customs_no.values())
    if not records:
        raise ValueError("Excel未解析到有效的报关单号和出口日期")
    return records, {
        "kind": "customs_export_date",
        "file_name": file_name,
        "source_hash": source_hash,
        "upload_batch_id": upload_batch_id,
        "rows": len(records),
    }


def box_center_y(box: Any) -> float:
    return sum(float(point[1]) for point in box) / len(box)


def parse_customs_export_date_images(
    files: list[tuple[bytes, str]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """从税务系统截图中按同一行匹配18位报关单号和出口日期。"""
    if not files:
        raise ValueError("请至少上传一张出口日期截图")
    upload_batch_id = str(uuid4())
    records_by_customs_no: dict[str, dict[str, Any]] = {}
    file_results: list[dict[str, Any]] = []

    for content, file_name in files:
        if not file_name.lower().endswith((".jpg", ".jpeg", ".png")):
            raise ValueError(f"{file_name}不是支持的JPG/PNG截图")
        try:
            image = Image.open(BytesIO(content)).convert("RGB")
        except Exception as exc:
            raise ValueError(f"{file_name}无法读取为图片: {exc}") from exc
        result = ocr_image(image)
        boxes = [] if result.boxes is None else list(result.boxes)
        texts = [str(value).strip() for value in (result.txts or ())]
        if len(boxes) != len(texts):
            raise ValueError(f"{file_name} OCR结果结构异常")

        date_candidates: list[tuple[float, date]] = []
        customs_candidates: list[tuple[int, float, str]] = []
        for index, (box, value) in enumerate(zip(boxes, texts)):
            compact_value = re.sub(r"\s+", "", value)
            if CUSTOMS_NO_PATTERN.fullmatch(compact_value):
                customs_candidates.append((index, box_center_y(box), compact_value))
            if EXPORT_DATE_PATTERN.fullmatch(compact_value):
                parsed = date_value(compact_value)
                if parsed:
                    date_candidates.append((box_center_y(box), parsed))

        source_hash = hashlib.sha256(content).hexdigest()
        image_rows = 0
        for source_index, customs_y, customs_no in customs_candidates:
            if not date_candidates:
                raise ValueError(f"{file_name}识别到报关单号但未识别到出口日期")
            date_y, export_date = min(
                date_candidates, key=lambda candidate: abs(candidate[0] - customs_y)
            )
            if abs(date_y - customs_y) > max(18.0, image.height * 0.025):
                raise ValueError(f"{file_name}中报关单号{customs_no}无法匹配同一行出口日期")
            records_by_customs_no[customs_no] = {
                "customs_declaration_no": customs_no,
                "export_date": export_date,
                "upload_batch_id": upload_batch_id,
                "uploaded_file_name": file_name,
                "source_hash": source_hash,
                "source_sheet": "OCR截图",
                "source_row": source_index + 1,
            }
            image_rows += 1
        if image_rows == 0:
            raise ValueError(f"{file_name}未识别到有效的18位报关单号和出口日期")
        file_results.append({"file_name": file_name, "rows": image_rows})

    records = list(records_by_customs_no.values())
    return records, {
        "kind": "customs_export_date_image",
        "file_name": "、".join(file_name for _, file_name in files),
        "source_hash": hashlib.sha256(b"".join(content for content, _ in files)).hexdigest(),
        "upload_batch_id": upload_batch_id,
        "rows": len(records),
        "files": file_results,
    }
