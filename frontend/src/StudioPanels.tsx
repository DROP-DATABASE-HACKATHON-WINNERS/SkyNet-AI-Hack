import { Activity, ArrowRight, Braces, CheckCircle2, Clock3, Download, FileText, ListChecks, ScanLine, WandSparkles } from 'lucide-react'
import { useState } from 'react'
import type { FormEvent } from 'react'
import {
  Badge, Button, Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle,
  DataTable, FileDropzone, Input, MetricCard, Select, Skeleton, Textarea,
} from './components/ui'
import type { DataColumn } from './components/ui'
import { formatDuration, isTextFile, TEXT_LIMIT, TEXT_TYPES } from './studio-api'
import type { Run, SessionStats } from './studio-api'

export function RunOutput({ run }: { run: Run }) {
  if (run.status === 'error') {
    return <p role="alert" className="rounded-xl bg-error-soft p-4 text-sm leading-relaxed wrap-anywhere text-error">{run.message}</p>
  }
  return (
    <pre className="max-h-80 overflow-auto rounded-xl border border-line bg-inset p-4 font-mono text-xs leading-relaxed wrap-anywhere whitespace-pre-wrap">
      {JSON.stringify({ result: run.result }, null, 2)}
    </pre>
  )
}

export function InferencePanel({
  text, onTextChange, files, onFilesChange, onRejectFile, onReadFile, importing, onSubmit, pending, result,
}: {
  text: string
  onTextChange: (value: string) => void
  files: File[]
  onFilesChange: (files: File[]) => void
  onRejectFile: (message: string) => void
  onReadFile: () => void
  importing: boolean
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
  pending: boolean
  result: Run | null
}) {
  const length = Array.from(text).length
  const valid = Boolean(text.trim()) && Array.from(text.trim()).length <= TEXT_LIMIT

  return (
    <div className="grid gap-5 lg:grid-cols-[1.07fr_1fr]">
      <Card aria-labelledby="input-title">
        <CardHeader>
          <CardTitle id="input-title">Входные данные</CardTitle>
          <CardDescription>Введите текст или добавьте файл для предпросмотра.</CardDescription>
        </CardHeader>
        <form onSubmit={onSubmit}>
          <CardContent className="space-y-4">
            <FileDropzone
              files={files} onFilesChange={onFilesChange} onReject={onRejectFile}
              accept={`image/*,audio/*,video/*,.pdf,${TEXT_TYPES}`}
              hint="Изображения, аудио, видео, PDF и текст · до 10 МБ"
              disabled={importing || pending}
            />
            {files[0] && isTextFile(files[0]) && (
              <Button variant="secondary" size="sm" loading={importing} disabled={pending} onClick={onReadFile}>
                <FileText aria-hidden="true" className="size-4" /> Вставить текст из файла
              </Button>
            )}
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-3">
                <label htmlFor="inference-text" className="text-sm font-semibold">Текст запроса</label>
                <span id="text-count" className="text-xs text-muted tabular-nums">{length} / {TEXT_LIMIT}</span>
              </div>
              <Textarea
                id="inference-text" aria-describedby="text-count" aria-invalid={Boolean(text.trim()) && !valid}
                rows={3} value={text} disabled={importing} onChange={(event) => onTextChange(event.currentTarget.value)}
                placeholder="Введите пример для модели"
              />
            </div>
          </CardContent>
          <CardFooter className="justify-between">
            <Button type="submit" loading={pending} disabled={!valid || importing}>
              {!pending && <WandSparkles aria-hidden="true" className="size-4" />}
              {pending ? 'Выполняем запрос…' : 'Запустить инференс'}
            </Button>
            <code className="text-xs text-muted">POST /api/predict</code>
          </CardFooter>
        </form>
      </Card>
      <Card className="flex flex-col" aria-labelledby="output-title">
        <CardHeader className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <CardTitle id="output-title">Ответ модели</CardTitle>
            <CardDescription>Результат последнего запроса.</CardDescription>
          </div>
          <Badge variant={result?.status ?? 'neutral'}>{result ? (result.status === 'success' ? 'Готово' : 'Ошибка') : 'JSON'}</Badge>
        </CardHeader>
        <CardContent className="flex flex-1 flex-col" aria-live="polite" aria-busy={pending}>
          {pending ? (
            <div className="space-y-3 rounded-xl border border-line bg-inset p-4">
              <span className="sr-only" role="status">Ожидаем ответ API</span>
              <Skeleton className="h-4 w-2/3" />
              <Skeleton className="h-4 w-1/2" />
              <Skeleton className="h-4 w-4/5" />
            </div>
          ) : result ? (
            <RunOutput run={result} />
          ) : (
            <div className="grid min-h-48 flex-1 place-items-center rounded-xl border border-dashed border-line bg-inset p-5 text-center">
              <div>
                <span className="mx-auto grid size-11 place-items-center rounded-xl border border-line bg-surface text-wine">
                  <Braces aria-hidden="true" className="size-5" />
                </span>
                <p className="mt-3 text-sm font-semibold">Пока без результата</p>
                <p className="mt-1 text-xs text-muted">Запустите инференс, чтобы увидеть ответ API.</p>
              </div>
            </div>
          )}
        </CardContent>
        {result && !pending && (
          <CardFooter className="text-xs text-muted">
            <Clock3 aria-hidden="true" className="size-4" /> {formatDuration(result.duration)}
          </CardFooter>
        )}
      </Card>
    </div>
  )
}

export function BatchPanel({
  files, onFilesChange, onRejectFile, rows, pending, onRun, onDetails,
}: {
  files: File[]
  onFilesChange: (files: File[]) => void
  onRejectFile: (message: string) => void
  rows: Run[]
  pending: boolean
  onRun: () => void
  onDetails: (run: Run) => void
}) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const visible = rows.filter((row) => (
    row.name.toLowerCase().includes(query.trim().toLowerCase()) && (filter === 'all' || filter === row.status)
  ))
  const columns: DataColumn<Run>[] = [
    { id: 'name', label: 'Файл', cell: (row) => <span className="font-semibold wrap-anywhere">{row.name}</span> },
    {
      id: 'status', label: 'Статус', cell: (row) => (
        <Badge variant={row.status}>{row.status === 'success' ? 'Готово' : 'Ошибка'}</Badge>
      ),
    },
    { id: 'latency', label: 'Время', className: 'whitespace-nowrap', cell: (row) => formatDuration(row.duration) },
    {
      id: 'result', label: 'Результат', cell: (row) => (
        <Button size="sm" variant="ghost" onClick={() => onDetails(row)} aria-label={`Открыть результат ${row.name}`}>
          Открыть <ArrowRight aria-hidden="true" className="size-3.5" />
        </Button>
      ),
    },
  ]

  function download() {
    const blob = new Blob([JSON.stringify(visible, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'dd-studio-results.json'
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  return (
    <div className="grid gap-5 lg:grid-cols-[.8fr_1.5fr]">
      <Card aria-labelledby="batch-input-title">
        <CardHeader>
          <CardTitle id="batch-input-title">Пакетная загрузка</CardTitle>
          <CardDescription>Каждый файл отправляется в API отдельным текстовым запросом.</CardDescription>
        </CardHeader>
        <CardContent>
          <FileDropzone
            files={files} onFilesChange={onFilesChange} onReject={onRejectFile}
            multiple maxFiles={12} maxBytes={1024 ** 2} accept={TEXT_TYPES} disabled={pending}
            label="Выберите файлы" hint="До 12 текстовых файлов. Каждый до 1 МБ и 4000 символов."
          />
        </CardContent>
        <CardFooter>
          <Button loading={pending} disabled={!files.length} onClick={onRun}>
            {!pending && <ScanLine aria-hidden="true" className="size-4" />}
            {pending ? 'Обрабатываем файлы…' : 'Обработать пакет'}
          </Button>
          <span className="text-xs text-muted">Выбрано {files.length}</span>
        </CardFooter>
      </Card>
      <Card aria-labelledby="batch-output-title">
        <CardHeader>
          <CardTitle id="batch-output-title">Результаты пакета</CardTitle>
          <CardDescription>Откройте строку, чтобы посмотреть ответ или ошибку.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-[1fr_10rem]">
            <Input aria-label="Поиск по имени файла" placeholder="Поиск по имени" value={query} onChange={(event) => setQuery(event.currentTarget.value)} />
            <Select aria-label="Фильтр по статусу" value={filter} onChange={(event) => setFilter(event.currentTarget.value)}>
              <option value="all">Все статусы</option>
              <option value="success">Готово</option>
              <option value="error">Ошибка</option>
            </Select>
          </div>
          <DataTable
            columns={columns} rows={visible} rowKey={(row) => row.id} label="Результаты пакетного инференса"
            emptyMessage={pending ? 'Ожидаем результаты…' : rows.length ? 'Файлы по фильтру не найдены.' : 'Запустите обработку, чтобы увидеть результаты.'}
          />
        </CardContent>
        <CardFooter className="justify-between">
          <span role="status" className="text-xs text-muted">Показано {visible.length} из {rows.length}</span>
          <Button variant="outline" size="sm" disabled={!visible.length} onClick={download}>
            <Download aria-hidden="true" className="size-4" /> Скачать JSON
          </Button>
        </CardFooter>
      </Card>
    </div>
  )
}

export function SessionMetrics({ stats }: { stats: SessionStats }) {
  const { requests, successes, totalSuccessMs } = stats
  return (
    <div className="grid gap-3 sm:grid-cols-3">
      <MetricCard label="Запросы к API" value={requests} detail="За текущую сессию" icon={ListChecks} />
      <MetricCard label="Успешные ответы" value={requests ? `${Math.round(successes / requests * 100)}%` : '—'} detail="Доля от всех запросов" icon={CheckCircle2} />
      <MetricCard label="Среднее время" value={formatDuration(successes ? totalSuccessMs / successes : null)} detail="По успешным ответам" icon={Activity} />
    </div>
  )
}

export function ModelPanel({ stats }: { stats: SessionStats }) {
  return (
    <div className="space-y-5">
      <SessionMetrics stats={stats} />
      <Card aria-labelledby="model-title">
        <CardHeader>
          <CardTitle id="model-title">Стартовый движок</CardTitle>
          <CardDescription>Текстовый эндпоинт возвращает входной текст. Подключите модель в core/engine.py.</CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-4 rounded-xl border border-line bg-inset p-4 text-sm sm:grid-cols-2">
            <div><dt className="text-muted">Контракт запроса</dt><dd className="mt-1 font-mono">POST /api/predict</dd></div>
            <div><dt className="text-muted">Вход</dt><dd className="mt-1">Текст до {TEXT_LIMIT} символов</dd></div>
          </dl>
        </CardContent>
      </Card>
    </div>
  )
}
