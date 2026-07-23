from __future__ import annotations

from typing import Any

from backend.database import db_connection


TABLES = (
    "tax_refund_export_details",
    "tax_refund_purchase_details",
    "foreign_exchange_receipts",
    "customs_declaration_items",
    "customs_export_dates",
    "purchase_invoice_items",
    "purchase_invoice_inventory",
    "purchase_inventory_allocations",
)


def database_status() -> dict[str, Any]:
    counts = {}
    with db_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT DATABASE() AS db, VERSION() AS version")
            server = cursor.fetchone()
            for table in TABLES:
                cursor.execute(f"SELECT COUNT(*) AS count FROM `{table}`")
                counts[table] = cursor.fetchone()["count"]
    return {"database": server["db"], "mysql_version": server["version"], "counts": counts}
