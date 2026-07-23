from __future__ import annotations

from typing import Any, Literal

from backend.customs_declaration_pdf_parser import parse_customs_declaration_pdf
from backend.customs_declaration_parser import parse_customs_declaration_workbook
from backend.customs_export_date_parser import (
    parse_customs_export_date_images,
    parse_customs_export_date_workbook,
)
from backend.database import db_connection, init_database
from backend.inventory_service import sync_invoice_inventory
from backend.purchase_invoice_parser import parse_purchase_invoice_pdf
from backend.receipt_parser import parse_receipts_workbook
from backend.tax_refund_parser import parse_detail_workbook


TABLE_BY_KIND = {
    "export": "tax_refund_export_details",
    "purchase": "tax_refund_purchase_details",
    "receipt": "foreign_exchange_receipts",
    "customs_declaration": "customs_declaration_items",
    "customs_export_date": "customs_export_dates",
}

KEY_COLUMNS_BY_KIND = {
    "export": ("correlation_no",),
    "purchase": ("detail_key",),
    "receipt": ("contract_no", "customs_declaration_no"),
    "customs_declaration": ("contract_no", "item_no"),
    "customs_export_date": ("customs_declaration_no",),
}


def normalized_key(record: dict[str, Any], key_columns: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(str(record.get(column) or "").strip().upper() for column in key_columns)


def upsert_records(
    cursor,
    table: str,
    records: list[dict[str, Any]],
    key_columns: tuple[str, ...],
) -> tuple[int, int]:
    if not records:
        return 0, 0
    quoted_keys = ", ".join(f"`{column}`" for column in key_columns)
    cursor.execute(f"SELECT {quoted_keys} FROM `{table}`")
    existing_keys = {normalized_key(row, key_columns) for row in cursor.fetchall()}
    inserted_rows = sum(normalized_key(record, key_columns) not in existing_keys for record in records)
    updated_rows = len(records) - inserted_rows

    columns = list(records[0])
    quoted_columns = ", ".join(f"`{column}`" for column in columns)
    placeholders = ", ".join(["%s"] * len(columns))
    update_columns = [column for column in columns if column not in key_columns]
    updates = ", ".join(f"`{column}` = VALUES(`{column}`)" for column in update_columns)
    sql = (
        f"INSERT INTO `{table}` ({quoted_columns}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {updates}"
    )
    cursor.executemany(sql, [tuple(record[column] for column in columns) for record in records])
    return inserted_rows, updated_rows


def replace_customs_declaration_records(
    records: list[dict[str, Any]], metadata: dict[str, Any]
) -> dict[str, Any]:
    init_database()
    key_columns = KEY_COLUMNS_BY_KIND["customs_declaration"]
    deduplicated = {
        normalized_key(record, key_columns): record for record in records
    }
    records = list(deduplicated.values())
    contract_no = records[0]["contract_no"]
    with db_connection() as connection:
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT customs_declaration_no, declaration_month, declaration_batch "
                    "FROM customs_declaration_items "
                    "WHERE contract_no = %s",
                    (contract_no,),
                )
                existing_records = cursor.fetchall()
                existing_rows = len(existing_records)
                assignments = {
                    (row["declaration_month"], row["declaration_batch"])
                    for row in existing_records
                    if row.get("declaration_month") and row.get("declaration_batch")
                }
                existing_customs_numbers = {
                    str(row["customs_declaration_no"]).strip()
                    for row in existing_records
                    if row.get("customs_declaration_no")
                }
                new_customs_number = str(records[0].get("customs_declaration_no") or "").strip()
                matched_export_date = None
                if new_customs_number:
                    cursor.execute(
                        "SELECT export_date FROM customs_export_dates "
                        "WHERE customs_declaration_no = %s",
                        (new_customs_number,),
                    )
                    matched_row = cursor.fetchone()
                    matched_export_date = matched_row["export_date"] if matched_row else None
                for record in records:
                    record["export_date"] = matched_export_date
                if (
                    len(assignments) == 1
                    and existing_customs_numbers == {new_customs_number}
                ):
                    declaration_month, declaration_batch = next(iter(assignments))
                    for record in records:
                        sequence_no = str(int(record["item_no"])).zfill(8)
                        record["declaration_month"] = declaration_month
                        record["declaration_batch"] = declaration_batch
                        record["sequence_no"] = sequence_no
                        record["correlation_no"] = (
                            f"{declaration_month}{declaration_batch}{sequence_no}"
                        )
                cursor.execute(
                    "DELETE FROM customs_declaration_items WHERE contract_no = %s",
                    (contract_no,),
                )
                columns = list(records[0])
                quoted_columns = ", ".join(f"`{column}`" for column in columns)
                placeholders = ", ".join(["%s"] * len(columns))
                cursor.executemany(
                    f"INSERT INTO customs_declaration_items ({quoted_columns}) "
                    f"VALUES ({placeholders})",
                    [tuple(record[column] for column in columns) for record in records],
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return {
        **metadata,
        "replaced_rows": existing_rows,
        "table": TABLE_BY_KIND["customs_declaration"],
        "processed_rows": len(records),
        "inserted_rows": len(records) if existing_rows == 0 else 0,
        "updated_rows": len(records) if existing_rows > 0 else 0,
    }


def import_customs_declaration_package(
    excel_content: bytes,
    excel_file_name: str,
    pdf_content: bytes,
    pdf_file_name: str,
) -> dict[str, Any]:
    records, metadata = parse_customs_declaration_workbook(
        excel_content, excel_file_name
    )
    pdf_metadata = parse_customs_declaration_pdf(pdf_content, pdf_file_name)
    excel_contract = str(metadata["contract_no"]).strip().upper()
    pdf_contract = str(pdf_metadata["contract_no"]).strip().upper()
    if excel_contract != pdf_contract:
        raise ValueError(
            f"合同协议号不一致：Excel为{excel_contract}，PDF为{pdf_contract}"
        )
    for record in records:
        record["customs_declaration_no"] = pdf_metadata["customs_declaration_no"]
        record["declaration_date"] = pdf_metadata["declaration_date"]
    metadata.update(
        {
            "pdf_file_name": pdf_metadata["pdf_file_name"],
            "pdf_source_hash": pdf_metadata["pdf_source_hash"],
            "pdf_target_pages": pdf_metadata["pdf_target_pages"],
            "customs_declaration_no": pdf_metadata["customs_declaration_no"],
            "declaration_date": pdf_metadata["declaration_date"],
        }
    )
    return replace_customs_declaration_records(records, metadata)


def import_purchase_invoice_pdf(
    content: bytes, file_name: str
) -> dict[str, Any]:
    records, metadata = parse_purchase_invoice_pdf(content, file_name)
    init_database()
    invoice_no = records[0]["invoice_no"]
    inventory_result: dict[str, Any] = {}
    with db_connection() as connection:
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT COUNT(*) AS count FROM purchase_invoice_items "
                    "WHERE invoice_no = %s",
                    (invoice_no,),
                )
                existing_rows = int(cursor.fetchone()["count"])
                inventory_result = sync_invoice_inventory(cursor, records)
                cursor.execute(
                    "DELETE FROM purchase_invoice_items WHERE invoice_no = %s",
                    (invoice_no,),
                )
                columns = list(records[0])
                quoted_columns = ", ".join(f"`{column}`" for column in columns)
                placeholders = ", ".join(["%s"] * len(columns))
                cursor.executemany(
                    f"INSERT INTO purchase_invoice_items ({quoted_columns}) "
                    f"VALUES ({placeholders})",
                    [tuple(record[column] for column in columns) for record in records],
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return {
        **metadata,
        **inventory_result,
        "replaced_rows": existing_rows,
        "table": "purchase_invoice_items",
        "processed_rows": len(records),
        "inserted_rows": len(records) if existing_rows == 0 else 0,
        "updated_rows": len(records) if existing_rows > 0 else 0,
    }


def import_excel_workbook(
    content: bytes,
    file_name: str,
    kind: Literal[
        "export", "purchase", "receipt", "customs_declaration", "customs_export_date"
    ],
) -> dict[str, Any]:
    if kind not in TABLE_BY_KIND:
        raise ValueError("不支持的Excel文件类型")
    if not file_name.lower().endswith((".xlsx", ".xlsm")):
        raise ValueError("上传文件必须是 .xlsx 或 .xlsm")

    if kind == "customs_declaration":
        records, metadata = parse_customs_declaration_workbook(content, file_name)
        return replace_customs_declaration_records(records, metadata)
    elif kind == "customs_export_date":
        records, metadata = parse_customs_export_date_workbook(content, file_name)
    elif kind == "receipt":
        records, metadata = parse_receipts_workbook(content, file_name)
    else:
        records, metadata = parse_detail_workbook(content, file_name, kind)

    init_database()
    table = TABLE_BY_KIND[kind]
    key_columns = KEY_COLUMNS_BY_KIND[kind]
    deduplicated = {}
    for record in records:
        deduplicated[normalized_key(record, key_columns)] = record
    records = list(deduplicated.values())
    with db_connection() as connection:
        try:
            with connection.cursor() as cursor:
                inserted_rows, updated_rows = upsert_records(
                    cursor, table, records, key_columns
                )
                if kind == "export":
                    cursor.execute(
                        "UPDATE tax_refund_purchase_details p "
                        "JOIN tax_refund_export_details e ON e.correlation_no = p.correlation_no "
                        "SET p.contract_no = e.contract_no "
                        "WHERE e.contract_no IS NOT NULL"
                    )
                elif kind == "purchase":
                    cursor.execute(
                        "UPDATE tax_refund_purchase_details p "
                        "JOIN tax_refund_export_details e ON e.correlation_no = p.correlation_no "
                        "SET p.contract_no = e.contract_no "
                        "WHERE e.contract_no IS NOT NULL AND p.source_hash = %s",
                        (metadata["source_hash"],),
                    )
                elif kind == "customs_export_date":
                    cursor.execute(
                        "UPDATE customs_declaration_items c "
                        "JOIN customs_export_dates d "
                        "ON d.customs_declaration_no = c.customs_declaration_no "
                        "SET c.export_date = d.export_date"
                    )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    return {
        **metadata,
        "table": table,
        "processed_rows": len(records),
        "inserted_rows": inserted_rows,
        "updated_rows": updated_rows,
    }


def import_customs_export_date_image_batch(
    files: list[tuple[bytes, str]],
) -> dict[str, Any]:
    records, metadata = parse_customs_export_date_images(files)
    table = TABLE_BY_KIND["customs_export_date"]
    key_columns = KEY_COLUMNS_BY_KIND["customs_export_date"]
    deduplicated = {
        normalized_key(record, key_columns): record for record in records
    }
    records = list(deduplicated.values())
    init_database()
    with db_connection() as connection:
        try:
            with connection.cursor() as cursor:
                inserted_rows, updated_rows = upsert_records(
                    cursor, table, records, key_columns
                )
                cursor.execute(
                    "UPDATE customs_declaration_items c "
                    "JOIN customs_export_dates d "
                    "ON d.customs_declaration_no = c.customs_declaration_no "
                    "SET c.export_date = d.export_date"
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return {
        **metadata,
        "table": table,
        "processed_rows": len(records),
        "inserted_rows": inserted_rows,
        "updated_rows": updated_rows,
    }


def import_customs_declaration_package_batch(
    excel_files: list[tuple[bytes, str]],
    pdf_files: list[tuple[bytes, str]],
) -> dict[str, Any]:
    if not excel_files or not pdf_files:
        raise ValueError("请同时选择报关Excel和报关PDF")
    parsed_excels: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] = {}
    for content, file_name in excel_files:
        records, metadata = parse_customs_declaration_workbook(content, file_name)
        contract = str(metadata["contract_no"]).strip().upper()
        if contract in parsed_excels:
            raise ValueError(f"批量上传中合同{contract}存在重复报关Excel")
        parsed_excels[contract] = (records, metadata)

    parsed_pdfs: dict[str, dict[str, Any]] = {}
    for content, file_name in pdf_files:
        metadata = parse_customs_declaration_pdf(content, file_name)
        contract = str(metadata["contract_no"]).strip().upper()
        if contract in parsed_pdfs:
            raise ValueError(f"批量上传中合同{contract}存在重复报关PDF")
        parsed_pdfs[contract] = metadata

    missing_pdfs = sorted(set(parsed_excels) - set(parsed_pdfs))
    missing_excels = sorted(set(parsed_pdfs) - set(parsed_excels))
    if missing_pdfs or missing_excels:
        parts = []
        if missing_pdfs:
            parts.append(f"缺少PDF：{','.join(missing_pdfs)}")
        if missing_excels:
            parts.append(f"缺少Excel：{','.join(missing_excels)}")
        raise ValueError("；".join(parts))

    results = []
    for contract in sorted(parsed_excels):
        records, metadata = parsed_excels[contract]
        pdf_metadata = parsed_pdfs[contract]
        for record in records:
            record["customs_declaration_no"] = pdf_metadata["customs_declaration_no"]
            record["declaration_date"] = pdf_metadata["declaration_date"]
        metadata.update(
            {
                "pdf_file_name": pdf_metadata["pdf_file_name"],
                "pdf_source_hash": pdf_metadata["pdf_source_hash"],
                "pdf_target_pages": pdf_metadata["pdf_target_pages"],
                "customs_declaration_no": pdf_metadata["customs_declaration_no"],
                "declaration_date": pdf_metadata["declaration_date"],
            }
        )
        results.append(replace_customs_declaration_records(records, metadata))
    return {
        "package_count": len(results),
        "processed_rows": sum(result["processed_rows"] for result in results),
        "inserted_rows": sum(result["inserted_rows"] for result in results),
        "updated_rows": sum(result["updated_rows"] for result in results),
        "files": results,
        "table": "customs_declaration_items",
    }


def import_purchase_invoice_pdf_batch(
    files: list[tuple[bytes, str]],
) -> dict[str, Any]:
    if not files:
        raise ValueError("请至少选择一张进项发票PDF")
    parsed_files = [
        parse_purchase_invoice_pdf(content, file_name) for content, file_name in files
    ]
    invoice_numbers = [metadata["invoice_no"] for _, metadata in parsed_files]
    if len(set(invoice_numbers)) != len(invoice_numbers):
        raise ValueError("批量上传中存在重复发票号码")

    results: list[dict[str, Any]] = []
    init_database()
    with db_connection() as connection:
        try:
            with connection.cursor() as cursor:
                for records, metadata in parsed_files:
                    invoice_no = records[0]["invoice_no"]
                    cursor.execute(
                        "SELECT COUNT(*) AS count FROM purchase_invoice_items "
                        "WHERE invoice_no = %s",
                        (invoice_no,),
                    )
                    existing_rows = int(cursor.fetchone()["count"])
                    inventory_result = sync_invoice_inventory(cursor, records)
                    cursor.execute(
                        "DELETE FROM purchase_invoice_items WHERE invoice_no = %s",
                        (invoice_no,),
                    )
                    columns = list(records[0])
                    quoted_columns = ", ".join(f"`{column}`" for column in columns)
                    placeholders = ", ".join(["%s"] * len(columns))
                    cursor.executemany(
                        f"INSERT INTO purchase_invoice_items ({quoted_columns}) "
                        f"VALUES ({placeholders})",
                        [tuple(record[column] for column in columns) for record in records],
                    )
                    results.append(
                        {
                            **metadata,
                            **inventory_result,
                            "replaced_rows": existing_rows,
                            "processed_rows": len(records),
                            "inserted_rows": len(records) if existing_rows == 0 else 0,
                            "updated_rows": len(records) if existing_rows > 0 else 0,
                        }
                    )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return {
        "invoice_count": len(results),
        "processed_rows": sum(result["processed_rows"] for result in results),
        "inserted_rows": sum(result["inserted_rows"] for result in results),
        "updated_rows": sum(result["updated_rows"] for result in results),
        "inventory_rows": sum(result["inventory_rows"] for result in results),
        "inventory_inserted_rows": sum(
            result["inventory_inserted_rows"] for result in results
        ),
        "inventory_updated_rows": sum(
            result["inventory_updated_rows"] for result in results
        ),
        "files": results,
        "table": "purchase_invoice_items",
    }
