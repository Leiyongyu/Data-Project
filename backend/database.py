from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pymysql
from pymysql.connections import Connection

from backend.config import settings


def _ensure_customs_declaration_columns(cursor) -> None:
    cursor.execute("SHOW COLUMNS FROM customs_declaration_items")
    columns = {row["Field"] for row in cursor.fetchall()}
    if "customs_declaration_no" not in columns:
        cursor.execute(
            "ALTER TABLE customs_declaration_items "
            "ADD COLUMN customs_declaration_no VARCHAR(30) NULL "
            "COMMENT 'PDF海关出口货物报关单页面的18位海关编号，即报关单号' "
            "AFTER invoice_no"
        )
    if "declaration_date" not in columns:
        cursor.execute(
            "ALTER TABLE customs_declaration_items "
            "ADD COLUMN declaration_date DATE NULL "
            "COMMENT 'PDF海关出口货物报关单页面的申报日期' "
            "AFTER customs_declaration_no"
        )
    additions = {
        "export_date": (
            "DATE NULL COMMENT '根据18位报关单号从报关单出口日期表自动匹配的出口日期' "
            "AFTER declaration_date"
        ),
        "declaration_month": (
            "CHAR(6) NULL COMMENT '生成出口明细时填写的申报年月，格式YYYYMM；初次上传为空' "
            "AFTER export_date"
        ),
        "declaration_batch": (
            "CHAR(3) NULL COMMENT '生成出口明细时填写的三位申报批次；初次上传为空' "
            "AFTER declaration_month"
        ),
        "sequence_no": (
            "CHAR(8) NULL COMMENT '报关单商品项号补足8位后的申报序号；初次上传为空' "
            "AFTER declaration_batch"
        ),
        "correlation_no": (
            "VARCHAR(50) NULL COMMENT '申报年月+三位申报批次+八位序号；初次上传为空' "
            "AFTER sequence_no"
        ),
        "quantity_value": (
            "DECIMAL(20,6) NULL COMMENT '数量及单位按/拆分后的第一数量，用作出口数量' "
            "AFTER quantity_and_unit"
        ),
        "quantity_unit": (
            "VARCHAR(50) NULL COMMENT '数量及单位按/拆分后的第一单位，用作出口计量单位' "
            "AFTER quantity_value"
        ),
        "second_quantity_value": (
            "DECIMAL(20,6) NULL COMMENT '数量及单位按/拆分后的第二数量，例如法定第二数量或重量' "
            "AFTER quantity_unit"
        ),
        "second_quantity_unit": (
            "VARCHAR(50) NULL COMMENT '数量及单位按/拆分后的第二单位，例如千克' "
            "AFTER second_quantity_value"
        ),
        "unit_price": (
            "DECIMAL(24,12) NULL COMMENT '单价/总价/币制按/拆分后的单价' "
            "AFTER price_total_currency"
        ),
        "total_price": (
            "DECIMAL(20,4) NULL COMMENT '单价/总价/币制按/拆分后的总价，用作美元离岸价' "
            "AFTER unit_price"
        ),
        "currency": (
            "VARCHAR(20) NULL COMMENT '单价/总价/币制按/拆分后的币制，例如USD' "
            "AFTER total_price"
        ),
    }
    for column, definition in additions.items():
        if column not in columns:
            cursor.execute(
                f"ALTER TABLE customs_declaration_items ADD COLUMN {column} {definition}"
            )
    cursor.execute("SHOW INDEX FROM customs_declaration_items")
    indexes = {row["Key_name"] for row in cursor.fetchall()}
    if "idx_customs_declaration_no" not in indexes:
        cursor.execute(
            "ALTER TABLE customs_declaration_items "
            "ADD INDEX idx_customs_declaration_no (customs_declaration_no)"
        )
    if "idx_customs_correlation_no" not in indexes:
        cursor.execute(
            "ALTER TABLE customs_declaration_items "
            "ADD INDEX idx_customs_correlation_no (correlation_no)"
        )


def _ensure_export_detail_columns(cursor) -> None:
    cursor.execute("SHOW COLUMNS FROM tax_refund_export_details LIKE 'export_date'")
    export_date = cursor.fetchone()
    if export_date and export_date["Null"] == "NO":
        cursor.execute(
            "ALTER TABLE tax_refund_export_details "
            "MODIFY COLUMN export_date DATE NULL "
            "COMMENT '出口日期；由报关资料生成时按业务要求暂为空'"
        )


def _ensure_purchase_detail_fifo_columns(cursor) -> None:
    cursor.execute("SHOW COLUMNS FROM tax_refund_purchase_details")
    column_info = {row["Field"]: row for row in cursor.fetchall()}
    columns = set(column_info)
    additions = {
        "detail_key": (
            "VARCHAR(200) NULL COMMENT '进货明细唯一键；MANUAL:关联号或FIFO:出口明细ID:库存批次ID' "
            "AFTER id"
        ),
        "source_type": (
            "VARCHAR(30) NOT NULL DEFAULT 'MANUAL_EXCEL' "
            "COMMENT '数据来源：MANUAL_EXCEL手工Excel或FIFO_INVOICE发票库存分配' "
            "AFTER detail_key"
        ),
        "inventory_allocation_id": (
            "BIGINT UNSIGNED NULL COMMENT 'FIFO生成行对应的库存扣减流水ID；手工Excel行为NULL' "
            "AFTER source_type"
        ),
        "allocation_sequence": (
            "INT NOT NULL DEFAULT 1 COMMENT '同一关联号由多张发票拆分时的FIFO分配顺序，从1开始' "
            "AFTER inventory_allocation_id"
        ),
    }
    for column, definition in additions.items():
        if column not in columns:
            cursor.execute(
                f"ALTER TABLE tax_refund_purchase_details ADD COLUMN {column} {definition}"
            )
    cursor.execute(
        "UPDATE tax_refund_purchase_details "
        "SET detail_key = CONCAT('MANUAL:', correlation_no) "
        "WHERE detail_key IS NULL OR detail_key = ''"
    )
    if "detail_key" not in column_info or column_info["detail_key"]["Null"] == "YES":
        cursor.execute(
            "ALTER TABLE tax_refund_purchase_details MODIFY COLUMN detail_key VARCHAR(200) NOT NULL "
            "COMMENT '进货明细唯一键；MANUAL:关联号或FIFO:出口明细ID:库存批次ID'"
        )
    cursor.execute("SHOW INDEX FROM tax_refund_purchase_details")
    indexes = {row["Key_name"]: int(row["Non_unique"]) for row in cursor.fetchall()}
    if "uk_purchase_correlation_no" in indexes:
        cursor.execute(
            "ALTER TABLE tax_refund_purchase_details DROP INDEX uk_purchase_correlation_no"
        )
    if "uk_purchase_detail_key" not in indexes:
        cursor.execute(
            "ALTER TABLE tax_refund_purchase_details "
            "ADD UNIQUE INDEX uk_purchase_detail_key (detail_key)"
        )
    if "uk_purchase_inventory_allocation" not in indexes:
        cursor.execute(
            "ALTER TABLE tax_refund_purchase_details "
            "ADD UNIQUE INDEX uk_purchase_inventory_allocation (inventory_allocation_id)"
        )
    if "idx_purchase_correlation_no" not in indexes:
        cursor.execute(
            "ALTER TABLE tax_refund_purchase_details "
            "ADD INDEX idx_purchase_correlation_no (correlation_no)"
        )


def _connect(database: str | None = None) -> Connection:
    return pymysql.connect(
        host=settings.mysql_host,
        port=settings.mysql_port,
        user=settings.mysql_user,
        password=settings.mysql_password,
        database=database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
    )


def init_database() -> None:
    database_name = settings.mysql_database.replace("`", "``")
    connection = _connect()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{database_name}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        connection.commit()
    finally:
        connection.close()

    schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    connection = _connect(settings.mysql_database)
    try:
        with connection.cursor() as cursor:
            for statement in schema.split(";"):
                if statement.strip():
                    cursor.execute(statement)
            _ensure_customs_declaration_columns(cursor)
            _ensure_export_detail_columns(cursor)
            _ensure_purchase_detail_fifo_columns(cursor)
        connection.commit()
    finally:
        connection.close()


@contextmanager
def db_connection() -> Iterator[Connection]:
    connection = _connect(settings.mysql_database)
    try:
        yield connection
    finally:
        connection.close()
