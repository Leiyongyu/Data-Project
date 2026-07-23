<script setup>
import { computed, onMounted, reactive, ref } from 'vue'

const health = ref(null)
const globalError = ref('')
const files = reactive({})
const pdfFiles = reactive({})
const loading = reactive({})
const messages = reactive({})
const exportLoading = ref(false)
const exportMessage = ref('')
const customsOptions = ref([])
const conversion = reactive({ customs_declaration_no: '', declaration_month: '', declaration_batch: '' })
const conversionLoading = ref(false)
const conversionMessage = ref('')
const conversionError = ref('')

const uploadCards = [
  {
    key: 'tax_refund_export_details',
    number: '01',
    title: '出口明细',
    fileName: '2025-9~12出口明细.xlsx',
    description: '读取 Sheet1 的16个出口申报字段',
    endpoint: '/api/upload/tax-refund-export-details',
    button: '上传出口明细',
  },
  {
    key: 'tax_refund_purchase_details',
    number: '02',
    title: '进货明细',
    fileName: '2025-9~12进货明细.xlsx',
    description: '读取 Sheet1 的17个进货申报字段',
    endpoint: '/api/upload/tax-refund-purchase-details',
    button: '上传进货明细',
  },
  {
    key: 'foreign_exchange_receipts',
    number: '03',
    title: '外汇回款',
    fileName: '外汇回款汇总表(9-12).xlsx',
    description: '读取 Sheet1 前15列，忽略“结汇时间”',
    endpoint: '/api/upload/foreign-exchange-receipts',
    button: '上传外汇回款',
  },
  {
    key: 'customs_declaration_items',
    number: '04',
    title: '报关资料',
    fileName: 'FBA…报关资料.xlsx',
    pdfFileName: 'FBA…底单+放行单+委托协议.pdf',
    description: 'Excel提取商品并拆分数量、单位、单价、总价和币制；PDF识别18位报关单号',
    endpoint: '/api/upload/customs-declaration-items/batch',
    button: '批量上传报关资料',
    requiresPdf: true,
    multiple: true,
    pdfMultiple: true,
  },
  {
    key: 'customs_export_dates',
    number: '05',
    title: '报关单出口日期',
    fileName: '出口日期截图（可多选JPG/PNG）',
    description: '离线OCR识别“报关单号”和“出口日期”，按18位报关单号增量覆盖并自动回填报关资料',
    endpoint: '/api/upload/customs-export-date-images',
    button: '批量上传出口日期',
    accept: '.jpg,.jpeg,.png',
    multiple: true,
  },
  {
    key: 'purchase_invoice_items',
    number: '06',
    title: '进项发票',
    fileName: 'dzfp_…电子发票.pdf',
    description: '提取发票与商品并同步FIFO库存；重新上传不会恢复已经扣减的库存',
    endpoint: '/api/upload/purchase-invoice-items/batch',
    button: '批量上传进项发票',
    accept: '.pdf',
    fileAction: '选择PDF',
    multiple: true,
  },
]

async function api(url, options = {}) {
  const response = await fetch(url, options)
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data.detail || `请求失败：${response.status}`)
  return data
}

async function loadHealth() {
  health.value = await api('/api/health')
}

async function loadCustomsOptions() {
  customsOptions.value = await api('/api/customs-declarations/options')
}

const canConvert = computed(() => (
  /^\d{18}$/.test(conversion.customs_declaration_no)
  && /^\d{6}$/.test(conversion.declaration_month)
  && /^\d{1,3}$/.test(conversion.declaration_batch)
))

function selectFile(card, event) {
  files[card.key] = card.multiple
    ? Array.from(event.target.files || [])
    : event.target.files?.[0] || null
  messages[card.key] = ''
}

function selectPdfFile(card, event) {
  pdfFiles[card.key] = card.pdfMultiple
    ? Array.from(event.target.files || [])
    : event.target.files?.[0] || null
  messages[card.key] = ''
}

function hasSelected(value) {
  return Array.isArray(value) ? value.length > 0 : Boolean(value)
}

function selectedLabel(value, emptyText) {
  if (Array.isArray(value)) return value.length ? `已选择 ${value.length} 个文件` : emptyText
  return value?.name || emptyText
}

async function upload(card) {
  const file = files[card.key]
  const pdfFile = pdfFiles[card.key]
  if (!hasSelected(file) || (card.requiresPdf && !hasSelected(pdfFile))) return
  loading[card.key] = true
  messages[card.key] = '正在解析并写入数据库…'
  globalError.value = ''
  try {
    const formData = new FormData()
    if (card.requiresPdf && card.multiple) {
      file.forEach(item => formData.append('excel_files', item))
      pdfFile.forEach(item => formData.append('pdf_files', item))
    } else if (card.requiresPdf) {
      formData.append('excel_file', file)
      formData.append('pdf_file', pdfFile)
    } else if (card.multiple) {
      file.forEach(item => formData.append('files', item))
    } else {
      formData.append('file', file)
    }
    const result = await api(card.endpoint, { method: 'POST', body: formData })
    const customsInfo = result.customs_declaration_no
      ? ` 报关单号 ${result.customs_declaration_no}，申报日期 ${result.declaration_date}。`
      : ''
    const invoiceInfo = result.invoice_no
      ? ` 发票号码 ${result.invoice_no}，销售方 ${result.seller_name}。`
      : ''
    const inventoryInfo = result.inventory_rows
      ? ` 同步库存 ${result.inventory_rows} 行（新增 ${result.inventory_inserted_rows}，更新 ${result.inventory_updated_rows}）。`
      : ''
    const batchInfo = result.package_count
      ? ` 共 ${result.package_count} 套报关资料。`
      : result.invoice_count
        ? ` 共 ${result.invoice_count} 张发票。`
        : result.files
          ? ` 共 ${result.files.length} 个文件。`
          : ''
    messages[card.key] = `处理完成：新增 ${Number(result.inserted_rows).toLocaleString('zh-CN')} 行，更新 ${Number(result.updated_rows).toLocaleString('zh-CN')} 行。${batchInfo}${customsInfo}${invoiceInfo}${inventoryInfo}`
    await loadHealth()
    if (['customs_declaration_items', 'customs_export_dates'].includes(card.key)) await loadCustomsOptions()
  } catch (error) {
    messages[card.key] = ''
    globalError.value = `${card.title}：${error.message}`
  } finally {
    loading[card.key] = false
  }
}

async function convertCustomsToExport() {
  if (!canConvert.value) return
  conversionLoading.value = true
  conversionMessage.value = '正在生成出口明细…'
  conversionError.value = ''
  try {
    const result = await api('/api/customs-declarations/convert-to-export-details', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(conversion),
    })
    conversion.declaration_batch = result.declaration_batch
    conversionMessage.value = `生成完成：报关单 ${result.customs_declaration_no} 共生成 ${result.processed_rows} 条出口明细及对应进货明细，新增FIFO扣减 ${result.new_inventory_allocation_rows} 条、数量 ${result.new_inventory_allocated_quantity}；申报年月 ${result.declaration_month}，批次 ${result.declaration_batch}。`
    await Promise.all([loadHealth(), loadCustomsOptions()])
  } catch (error) {
    conversionMessage.value = ''
    conversionError.value = error.message
  } finally {
    conversionLoading.value = false
  }
}

async function exportFinalPackage() {
  exportLoading.value = true
  exportMessage.value = '正在匹配三张表并生成模板文件，请稍候…'
  globalError.value = ''
  try {
    const response = await fetch('/api/export/final-package', { method: 'POST' })
    const result = await response.json().catch(() => ({}))
    if (!response.ok) {
      throw new Error(result.detail || `生成失败：${response.status}`)
    }
    const inventoryResult = result.new_inventory_allocation_rows
      ? ` 本次FIFO新增 ${result.new_inventory_allocation_rows} 条扣减，数量 ${result.new_inventory_allocated_quantity}。`
      : ' 本次没有新增库存扣减。'
    exportMessage.value = `生成完成：${result.supplier_count} 个供应商，共 ${result.generated_files} 个 Excel。${inventoryResult}目录：${result.output_dir}`
  } catch (error) {
    exportMessage.value = ''
    globalError.value = error.message
  } finally {
    exportLoading.value = false
  }
}

onMounted(() => Promise.all([loadHealth(), loadCustomsOptions()]).catch(error => { globalError.value = error.message }))
</script>

<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="brand-mark">D</div>
      <div class="brand-copy">
        <p>DATE PROJECT</p>
        <h1>退税数据上传平台</h1>
      </div>
      <div class="connection" :class="{ online: health?.ok }">
        <span></span>{{ health?.ok ? 'MySQL 已连接' : '等待数据库连接' }}
      </div>
    </header>

    <main>
      <section class="hero">
        <div>
          <p class="eyebrow">SIX DATA TYPES · EIGHT TABLES</p>
          <h2>六类退税数据统一上传</h2>
          <p class="hero-text">报关Excel/PDF、出口日期截图和进项发票均支持批量上传；出口日期按报关单号匹配，进项发票按发票号码整单覆盖并维护FIFO库存。</p>
        </div>
        <div class="database-name">
          <span>当前数据库</span>
          <strong>{{ health?.database || 'Date-Project' }}</strong>
          <small>MySQL {{ health?.mysql_version || '—' }}</small>
        </div>
      </section>

      <section class="stats-grid">
        <article v-for="card in uploadCards" :key="card.key" class="stat-card">
          <span>{{ card.title }}记录</span>
          <strong>{{ Number(health?.counts?.[card.key] || 0).toLocaleString('zh-CN') }}</strong>
          <small>{{ card.key }}</small>
        </article>
        <article class="stat-card inventory-stat">
          <span>发票库存批次</span>
          <strong>{{ Number(health?.counts?.purchase_invoice_inventory || 0).toLocaleString('zh-CN') }}</strong>
          <small>purchase_invoice_inventory</small>
        </article>
        <article class="stat-card inventory-stat">
          <span>FIFO扣减流水</span>
          <strong>{{ Number(health?.counts?.purchase_inventory_allocations || 0).toLocaleString('zh-CN') }}</strong>
          <small>purchase_inventory_allocations</small>
        </article>
      </section>

      <section class="export-bar">
        <div>
          <p class="eyebrow">FINAL OUTPUT</p>
          <h2>生成最终申报与收汇文件</h2>
          <p>每个唯一供货方纳税号生成一个批次目录和进货、出口、收汇文件；仅申报年月202512的批次编号跳过002。</p>
        </div>
        <div class="export-actions">
          <button class="export-button" :disabled="exportLoading || !health?.ok" @click="exportFinalPackage">
            <span v-if="exportLoading" class="spinner"></span>{{ exportLoading ? '正在生成' : '生成最终文件' }}
          </button>
          <p v-if="exportMessage" class="success-message">{{ exportMessage }}</p>
        </div>
      </section>

      <section class="upload-panel">
        <div class="section-heading">
          <div>
            <p class="eyebrow">UPLOAD CENTER</p>
            <h2>文件上传</h2>
          </div>
          <p>支持 .xlsx / .xlsm / .pdf / .jpg / .png，报关资料、截图和发票可批量选择</p>
        </div>

        <div class="upload-grid">
          <article v-for="card in uploadCards" :key="card.key" class="upload-card">
            <div class="card-topline">
              <span class="card-number">{{ card.number }}</span>
              <span class="table-chip">{{ card.key }}</span>
            </div>
            <h3>{{ card.title }}</h3>
            <p class="expected-file">{{ card.fileName }}</p>
            <p v-if="card.requiresPdf" class="expected-file secondary-file">{{ card.pdfFileName }}</p>
            <p class="card-description">{{ card.description }}</p>

            <label class="file-picker">
              <input type="file" :accept="card.accept || '.xlsx,.xlsm'" :multiple="card.multiple" :disabled="loading[card.key]" @change="selectFile(card, $event)" />
              <span class="file-action">{{ card.fileAction || '选择文件' }}</span>
              <span class="selected-file">{{ selectedLabel(files[card.key], '尚未选择文件') }}</span>
            </label>

            <label v-if="card.requiresPdf" class="file-picker pdf-picker">
              <input type="file" accept=".pdf" :multiple="card.pdfMultiple" :disabled="loading[card.key]" @change="selectPdfFile(card, $event)" />
              <span class="file-action">选择PDF</span>
              <span class="selected-file">{{ selectedLabel(pdfFiles[card.key], '尚未选择配套PDF') }}</span>
            </label>

            <button class="upload-button" :disabled="loading[card.key] || !hasSelected(files[card.key]) || (card.requiresPdf && !hasSelected(pdfFiles[card.key]))" @click="upload(card)">
              <span v-if="loading[card.key]" class="spinner"></span>
              {{ loading[card.key] ? '上传中' : card.button }}
            </button>
            <p v-if="messages[card.key]" class="success-message">{{ messages[card.key] }}</p>
          </article>
        </div>
        <p v-if="globalError" class="error-message">{{ globalError }}</p>
      </section>

      <section class="conversion-panel">
        <div class="conversion-copy">
          <p class="eyebrow">CUSTOMS TO EXPORT</p>
          <h2>报关单生成出口明细</h2>
          <p>选择18位报关单号并填写申报年月、批次。系统生成出口明细，并按报关SKU、单位和数量从最早有库存的发票开始生成进货明细与FIFO扣减流水。</p>
        </div>
        <div class="conversion-form">
          <label class="form-field declaration-select">
            <span>报关单号</span>
            <select v-model="conversion.customs_declaration_no" :disabled="conversionLoading">
              <option value="">请选择已上传的报关单</option>
              <option v-for="option in customsOptions" :key="option.customs_declaration_no" :value="option.customs_declaration_no">
                {{ option.customs_declaration_no }} · {{ option.contract_no }} · {{ option.item_count }}项 · {{ option.export_date ? `出口${option.export_date}` : '未匹配出口日期' }}{{ option.converted ? ` · 已生成${option.declaration_month}/${option.declaration_batch}` : '' }}
              </option>
            </select>
          </label>
          <label class="form-field">
            <span>申报年月</span>
            <input v-model.trim="conversion.declaration_month" inputmode="numeric" maxlength="6" placeholder="例如 202601" :disabled="conversionLoading" />
          </label>
          <label class="form-field">
            <span>申报批次</span>
            <input v-model.trim="conversion.declaration_batch" inputmode="numeric" maxlength="3" placeholder="例如 001" :disabled="conversionLoading" />
          </label>
          <button class="convert-button" :disabled="conversionLoading || !canConvert" @click="convertCustomsToExport">
            <span v-if="conversionLoading" class="spinner"></span>{{ conversionLoading ? '正在生成' : '生成出口明细' }}
          </button>
        </div>
        <p v-if="conversionMessage" class="success-message conversion-message">{{ conversionMessage }}</p>
        <p v-if="conversionError" class="error-message conversion-message">{{ conversionError }}</p>
      </section>
    </main>
  </div>
</template>
