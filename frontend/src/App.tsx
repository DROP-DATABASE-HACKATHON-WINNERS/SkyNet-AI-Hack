import { ArrowUpRight, Bot, ChartNoAxesColumnIncreasing, Code2, Layers3, RefreshCw, Terminal } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Toaster, toast } from 'sonner'
import { Badge, Button, Drawer, Modal, TabPanel, Tabs, useTabIds } from './components/ui'
import { BatchPanel, InferencePanel, ModelPanel, RunOutput, SessionMetrics } from './StudioPanels'
import { countRun, fetchHealth, predict, readTextFile } from './studio-api'
import type { Health, Run, SessionStats } from './studio-api'

const sections = [
  { value: 'inference', title: 'Инференс / Демо', short: 'Инференс', icon: Terminal },
  { value: 'batch', title: 'Пакетная загрузка / Таблица', short: 'Пакет', icon: Layers3 },
  { value: 'model', title: 'О модели / Метрики', short: 'Метрики', icon: ChartNoAxesColumnIncreasing },
] as const

type StudioTab = typeof sections[number]['value']

const tabs = sections.map(({ value, title, short, icon: Icon }) => ({
  value,
  ariaLabel: title,
  label: (
    <>
      <Icon aria-hidden="true" className="size-4" />
      <span className="sm:hidden">{short}</span>
      <span className="hidden sm:inline">{title}</span>
    </>
  ),
}))

function StudioHero({ tab, onContract }: { tab: StudioTab; onContract: () => void }) {
  const copy = {
    inference: ['Инференс модели', 'Проверьте ответ модели на одном примере.'],
    batch: ['Пакетный инференс', 'Обработайте текстовые файлы и сравните результаты в таблице.'],
    model: ['Модель и метрики', 'Следите за ответами API и временем обработки в текущей сессии.'],
  }[tab]

  return (
    <section className="studio-hero relative isolate overflow-hidden rounded-2xl px-6 py-7 text-white shadow-card sm:px-8 sm:py-9" aria-labelledby="page-title">
      <div aria-hidden="true" className="pointer-events-none absolute -end-20 -top-39 hidden size-104 rounded-full border border-gold/30 sm:block">
        <div className="absolute inset-8 rounded-full border border-gold/25" />
        <div className="absolute inset-16 rounded-full border border-gold/20" />
      </div>
      <div className="relative z-10 flex flex-wrap items-end justify-between gap-5">
        <div className="space-y-2">
          <h1 id="page-title" className="font-display text-4xl leading-tight font-bold tracking-tight sm:text-5xl">{copy[0]}</h1>
          <p className="max-w-md text-sm leading-relaxed text-white/85 sm:text-base">{copy[1]}</p>
        </div>
        <Button
          variant="outline"
          onClick={onContract}
          className="border-gold/35 bg-wine-deep/80 text-white enabled:hover:border-gold enabled:hover:bg-wine-deep"
        >
          <Code2 aria-hidden="true" className="size-4 text-gold" /> Контракт API
        </Button>
      </div>
    </section>
  )
}

export default function App() {
  const ids = useTabIds()
  const [tab, setTab] = useState<StudioTab>('inference')
  const [health, setHealth] = useState<Health | null>(null)
  const [checking, setChecking] = useState(true)
  const [text, setText] = useState('Привет, DD Studio!')
  const [files, setFiles] = useState<File[]>([])
  const [batchFiles, setBatchFiles] = useState<File[]>([])
  const [importing, setImporting] = useState(false)
  const [singlePending, setSinglePending] = useState(false)
  const [batchPending, setBatchPending] = useState(false)
  const [result, setResult] = useState<Run | null>(null)
  const [batchRows, setBatchRows] = useState<Run[]>([])
  const [stats, setStats] = useState<SessionStats>({ requests: 0, successes: 0, totalSuccessMs: 0 })
  const [details, setDetails] = useState<Run | null>(null)
  const [contractOpen, setContractOpen] = useState(false)

  const checkHealth = useCallback(async () => {
    setChecking(true)
    try {
      setHealth(await fetchHealth())
    } catch {
      setHealth(null)
    } finally {
      setChecking(false)
    }
  }, [])

  useEffect(() => { void checkHealth() }, [checkHealth])

  async function importText() {
    const file = files[0]
    if (!file || importing) return
    setImporting(true)
    try {
      setText(await readTextFile(file))
      toast.success('Текст из файла добавлен')
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Не удалось прочитать файл.')
    } finally {
      setImporting(false)
    }
  }

  async function runSingle(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (singlePending || importing) return
    setSinglePending(true)
    setResult(null)
    try {
      const run = await predict('Текстовый запрос', 'single', () => text)
      setResult(run)
      setStats((current) => countRun(current, run))
      if (run.status === 'success') toast.success('Ответ получен')
      else toast.error(run.message)
    } finally {
      setSinglePending(false)
    }
  }

  async function runBatch() {
    if (batchPending || !batchFiles.length) return
    setBatchPending(true)
    setBatchRows([])
    let failures = 0
    try {
      for (const file of batchFiles) {
        const run = await predict(file.name, 'batch', () => readTextFile(file))
        if (run.status === 'error') failures++
        setBatchRows((current) => [...current, run])
        setStats((current) => countRun(current, run))
      }
      if (failures) toast.warning(`Пакет завершён. Ошибок: ${failures} из ${batchFiles.length}.`)
      else toast.success(`Пакет обработан. Файлов: ${batchFiles.length}.`)
    } finally {
      setBatchPending(false)
    }
  }

  function rejectFile(message: string) {
    toast.error(message)
  }

  return (
    <>
      <header className="border-b border-line bg-surface">
        <div className="mx-auto max-w-6xl px-4 sm:px-6 lg:px-8">
          <div className="flex flex-wrap items-center justify-between gap-x-5 gap-y-3 border-b border-line/75 py-3.5 sm:py-4">
            <div className="flex items-center gap-3">
              <span aria-hidden="true" className="grid size-11 shrink-0 place-items-center rounded-xl bg-wine-deep font-display text-xl font-bold tracking-[-.1em] text-gold shadow-card">
                <span className="pe-0.5">DD</span>
              </span>
              <div>
                <p className="font-display text-xl leading-tight font-bold">DD Studio</p>
                <p className="mt-0.5 text-xs text-muted">Рабочее пространство для ML-демо</p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div role="status" className="flex flex-wrap items-center gap-2">
                <Badge variant={checking ? 'info' : health ? 'success' : 'error'}>
                  <span aria-hidden="true" className="size-1.5 rounded-full bg-current" />
                  {checking ? 'Проверяем API' : health ? 'API работает' : 'API недоступно'}
                </Badge>
                <Badge variant={!checking && health?.bot_enabled ? 'success' : 'neutral'}>
                  <Bot aria-hidden="true" className="size-3.5" />
                  {checking || !health ? 'Telegram: неизвестно' : health.bot_enabled ? 'Telegram включён' : 'Telegram выключен'}
                </Badge>
              </div>
              <Button size="sm" variant="ghost" className="w-9 px-0" aria-label="Обновить состояние сервисов" disabled={checking} onClick={() => void checkHealth()}>
                <RefreshCw aria-hidden="true" className="size-4" />
              </Button>
            </div>
          </div>
          <Tabs items={tabs} value={tab} onChange={setTab} ids={ids} label="Разделы DD Studio" className="max-sm:justify-between max-sm:gap-1" />
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-5 px-4 py-5 sm:px-6 sm:py-7 lg:px-8">
        <StudioHero tab={tab} onContract={() => setContractOpen(true)} />
        <TabPanel ids={ids} value="inference" active={tab === 'inference'}>
          <div className="space-y-5">
            <InferencePanel
              text={text} onTextChange={setText} files={files} onFilesChange={setFiles}
              onRejectFile={rejectFile} onReadFile={() => void importText()} importing={importing}
              pending={singlePending} result={result} onSubmit={runSingle}
            />
            <SessionMetrics stats={stats} />
          </div>
        </TabPanel>
        <TabPanel ids={ids} value="batch" active={tab === 'batch'}>
          <BatchPanel
            files={batchFiles} onFilesChange={setBatchFiles} onRejectFile={rejectFile}
            rows={batchRows} pending={batchPending} onRun={() => void runBatch()} onDetails={setDetails}
          />
        </TabPanel>
        <TabPanel ids={ids} value="model" active={tab === 'model'}>
          <ModelPanel stats={stats} />
        </TabPanel>
      </main>

      <Modal open={details !== null} onClose={() => setDetails(null)} title={details?.name ?? 'Результат'}>
        {details && <RunOutput run={details} />}
      </Modal>
      <Drawer open={contractOpen} onClose={() => setContractOpen(false)} title="Контракт API">
        <div className="space-y-4">
          <section className="space-y-2 rounded-xl border border-line bg-inset p-4">
            <h3 className="font-mono text-sm font-semibold text-wine">GET /health</h3>
            <p className="text-sm leading-relaxed text-muted">Возвращает состояние сервиса и Telegram-бота.</p>
            <pre className="text-xs wrap-anywhere whitespace-pre-wrap">{'{ "status": "ok", "bot_enabled": false }'}</pre>
          </section>
          <section className="space-y-2 rounded-xl border border-line bg-inset p-4">
            <h3 className="font-mono text-sm font-semibold text-wine">POST /api/predict</h3>
            <p className="text-sm leading-relaxed text-muted">Принимает JSON с полем <code>text</code>, возвращает поле <code>result</code>.</p>
            <pre className="text-xs wrap-anywhere whitespace-pre-wrap">{'{ "text": "Привет, DD Studio!" }'}</pre>
          </section>
          <a href="/docs" className="inline-flex items-center gap-1 rounded-xs text-sm font-semibold text-wine underline-offset-4 hover:underline">
            Открыть OpenAPI <ArrowUpRight aria-hidden="true" className="size-4" />
          </a>
        </div>
      </Drawer>
      <Toaster
        position="bottom-right" richColors closeButton
        containerAriaLabel="Уведомления DD Studio"
        toastOptions={{ className: 'font-sans', closeButtonAriaLabel: 'Закрыть уведомление' }}
      />
    </>
  )
}
