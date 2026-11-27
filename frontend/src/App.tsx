import { Bot, ChartNoAxesColumnIncreasing, Code2, Layers3, RefreshCw, Terminal, Waypoints } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { Toaster, toast } from 'sonner'
import { Badge, Button, CodeBlock, Container, Drawer, Hero, Masthead, Modal, TabPanel, Tabs, useTabIds } from './components/ui'
import { BatchPanel, InferencePanel, ModelPanel, RunOutput, SessionMetrics } from './StudioPanels'
import { countRun, fetchHealth, predict, readTextFile } from './studio-api'
import type { Health, Run, SessionStats } from './studio-api'

const sections = [
  { value: 'inference', title: 'Инференс', short: 'Инференс', icon: Terminal },
  { value: 'batch', title: 'Пакетная загрузка', short: 'Пакет', icon: Layers3 },
  { value: 'model', title: 'Модель и метрики', short: 'Метрики', icon: ChartNoAxesColumnIncreasing },
] as const

type StudioTab = typeof sections[number]['value']

const tabs = sections.map(({ value, title, short, icon: Icon }) => ({
  value,
  ariaLabel: title,
  label: (
    <>
      <Icon aria-hidden="true" className="hidden size-4 min-[380px]:block" />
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
    <Hero
      label="Хакатон AI-агентов" title={copy[0]} description={copy[1]}
      actions={(
        <Button variant="on-dark" onClick={onContract}>
          <Code2 aria-hidden="true" className="size-4 text-brand-hover" /> Контракт API
        </Button>
      )}
    />
  )
}

export default function App() {
  const ids = useTabIds()
  const [tab, setTab] = useState<StudioTab>('inference')
  const [health, setHealth] = useState<Health | null>(null)
  const [checking, setChecking] = useState(true)
  const [text, setText] = useState('Привет, SkyNet!')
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
      <Masthead brand={(
        <div className="flex items-center gap-3">
          <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-brand text-graphite-deep">
            <Waypoints aria-hidden="true" className="size-5" />
          </span>
          <p className="font-display text-xl leading-tight font-extrabold tracking-tight">SkyNet <span className="text-brand-hover">Demo</span></p>
        </div>
      )}>
        <div className="grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-2 sm:w-auto">
          <div role="status" className="flex flex-wrap items-center gap-2">
            <Badge variant={checking ? 'info' : health ? 'success' : 'error'}>
              <span aria-hidden="true" className="size-1.5 rounded-full bg-current" />
              {checking ? 'Проверяем API' : health ? 'API работает' : 'API недоступно'}
            </Badge>
            <Badge variant={!checking && health?.bot_enabled ? 'success' : 'on-dark'}>
              <Bot aria-hidden="true" className="size-3.5" />
              {checking || !health ? 'Telegram: неизвестно' : health.bot_enabled ? 'Telegram включён' : 'Telegram выключен'}
            </Badge>
          </div>
          <Button size="sm" variant="on-dark" className="size-10 px-0!" aria-label="Обновить состояние сервисов" disabled={checking} onClick={() => void checkHealth()}>
            <RefreshCw aria-hidden="true" className="size-4" />
          </Button>
        </div>
      </Masthead>

      <main>
        <StudioHero tab={tab} onContract={() => setContractOpen(true)} />
        <div className="border-b border-line bg-surface">
          <Container>
            <Tabs items={tabs} value={tab} onChange={setTab} ids={ids} label="Разделы SkyNet Demo" />
          </Container>
        </div>
        <Container className="py-5 sm:py-7">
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
        </Container>
      </main>

      <Modal open={details !== null} onClose={() => setDetails(null)} title={details?.name ?? 'Результат'}>
        {details && <RunOutput run={details} />}
      </Modal>
      <Drawer open={contractOpen} onClose={() => setContractOpen(false)} title="Контракт API">
        <div className="space-y-4">
          <section className="space-y-2">
            <h3 className="font-mono text-sm font-semibold text-brand-ink">GET /health</h3>
            <p className="text-sm leading-relaxed text-muted">Возвращает состояние сервиса и Telegram-бота.</p>
            <CodeBlock>{'{ "status": "ok", "bot_enabled": false }'}</CodeBlock>
          </section>
          <section className="space-y-2">
            <h3 className="font-mono text-sm font-semibold text-brand-ink">POST /api/predict</h3>
            <p className="text-sm leading-relaxed text-muted">Принимает JSON с полем <code>text</code>, возвращает поле <code>result</code>.</p>
            <CodeBlock>{'{ "text": "Привет, SkyNet!" }'}</CodeBlock>
          </section>
          <a href="/docs" className="inline-flex items-center rounded-xs text-sm font-semibold text-brand-ink underline-offset-4 hover:underline">
            Открыть OpenAPI
          </a>
        </div>
      </Drawer>
      <Toaster
        position="bottom-right" richColors closeButton
        containerAriaLabel="Уведомления SkyNet Demo"
        toastOptions={{ className: 'font-sans', closeButtonAriaLabel: 'Закрыть уведомление' }}
      />
    </>
  )
}
