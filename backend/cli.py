from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend.config import settings
from backend.database import init_database
from backend.exporter import generate_final_package
from backend.importer import import_excel_workbook


COMMAND_KINDS = {
    "import-export": "export",
    "import-purchase": "purchase",
    "import-receipts": "receipt",
}


def main() -> None:
    parser = argparse.ArgumentParser(description="三类退税Excel数据库工具")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init-db", help="创建三张业务表")
    subparsers.add_parser("export-final", help="生成并打包最终模板文件")
    for command, label in (
        ("import-export", "出口明细"),
        ("import-purchase", "进货明细"),
        ("import-receipts", "外汇回款"),
    ):
        command_parser = subparsers.add_parser(command, help=f"导入{label}Excel")
        command_parser.add_argument("--file", required=True)
    args = parser.parse_args()

    if args.command == "init-db":
        init_database()
        print(f"数据库 {settings.mysql_database} 的三张业务表初始化完成")
        return
    if args.command == "export-final":
        result = generate_final_package()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    path = Path(args.file)
    result = import_excel_workbook(path.read_bytes(), path.name, COMMAND_KINDS[args.command])
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
