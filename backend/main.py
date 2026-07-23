from __future__ import annotations

from typing import Literal

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend.customs_export_service import (
    convert_customs_declaration_to_export_details,
    list_customs_declaration_options,
)
from backend.database import init_database
from backend.exporter import generate_final_package
from backend.importer import (
    import_customs_declaration_package_batch,
    import_customs_declaration_package,
    import_customs_export_date_image_batch,
    import_excel_workbook,
    import_purchase_invoice_pdf_batch,
    import_purchase_invoice_pdf,
)
from backend.queries import database_status


app = FastAPI(title="退税Excel数据上传 API", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5174", "http://127.0.0.1:5174"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CustomsExportRequest(BaseModel):
    customs_declaration_no: str
    declaration_month: str
    declaration_batch: str


@app.on_event("startup")
def startup() -> None:
    init_database()


@app.get("/api/health")
def health():
    try:
        return {"ok": True, **database_status()}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"数据库连接失败: {exc}") from exc


async def read_excel_upload(file: UploadFile) -> tuple[bytes, str]:
    file_name = file.filename or "upload.xlsx"
    if not file_name.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="只支持 .xlsx 或 .xlsm 文件")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="单个文件不能超过50MB")
    return content, file_name


async def read_pdf_upload(file: UploadFile) -> tuple[bytes, str]:
    file_name = file.filename or "upload.pdf"
    if not file_name.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="配套文件只支持 .pdf")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="上传的PDF文件为空")
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="单个PDF文件不能超过50MB")
    return content, file_name


async def read_image_upload(file: UploadFile) -> tuple[bytes, str]:
    file_name = file.filename or "upload.jpg"
    if not file_name.lower().endswith((".jpg", ".jpeg", ".png")):
        raise HTTPException(status_code=400, detail="出口日期截图只支持 .jpg、.jpeg 或 .png")
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail=f"{file_name}为空")
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail=f"{file_name}不能超过20MB")
    return content, file_name


async def handle_upload(
    file: UploadFile,
    kind: Literal[
        "export", "purchase", "receipt", "customs_declaration", "customs_export_date"
    ],
    label: str,
):
    content, file_name = await read_excel_upload(file)
    try:
        return await run_in_threadpool(import_excel_workbook, content, file_name, kind)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"{label}上传失败: {exc}") from exc


@app.post("/api/upload/tax-refund-export-details")
async def upload_export_details(file: UploadFile = File(...)):
    return await handle_upload(file, "export", "出口明细")


@app.post("/api/upload/tax-refund-purchase-details")
async def upload_purchase_details(file: UploadFile = File(...)):
    return await handle_upload(file, "purchase", "进货明细")


@app.post("/api/upload/foreign-exchange-receipts")
async def upload_foreign_exchange_receipts(file: UploadFile = File(...)):
    return await handle_upload(file, "receipt", "外汇回款")


@app.post("/api/upload/customs-export-dates")
async def upload_customs_export_dates(file: UploadFile = File(...)):
    return await handle_upload(file, "customs_export_date", "报关单出口日期")


@app.post("/api/upload/customs-export-date-images")
async def upload_customs_export_date_images(files: list[UploadFile] = File(...)):
    if len(files) > 50:
        raise HTTPException(status_code=400, detail="单次最多上传50张出口日期截图")
    image_files = [await read_image_upload(file) for file in files]
    try:
        return await run_in_threadpool(import_customs_export_date_image_batch, image_files)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"出口日期截图上传失败: {exc}") from exc


@app.post("/api/upload/customs-declaration-items")
async def upload_customs_declaration_items(
    excel_file: UploadFile = File(...),
    pdf_file: UploadFile = File(...),
):
    excel_content, excel_file_name = await read_excel_upload(excel_file)
    pdf_content, pdf_file_name = await read_pdf_upload(pdf_file)
    try:
        return await run_in_threadpool(
            import_customs_declaration_package,
            excel_content,
            excel_file_name,
            pdf_content,
            pdf_file_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"报关资料上传失败: {exc}") from exc


@app.post("/api/upload/customs-declaration-items/batch")
async def upload_customs_declaration_items_batch(
    excel_files: list[UploadFile] = File(...),
    pdf_files: list[UploadFile] = File(...),
):
    if len(excel_files) > 50 or len(pdf_files) > 50:
        raise HTTPException(status_code=400, detail="单次最多上传50套报关资料")
    excels = [await read_excel_upload(file) for file in excel_files]
    pdfs = [await read_pdf_upload(file) for file in pdf_files]
    try:
        return await run_in_threadpool(
            import_customs_declaration_package_batch, excels, pdfs
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"报关资料批量上传失败: {exc}") from exc


@app.post("/api/upload/purchase-invoice-items")
async def upload_purchase_invoice_items(file: UploadFile = File(...)):
    content, file_name = await read_pdf_upload(file)
    try:
        return await run_in_threadpool(import_purchase_invoice_pdf, content, file_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"进项发票上传失败: {exc}") from exc


@app.post("/api/upload/purchase-invoice-items/batch")
async def upload_purchase_invoice_items_batch(files: list[UploadFile] = File(...)):
    if len(files) > 100:
        raise HTTPException(status_code=400, detail="单次最多上传100张进项发票")
    pdfs = [await read_pdf_upload(file) for file in files]
    try:
        return await run_in_threadpool(import_purchase_invoice_pdf_batch, pdfs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"进项发票批量上传失败: {exc}") from exc


@app.get("/api/customs-declarations/options")
async def customs_declaration_options():
    try:
        return await run_in_threadpool(list_customs_declaration_options)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"报关单列表读取失败: {exc}") from exc


@app.post("/api/customs-declarations/convert-to-export-details")
async def convert_customs_declaration(payload: CustomsExportRequest):
    try:
        return await run_in_threadpool(
            convert_customs_declaration_to_export_details,
            payload.customs_declaration_no,
            payload.declaration_month,
            payload.declaration_batch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"出口明细生成失败: {exc}") from exc


@app.post("/api/export/final-package")
async def export_final_package():
    try:
        return await run_in_threadpool(generate_final_package)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"最终文件生成失败: {exc}") from exc
