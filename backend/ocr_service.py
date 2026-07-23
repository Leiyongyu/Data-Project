from __future__ import annotations

from threading import Lock
from typing import Any

from PIL import Image
from rapidocr import RapidOCR


_engine: RapidOCR | None = None
_engine_lock = Lock()


def ocr_image(image: Image.Image) -> Any:
    """在线程池中串行调用同一个离线OCR引擎，避免模型重复加载。"""
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = RapidOCR()
        return _engine(image.convert("RGB"))


def ocr_lines(image: Image.Image) -> list[str]:
    result = ocr_image(image)
    return [str(value).strip() for value in (result.txts or ()) if str(value).strip()]
