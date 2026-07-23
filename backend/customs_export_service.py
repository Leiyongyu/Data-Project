from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from uuid import uuid4

from backend.database import db_connection, init_database
from backend.inventory_service import ensure_fifo_allocations


CUSTOMS_NO_PATTERN = re.compile(r"^\d{18}$")
MONTH_PATTERN = re.compile(r"^\d{6}$")
BATCH_PATTERN = re.compile(r"^\d{1,3}$")


def normalize_assignment(declaration_month: str, declaration_batch: str) -> tuple[str, str]:
    month = str(declaration_month or "").strip()
    batch_input = str(declaration_batch or "").strip()
    if not MONTH_PATTERN.fullmatch(month):
        raise ValueError("申报年月必须是6位数字，格式为YYYYMM")
    try:
        datetime.strptime(month, "%Y%m")
    except ValueError as exc:
        raise ValueError("申报年月不是有效月份，请按YYYYMM填写") from exc
    if not BATCH_PATTERN.fullmatch(batch_input):
        raise ValueError("申报批次必须是1至3位数字，例如001或3")
    batch_number = int(batch_input)
    if batch_number < 1:
        raise ValueError("申报批次必须大于000")
    batch = str(batch_number).zfill(3)
    if month == "202512" and batch == "002":
        raise ValueError("申报年月202512按现有业务规则需要跳过002批次")
    return month, batch


def list_customs_declaration_options() -> list[dict[str, Any]]:
    init_database()
    with db_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT customs_declaration_no, MIN(contract_no) AS contract_no, "
                "MIN(invoice_no) AS invoice_no, MIN(declaration_date) AS declaration_date, "
                "MIN(export_date) AS export_date, "
                "COUNT(*) AS item_count, MIN(declaration_month) AS declaration_month, "
                "MIN(declaration_batch) AS declaration_batch, "
                "SUM(CASE WHEN correlation_no IS NOT NULL THEN 1 ELSE 0 END) AS assigned_count "
                "FROM customs_declaration_items "
                "WHERE customs_declaration_no IS NOT NULL AND customs_declaration_no <> '' "
                "GROUP BY customs_declaration_no "
                "ORDER BY declaration_date DESC, customs_declaration_no DESC"
            )
            rows = cursor.fetchall()
    for row in rows:
        if row.get("declaration_date"):
            row["declaration_date"] = row["declaration_date"].isoformat()
        if row.get("export_date"):
            row["export_date"] = row["export_date"].isoformat()
        row["item_count"] = int(row["item_count"])
        row["assigned_count"] = int(row["assigned_count"])
        row["converted"] = row["assigned_count"] == row["item_count"]
    return rows


def build_export_records(
    customs_rows: list[dict[str, Any]],
    declaration_month: str,
    declaration_batch: str,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    month, batch = normalize_assignment(declaration_month, declaration_batch)
    if not customs_rows:
        raise ValueError("未找到该报关单号对应的商品明细")

    upload_batch_id = str(uuid4())
    export_records: list[dict[str, Any]] = []
    assignments: list[dict[str, str]] = []
    seen_items: set[int] = set()
    for row in customs_rows:
        customs_no = str(row.get("customs_declaration_no") or "").strip()
        if not CUSTOMS_NO_PATTERN.fullmatch(customs_no):
            raise ValueError(f"报关单号必须是18位数字，当前值为：{customs_no or '空'}")
        try:
            item_number = int(str(row.get("item_no") or "").strip())
        except ValueError as exc:
            raise ValueError(f"商品项号不是有效数字：{row.get('item_no')}") from exc
        if item_number < 1 or item_number > 999:
            raise ValueError(f"商品项号{item_number}无法补足为三位报关单商品项号")
        if item_number in seen_items:
            raise ValueError(f"报关单内存在重复商品项号：{item_number}")
        seen_items.add(item_number)

        sequence_no = str(item_number).zfill(8)
        correlation_no = f"{month}{batch}{sequence_no}"
        export_customs_no = f"{customs_no}{str(item_number).zfill(3)}"
        quantity = row.get("quantity_value")
        quantity_unit = str(row.get("quantity_unit") or "").strip()
        total_price = row.get("total_price")
        currency = str(row.get("currency") or "").strip().upper()
        if quantity is None or not quantity_unit:
            raise ValueError(
                f"商品项号{item_number}的数量及单位未正确拆分，请重新上传报关资料"
            )
        if total_price is None or currency != "USD":
            raise ValueError(
                f"商品项号{item_number}的总价或币制无效；美元离岸价只接受USD总价"
            )
        export_date = row.get("export_date")
        if export_date is None:
            raise ValueError(
                f"报关单{customs_no}尚未匹配出口日期，请先上传报关单出口日期Excel"
            )
        if not row.get("invoice_no") or not row.get("product_code") or not row.get("product_name"):
            raise ValueError(f"商品项号{item_number}缺少发票号、商品代码或商品名称")

        export_records.append(
            {
                "declaration_month": month,
                "declaration_batch": batch,
                "sequence_no": sequence_no,
                "correlation_no": correlation_no,
                "contract_no": row.get("contract_no"),
                "export_invoice_no": row["invoice_no"],
                "customs_declaration_no": export_customs_no,
                "agent_export_certificate_no": None,
                "export_date": export_date,
                "export_product_code": row["product_code"],
                "export_product_name": row["product_name"],
                "measurement_unit": quantity_unit,
                "export_quantity": quantity,
                "fob_value_usd": total_price,
                "declared_product_code": None,
                "tax_refund_business_type": None,
                "remark": None,
                "upload_batch_id": upload_batch_id,
                "uploaded_file_name": f"报关资料生成:{row['uploaded_file_name']}",
                "source_hash": row["source_hash"],
                "source_sheet": row["source_sheet"],
                "source_row": row["source_row"],
            }
        )
        assignments.append(
            {
                "id": str(row["id"]),
                "declaration_month": month,
                "declaration_batch": batch,
                "sequence_no": sequence_no,
                "correlation_no": correlation_no,
                "export_customs_no": export_customs_no,
                "old_correlation_no": str(row.get("correlation_no") or ""),
            }
        )
    return export_records, assignments


def convert_customs_declaration_to_export_details(
    customs_declaration_no: str,
    declaration_month: str,
    declaration_batch: str,
) -> dict[str, Any]:
    customs_no = str(customs_declaration_no or "").strip()
    if not CUSTOMS_NO_PATTERN.fullmatch(customs_no):
        raise ValueError("请选择一个有效的18位报关单号")
    month, batch = normalize_assignment(declaration_month, declaration_batch)
    init_database()
    inserted_rows = 0
    updated_rows = 0
    allocation_stats: dict[str, Any] = {}
    with db_connection() as connection:
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT * FROM customs_declaration_items "
                    "WHERE customs_declaration_no = %s "
                    "ORDER BY CAST(item_no AS UNSIGNED), id",
                    (customs_no,),
                )
                customs_rows = cursor.fetchall()
                export_records, assignments = build_export_records(customs_rows, month, batch)

                correlations = [record["correlation_no"] for record in export_records]
                placeholders = ", ".join(["%s"] * len(correlations))
                cursor.execute(
                    "SELECT correlation_no, customs_declaration_no "
                    f"FROM tax_refund_export_details WHERE correlation_no IN ({placeholders})",
                    correlations,
                )
                existing = {row["correlation_no"]: row for row in cursor.fetchall()}
                for record in export_records:
                    current = existing.get(record["correlation_no"])
                    if current and current["customs_declaration_no"] != record["customs_declaration_no"]:
                        raise ValueError(
                            f"关联号{record['correlation_no']}已属于报关单商品"
                            f"{current['customs_declaration_no']}，不能覆盖为"
                            f"{record['customs_declaration_no']}"
                        )

                columns = list(export_records[0])
                quoted_columns = ", ".join(f"`{column}`" for column in columns)
                value_placeholders = ", ".join(["%s"] * len(columns))
                export_customs_numbers = [
                    record["customs_declaration_no"] for record in export_records
                ]
                customs_placeholders = ", ".join(["%s"] * len(export_customs_numbers))
                cursor.execute(
                    "SELECT id, customs_declaration_no, correlation_no "
                    "FROM tax_refund_export_details "
                    f"WHERE customs_declaration_no IN ({customs_placeholders}) "
                    "AND uploaded_file_name LIKE '报关资料生成:%%' FOR UPDATE",
                    export_customs_numbers,
                )
                generated_by_customs = {
                    row["customs_declaration_no"]: row for row in cursor.fetchall()
                }
                update_sql = ", ".join(f"`{column}` = %s" for column in columns)
                export_ids: list[int] = []
                for record in export_records:
                    previous = generated_by_customs.get(record["customs_declaration_no"])
                    values = tuple(record[column] for column in columns)
                    if previous:
                        cursor.execute(
                            f"UPDATE tax_refund_export_details SET {update_sql} WHERE id = %s",
                            (*values, previous["id"]),
                        )
                        cursor.execute(
                            "UPDATE purchase_inventory_allocations SET correlation_no = %s "
                            "WHERE export_detail_id = %s",
                            (record["correlation_no"], previous["id"]),
                        )
                        export_ids.append(int(previous["id"]))
                        updated_rows += 1
                    else:
                        cursor.execute(
                            f"INSERT INTO tax_refund_export_details ({quoted_columns}) "
                            f"VALUES ({value_placeholders})",
                            values,
                        )
                        export_ids.append(int(cursor.lastrowid))
                        inserted_rows += 1
                cursor.executemany(
                    "UPDATE customs_declaration_items SET declaration_month = %s, "
                    "declaration_batch = %s, sequence_no = %s, correlation_no = %s "
                    "WHERE id = %s",
                    [
                        (
                            assignment["declaration_month"],
                            assignment["declaration_batch"],
                            assignment["sequence_no"],
                            assignment["correlation_no"],
                            assignment["id"],
                        )
                        for assignment in assignments
                    ],
                )
                export_by_customs = {
                    record["customs_declaration_no"]: record for record in export_records
                }
                specification_by_customs = {
                    f"{customs_no}{str(int(row['item_no'])).zfill(3)}": row["specification"]
                    for row in customs_rows
                }
                id_placeholders = ", ".join(["%s"] * len(export_ids))
                cursor.execute(
                    "SELECT * FROM tax_refund_export_details "
                    f"WHERE id IN ({id_placeholders}) ORDER BY correlation_no FOR UPDATE",
                    export_ids,
                )
                fifo_exports = cursor.fetchall()
                for export_row in fifo_exports:
                    full_customs_no = export_row["customs_declaration_no"]
                    export_row["inventory_sku"] = specification_by_customs.get(
                        full_customs_no
                    )
                    if full_customs_no not in export_by_customs:
                        raise ValueError(f"未找到出口商品{full_customs_no}对应的报关商品明细")
                allocation_stats = ensure_fifo_allocations(
                    cursor, fifo_exports, str(uuid4())
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    return {
        "customs_declaration_no": customs_no,
        "declaration_month": month,
        "declaration_batch": batch,
        "processed_rows": len(export_records),
        "inserted_rows": len(export_records) - updated_rows,
        "updated_rows": updated_rows,
        **allocation_stats,
        "table": "tax_refund_export_details",
    }
