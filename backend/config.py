from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = PROJECT_ROOT / ".env") -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


load_dotenv()


@dataclass(frozen=True)
class Settings:
    mysql_host: str = os.getenv("MYSQL_HOST", "127.0.0.1")
    mysql_port: int = int(os.getenv("MYSQL_PORT", "3306"))
    mysql_user: str = os.getenv("MYSQL_USER", "root")
    mysql_password: str = os.getenv("MYSQL_PASSWORD", "")
    mysql_database: str = os.getenv("MYSQL_DATABASE", "Date-Project")
    template_dir: str = os.getenv(
        "TEMPLATE_DIR",
        r"D:\JMH\出口业务收汇情况表\外汇退税\数据源\模版",
    )
    export_output_dir: str = os.getenv(
        "EXPORT_OUTPUT_DIR", str(PROJECT_ROOT / "exports")
    )
    payer_name: str = os.getenv("PAYER_NAME", "Hong Kong Cammy Yeson Limited")


settings = Settings()
