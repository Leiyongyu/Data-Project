# 六类退税数据上传平台

项目处理六类数据文件，并写入六张来源表；进项发票另外维护库存批次表和FIFO扣减流水表，共八张核心业务表：

| Excel 文件 | MySQL 表 | 处理规则 |
| --- | --- | --- |
| `2025-9~12出口明细.xlsx` | `tax_refund_export_details` | 读取全部16个业务字段 |
| `2025-9~12进货明细.xlsx` | `tax_refund_purchase_details` | 读取全部17个业务字段，空白的第3列表头按“序号”处理 |
| `外汇回款汇总表(9-12).xlsx` | `foreign_exchange_receipts` | 读取前15列，忽略最后一列“结汇时间” |
| `FBA…报关资料.xlsx` + 配套PDF | `customs_declaration_items` | Excel读取商品并拆分数量/单位、单价/总价/币制；PDF只解析“中华人民共和国海关出口货物报关单”页面，补充18位报关单号和申报日期 |
| 出口日期Excel或税务系统JPG/PNG截图 | `customs_export_dates` | Excel读取“报关单号”和“出口日期”；截图使用离线OCR按表格同行匹配，按18位报关单号增量覆盖并自动回填报关资料 |
| `dzfp_…电子发票.pdf` | `purchase_invoice_items` | 提取发票号码、开票日期、销售方名称/纳税号及商品明细；商品序号按发票内出现顺序从1开始 |

全部字段均带有中文数据库注释。出口和进货明细按业务明细键增量；外汇回款以“合同协议号（Excel合同编号）+ 报关单号”为组合唯一业务键。报关资料同时上传Excel和PDF，系统会校验两份文件的合同协议号一致，再以“合同协议号”为整单增量键。报关单出口日期以18位报关单号为唯一键；无论先上传出口日期Excel还是先上传报关资料，后上传的一方都会触发自动匹配回填。进项发票按“发票号码”整单覆盖，同时把每个发票商品同步到 `purchase_invoice_inventory`；重新上传不会恢复已经扣减的库存。

## 一键重启

确保 MySQL 服务已经运行，然后双击项目根目录：

```text
restart-all.cmd
```

也可以在 PyCharm Terminal 中执行：

```powershell
.\restart-all.cmd
```

固定地址：

- 前端：`http://localhost:5174`
- 后端：`http://localhost:8000`
- API 文档：`http://localhost:8000/docs`

脚本始终使用前端 `5174` 和后端 `8000`，不会自动更换端口。如果端口被其他项目占用，脚本会停止并提示，不会误关无关程序。运行日志和 PID 保存在 `.run` 目录。

## 命令行导入

```powershell
.\.venv\Scripts\python.exe -m backend.cli init-db
.\.venv\Scripts\python.exe -m backend.cli import-export --file "D:\path\2025-9~12出口明细.xlsx"
.\.venv\Scripts\python.exe -m backend.cli import-purchase --file "D:\path\2025-9~12进货明细.xlsx"
.\.venv\Scripts\python.exe -m backend.cli import-receipts --file "D:\path\外汇回款汇总表(9-12).xlsx"
```

## 上传 API

- `POST /api/upload/tax-refund-export-details`
- `POST /api/upload/tax-refund-purchase-details`
- `POST /api/upload/foreign-exchange-receipts`
- `POST /api/upload/customs-declaration-items`：字段名为 `excel_file` 和 `pdf_file`
- `POST /api/upload/customs-declaration-items/batch`：字段名为多个 `excel_files` 和 `pdf_files`，按合同协议号自动配对
- `POST /api/upload/customs-export-dates`：字段名为 `file`，只导入报关单号和出口日期
- `POST /api/upload/customs-export-date-images`：字段名为多个 `files`，批量OCR导入JPG/PNG出口日期截图
- `POST /api/upload/purchase-invoice-items`：字段名为 `file`，上传电子发票PDF
- `POST /api/upload/purchase-invoice-items/batch`：字段名为多个 `files`，在一个事务中批量上传发票PDF并同步库存
- `GET /api/customs-declarations/options`：读取前端可选择的18位报关单号
- `POST /api/customs-declarations/convert-to-export-details`：填写报关单号、申报年月和申报批次，在同一事务中生成出口明细、FIFO进货明细及库存扣减流水
- `POST /api/export/final-package`：匹配三张表，按四个模板直接生成并覆盖最终文件目录
- `GET /api/health`

上传接口均使用 `multipart/form-data`。Excel支持 `.xlsx` / `.xlsm`，PDF支持 `.pdf`，出口日期截图支持 `.jpg` / `.jpeg` / `.png`。批量报关资料按Excel与PDF中识别出的合同协议号配对，不依赖文件排序。

## 报关单生成出口明细

报关资料首次上传时，申报年月、申报批次、序号和关联号保持为空；出口日期根据18位报关单号从 `customs_export_dates` 自动匹配。前端选择报关单号并填写申报年月和批次后，系统按每条商品项号生成出口明细：序号为商品项号补足8位，关联号为“6位申报年月 + 3位申报批次 + 8位序号”，出口货物报关单号为“18位报关单号 + 3位商品项号”。同时按“报关规格型号SKU + 单位 + 数量”执行发票库存FIFO，生成对应进货明细。计量单位和出口数量取“数量及单位”按 `/` 拆分后的第一组，总价取“单价/总价/币制”按 `/` 拆分后的第二项并要求币制为USD。代理出口货物证明号保持为空，出口日期使用报关资料中自动匹配的 `export_date`；未匹配出口日期时系统拒绝生成并提示先上传出口日期Excel或截图。

## 最终文件导出

前端点击“生成最终文件”后，系统先按原始关联号匹配进货与出口，再把21位报关单号取前18位匹配回款。系统按供货方纳税号分组并按可退税额降序分配生成批次，一个唯一纳税号对应一个子目录和三张供应商工作簿；一般申报年月从 `001、002、003…` 连续编号，只有申报年月为 `202512` 时跳过 `002`。写入模板时，申报批次和关联号第7—9位统一替换为该供应商目录编号，但数据库中的原始关联号不修改。编号目录内的单个供应商收汇表会删除临时A列“供货方纳税号”，并同步左移数据验证范围以保留下拉框；汇总目录根部的全部收汇表保留该A列供内部查看。文件直接保存到固定目录 `exports/汇总/`，不压缩为 ZIP；每次成功生成都会整体覆盖上一次结果。

出口业务收汇情况表中的“凭证总金额”取外汇回款表的“回单结汇金额（RMB）”；已匹配回款的“出口货物收汇金额”等于同一行“出口货物销售额”。销售额折合人民币金额使用月度汇率，收汇折合人民币金额使用实际汇率。

### 发票库存与FIFO扣减

- `purchase_invoice_inventory`：每张发票的每个商品行形成一个库存批次，保存发票号、开票日期、销售方、规格型号SKU、单位、原始数量、可用数量及剩余金额/税额。
- `purchase_inventory_allocations`：记录出口明细实际使用了哪些发票库存、扣减顺序、数量、金额和税额。
- 自动匹配仅处理由报关资料生成且尚无手工进货明细的出口记录；现有历史Excel进货数据不扣库存。
- 商品按“规格型号去空格转大写 + 单位”精确匹配，按开票日期、发票号、商品序号执行FIFO。第一张发票不足时继续扣第二早发票，并在 `tax_refund_purchase_details` 中生成多条同关联号进货行。
- 选择报关单生成明细时，出口明细、FIFO进货明细、扣减流水和库存余额在同一MySQL事务中提交；任何一项失败都会整体回滚。
- 同一出口商品再次生成时复用已提交的扣减流水，不会重复扣库存。最终文件生成仍会执行幂等检查，并先写临时目录后整体覆盖正式目录；数据库或文件替换失败时恢复上一版正式目录。

也可以通过命令行生成：

```powershell
.\.venv\Scripts\python.exe -m backend.cli export-final
```
