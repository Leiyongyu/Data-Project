from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Any


ZERO = Decimal("0")
CENT = Decimal("0.01")


def decimal_value(value: Any) -> Decimal:
    if value is None:
        return ZERO
    return Decimal(str(value))


def normalize_sku(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def normalized_unit(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def tax_rate_percent(value: Any) -> Decimal:
    text = str(value or "").strip()
    if text.endswith("%"):
        try:
            return Decimal(text[:-1])
        except Exception:
            return ZERO
    return ZERO


def sync_invoice_inventory(cursor, records: list[dict[str, Any]]) -> dict[str, int]:
    """在发票上传事务内同步库存；已消耗数量永不因重新上传而恢复。"""
    if not records:
        return {"inventory_rows": 0, "inventory_inserted_rows": 0, "inventory_updated_rows": 0}
    invoice_no = str(records[0]["invoice_no"])
    cursor.execute(
        "SELECT * FROM purchase_invoice_inventory WHERE invoice_no = %s FOR UPDATE",
        (invoice_no,),
    )
    existing = {int(row["item_sequence"]): row for row in cursor.fetchall()}
    incoming_sequences: set[int] = set()
    inserted = 0
    updated = 0

    for record in records:
        sequence = int(record["item_sequence"])
        incoming_sequences.add(sequence)
        specification = str(record.get("specification") or "").strip()
        sku = normalize_sku(specification)
        unit = str(record.get("unit") or "").strip()
        quantity = decimal_value(record.get("quantity"))
        amount = decimal_value(record.get("amount")).quantize(CENT)
        tax_amount = decimal_value(record.get("tax_amount")).quantize(CENT)
        if not sku or not specification:
            raise ValueError(f"发票商品序号{sequence}缺少规格型号，无法建立SKU库存")
        if not unit:
            raise ValueError(f"发票商品序号{sequence}缺少单位，无法建立库存")
        if quantity <= ZERO:
            raise ValueError(f"发票商品序号{sequence}数量必须大于0")

        current = existing.get(sequence)
        if current:
            consumed_quantity = decimal_value(current["original_quantity"]) - decimal_value(
                current["available_quantity"]
            )
            consumed_amount = decimal_value(current["original_amount"]) - decimal_value(
                current["available_amount"]
            )
            consumed_tax = decimal_value(current["original_tax_amount"]) - decimal_value(
                current["available_tax_amount"]
            )
            if consumed_quantity > ZERO:
                immutable_changed = (
                    current["normalized_sku"] != sku
                    or normalized_unit(current["unit"]) != normalized_unit(unit)
                    or current["invoice_date"] != record["invoice_date"]
                    or current["seller_tax_id"] != record["seller_tax_id"]
                )
                if immutable_changed:
                    raise ValueError(
                        f"发票{invoice_no}商品序号{sequence}已有库存扣减，不能修改SKU、单位、日期或销售方"
                    )
            if quantity < consumed_quantity or amount < consumed_amount or tax_amount < consumed_tax:
                raise ValueError(
                    f"发票{invoice_no}商品序号{sequence}的新数量或金额小于已扣减值，不能覆盖"
                )
            cursor.execute(
                "UPDATE purchase_invoice_inventory SET invoice_date=%s, seller_name=%s, "
                "seller_tax_id=%s, project_name=%s, specification=%s, normalized_sku=%s, unit=%s, "
                "original_quantity=%s, available_quantity=%s, unit_price=%s, original_amount=%s, "
                "available_amount=%s, tax_rate=%s, original_tax_amount=%s, available_tax_amount=%s, "
                "source_hash=%s WHERE id=%s",
                (
                    record["invoice_date"], record["seller_name"], record["seller_tax_id"],
                    record["project_name"], specification, sku, unit, quantity,
                    quantity - consumed_quantity, record.get("unit_price"), amount,
                    amount - consumed_amount, record["tax_rate"], tax_amount,
                    tax_amount - consumed_tax, record["source_hash"], current["id"],
                ),
            )
            updated += 1
        else:
            cursor.execute(
                "INSERT INTO purchase_invoice_inventory "
                "(invoice_no, invoice_date, seller_name, seller_tax_id, item_sequence, project_name, "
                "specification, normalized_sku, unit, original_quantity, available_quantity, "
                "unit_price, original_amount, available_amount, tax_rate, original_tax_amount, "
                "available_tax_amount, source_hash) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    invoice_no, record["invoice_date"], record["seller_name"], record["seller_tax_id"],
                    sequence, record["project_name"], specification, sku, unit, quantity, quantity,
                    record.get("unit_price"), amount, amount, record["tax_rate"], tax_amount,
                    tax_amount, record["source_hash"],
                ),
            )
            inserted += 1

    removed_sequences = set(existing) - incoming_sequences
    for sequence in removed_sequences:
        current = existing[sequence]
        consumed = decimal_value(current["original_quantity"]) - decimal_value(
            current["available_quantity"]
        )
        if consumed > ZERO:
            raise ValueError(
                f"发票{invoice_no}商品序号{sequence}已有库存扣减，重新上传时不能删除该商品"
            )
        cursor.execute("DELETE FROM purchase_invoice_inventory WHERE id = %s", (current["id"],))

    return {
        "inventory_rows": len(records),
        "inventory_inserted_rows": inserted,
        "inventory_updated_rows": updated,
    }


def allocated_money(available_money: Decimal, take: Decimal, available_quantity: Decimal) -> Decimal:
    if take == available_quantity:
        return available_money
    return (available_money * take / available_quantity).quantize(CENT, rounding=ROUND_HALF_UP)


def purchase_detail_from_allocation(
    export_row: dict[str, Any], allocation: dict[str, Any], generation_id: str
) -> dict[str, Any]:
    levy_rate = tax_rate_percent(allocation["tax_rate"])
    inventory_id = int(allocation["inventory_id"])
    allocation_id = int(allocation["allocation_id"])
    sequence = int(allocation["allocation_sequence"])
    sku = allocation["specification"]
    return {
        "detail_key": f"FIFO:{export_row['id']}:{inventory_id}",
        "source_type": "FIFO_INVOICE",
        "inventory_allocation_id": allocation_id,
        "allocation_sequence": sequence,
        "declaration_month": export_row["declaration_month"],
        "declaration_batch": export_row["declaration_batch"],
        "sequence_no": export_row["sequence_no"],
        "correlation_no": export_row["correlation_no"],
        "contract_no": export_row.get("contract_no"),
        "tax_type": "V|增值税",
        "refundable_tax_amount": allocation["allocated_tax_amount"],
        "supplier_tax_id": allocation["seller_tax_id"],
        "purchase_voucher_no": allocation["invoice_no"],
        "invoice_date": allocation["invoice_date"],
        "export_product_code": export_row["export_product_code"],
        "export_product_name": export_row["export_product_name"],
        "measurement_unit": export_row["measurement_unit"],
        "quantity": allocation["allocated_quantity"],
        "taxable_amount": allocation["allocated_amount"],
        "levy_rate_percent": levy_rate,
        "refund_rate_percent": levy_rate,
        "remark": f"FIFO库存分配；发票商品序号{allocation['item_sequence']}；SKU {sku}",
        "upload_batch_id": generation_id,
        "uploaded_file_name": "FIFO库存分配",
        "source_hash": allocation["source_hash"],
        "source_sheet": "进项发票PDF",
        "source_row": int(allocation["item_sequence"]),
    }


def insert_purchase_detail(cursor, record: dict[str, Any]) -> None:
    columns = list(record)
    quoted_columns = ", ".join(f"`{column}`" for column in columns)
    placeholders = ", ".join(["%s"] * len(columns))
    updates = ", ".join(
        f"`{column}` = VALUES(`{column}`)"
        for column in columns
        if column != "detail_key"
    )
    cursor.execute(
        f"INSERT INTO tax_refund_purchase_details ({quoted_columns}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {updates}",
        tuple(record[column] for column in columns),
    )


def ensure_fifo_allocations(
    cursor, export_rows: list[dict[str, Any]], generation_id: str
) -> dict[str, Any]:
    """对没有手工进货明细的报关来源出口行执行SKU+单位FIFO分配。"""
    newly_allocated_quantity = ZERO
    new_allocation_rows = 0
    for export_row in sorted(export_rows, key=lambda row: row["correlation_no"]):
        sku = normalize_sku(export_row.get("inventory_sku"))
        unit = str(export_row.get("measurement_unit") or "").strip()
        demand = decimal_value(export_row.get("export_quantity"))
        if not sku:
            raise ValueError(
                f"关联号{export_row['correlation_no']}缺少报关商品规格型号，无法匹配发票库存"
            )
        if not unit or demand <= ZERO:
            raise ValueError(
                f"关联号{export_row['correlation_no']}的单位或出口数量无效，无法扣减库存"
            )

        cursor.execute(
            "SELECT a.id AS allocation_id, a.inventory_id, a.allocation_sequence, "
            "a.allocated_quantity, a.allocated_amount, a.allocated_tax_amount, "
            "i.invoice_no, i.invoice_date, i.seller_name, i.seller_tax_id, i.item_sequence, "
            "i.project_name, i.specification, i.unit, i.tax_rate, i.source_hash "
            "FROM purchase_inventory_allocations a "
            "JOIN purchase_invoice_inventory i ON i.id = a.inventory_id "
            "WHERE a.export_detail_id = %s ORDER BY a.allocation_sequence FOR UPDATE",
            (export_row["id"],),
        )
        allocations = list(cursor.fetchall())
        allocated_total = sum(
            (decimal_value(row["allocated_quantity"]) for row in allocations), ZERO
        )
        if allocated_total > demand:
            raise ValueError(
                f"关联号{export_row['correlation_no']}已扣库存{allocated_total}，大于当前出口数量{demand}"
            )
        remaining = demand - allocated_total
        supplier_tax_id = allocations[0]["seller_tax_id"] if allocations else None
        next_sequence = len(allocations) + 1

        if remaining > ZERO:
            cursor.execute(
                "SELECT * FROM purchase_invoice_inventory "
                "WHERE normalized_sku = %s AND unit = %s AND available_quantity > 0 "
                "ORDER BY invoice_date, invoice_no, item_sequence FOR UPDATE",
                (sku, unit),
            )
            inventory_rows = cursor.fetchall()
            available_total = sum(
                (decimal_value(row["available_quantity"]) for row in inventory_rows), ZERO
            )
            if available_total < remaining:
                raise ValueError(
                    f"SKU {export_row['inventory_sku']} / 单位{unit}库存不足："
                    f"需要{remaining}，当前可用{available_total}"
                )
            for inventory in inventory_rows:
                if remaining <= ZERO:
                    break
                if supplier_tax_id and inventory["seller_tax_id"] != supplier_tax_id:
                    raise ValueError(
                        f"关联号{export_row['correlation_no']}需要跨供应商扣库存；"
                        "当前版本为保证申报批次一致，要求同一出口商品的FIFO库存来自同一销售方"
                    )
                supplier_tax_id = inventory["seller_tax_id"]
                available_quantity = decimal_value(inventory["available_quantity"])
                take = min(remaining, available_quantity)
                amount = allocated_money(
                    decimal_value(inventory["available_amount"]), take, available_quantity
                )
                tax_amount = allocated_money(
                    decimal_value(inventory["available_tax_amount"]), take, available_quantity
                )
                cursor.execute(
                    "UPDATE purchase_invoice_inventory SET available_quantity = available_quantity - %s, "
                    "available_amount = available_amount - %s, "
                    "available_tax_amount = available_tax_amount - %s WHERE id = %s",
                    (take, amount, tax_amount, inventory["id"]),
                )
                cursor.execute(
                    "INSERT INTO purchase_inventory_allocations "
                    "(generation_id, export_detail_id, correlation_no, inventory_id, "
                    "allocation_sequence, allocated_quantity, allocated_amount, allocated_tax_amount) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        generation_id, export_row["id"], export_row["correlation_no"],
                        inventory["id"], next_sequence, take, amount, tax_amount,
                    ),
                )
                allocation = {
                    "allocation_id": cursor.lastrowid,
                    "inventory_id": inventory["id"],
                    "allocation_sequence": next_sequence,
                    "allocated_quantity": take,
                    "allocated_amount": amount,
                    "allocated_tax_amount": tax_amount,
                    **{
                        key: inventory[key]
                        for key in (
                            "invoice_no", "invoice_date", "seller_name", "seller_tax_id",
                            "item_sequence", "project_name", "specification", "unit",
                            "tax_rate", "source_hash",
                        )
                    },
                }
                allocations.append(allocation)
                remaining -= take
                next_sequence += 1
                new_allocation_rows += 1
                newly_allocated_quantity += take

        suppliers = {row["seller_tax_id"] for row in allocations}
        if len(suppliers) != 1:
            raise ValueError(
                f"关联号{export_row['correlation_no']}的库存分配涉及多个销售方，无法归入单一申报批次"
            )
        for allocation in allocations:
            insert_purchase_detail(
                cursor,
                purchase_detail_from_allocation(export_row, allocation, generation_id),
            )

    return {
        "new_inventory_allocation_rows": new_allocation_rows,
        "new_inventory_allocated_quantity": newly_allocated_quantity,
    }
