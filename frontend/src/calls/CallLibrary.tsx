import { ArrowDownWideNarrow, ChevronLeft, ChevronRight, Folder, Headphones, Plus, Search, Users } from 'lucide-react'
import { useMemo } from 'react'
import { Badge, Button, Card, EmptyState, Input, Select } from '../components/ui'
import { callPath, RouteLink } from '../routes'
import { callDate, timecode } from './call-data'
import type { CallRecord } from './call-data'
import { ServerFolders } from './ServerFolders'

const pageSize = 15
const statuses = {
  ready: { label: 'Разобран', tone: 'success' },
  processing: { label: 'Анализируется', tone: 'info' },
  unavailable: { label: 'Без оценки', tone: 'neutral' },
  error: { label: 'Ошибка анализа', tone: 'error' },
} as const

export type LibraryView = { query: string; status: string; page: number; mode: 'all' | 'operators' }
export const initialLibraryView: LibraryView = { query: '', status: 'all', page: 1, mode: 'all' }

function analysisStatus(call: CallRecord) {
  return call.priorityScore == null ? call.analysis.status : 'ready'
}

function CallRows({ calls }: { calls: CallRecord[] }) {
  return <ul className="call-list">
    {calls.map((call) => (
      <li key={call.id}>
        <RouteLink href={callPath(call.id)} className="call-link">
          <span className="call-link-icon"><Headphones className="size-5" aria-hidden="true" /></span>
          <span className="min-w-0 flex-1">
            <span className="block break-words font-bold">{call.title}</span>
            <span className="call-link-meta">
              <span>{call.operatorName || 'Оператор не указан'}</span><span aria-hidden="true">·</span>
              <time dateTime={call.date}>{callDate.format(new Date(call.date))}</time>
              <span aria-hidden="true">·</span><span aria-label={`Длительность ${timecode(call.duration)}`}>{timecode(call.duration)}</span>
              {call.demo && <><span aria-hidden="true">·</span><span>Демо</span></>}
            </span>
          </span>
          <Badge variant={call.priorityScore == null ? statuses[call.analysis.status].tone : call.priorityScore >= 50 ? 'error' : call.priorityScore > 0 ? 'warning' : 'success'}>
            {call.priorityScore == null ? statuses[call.analysis.status].label : `Критичность ${call.priorityScore} из 100`}
          </Badge>
          <ChevronRight className="call-link-arrow size-4" aria-hidden="true" />
        </RouteLink>
      </li>
    ))}
  </ul>
}

export function CallLibrary({ calls, view, onViewChange, onUpload, onMore, onRefresh, serverFolders = false, loading, notice }: {
  calls: CallRecord[]; view: LibraryView; onViewChange: (view: LibraryView) => void
  onUpload?: () => void; onMore?: () => void; onRefresh?: () => void; serverFolders?: boolean; loading: boolean; notice?: string
}) {
  const { query, status, mode } = view
  const filtered = useMemo(() => {
    const search = query.trim().normalize().toLocaleLowerCase('ru')
    return calls.filter((call) => (status === 'all' || analysisStatus(call) === status)
      && `${call.title} ${call.fileName} ${call.operatorName ?? ''}`.normalize().toLocaleLowerCase('ru').includes(search))
      .sort((a, b) => (b.priorityScore ?? -1) - (a.priorityScore ?? -1) || b.date.localeCompare(a.date))
  }, [calls, query, status])
  const groups = useMemo(() => {
    const folders = new Map<string, { key: string; name: string; calls: CallRecord[] }>()
    for (const call of filtered) {
      const key = call.operatorId || call.operatorName || 'unassigned'
      const folder = folders.get(key)
      if (folder) folder.calls.push(call)
      else folders.set(key, { key, name: call.operatorName || 'Оператор не указан', calls: [call] })
    }
    return [...folders.values()]
  }, [filtered])
  const total = mode === 'operators' ? groups.length : filtered.length
  const pageCount = Math.max(1, Math.ceil(total / pageSize))
  const page = Math.min(view.page, pageCount)
  const start = (page - 1) * pageSize
  const end = Math.min(start + pageSize, total)

  return (
    <section className="call-library" aria-labelledby="call-library-title">
      <header className="library-head">
        <h1 id="call-library-title">Журнал звонков</h1>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled title="Импорт справочника не поддерживается локальным API"><Users className="size-4" aria-hidden="true" /> Импорт недоступен</Button>
          <Button onClick={onUpload} disabled={!onUpload} aria-haspopup="dialog"><Plus className="size-4" aria-hidden="true" /> Добавить запись</Button>
        </div>
      </header>
      {notice && <p className="text-sm text-muted" role="status">{notice}</p>}
      <Card className="library-card" aria-label="Записи звонков">
        <div className="mb-4 flex flex-wrap gap-2" role="group" aria-label="Вид журнала">
          <Button size="sm" variant={mode === 'all' ? 'primary' : 'outline'} aria-pressed={mode === 'all'} onClick={() => onViewChange({ ...view, mode: 'all', page: 1 })}>Все звонки</Button>
          <Button size="sm" variant={mode === 'operators' ? 'primary' : 'outline'} aria-pressed={mode === 'operators'} onClick={() => onViewChange({ ...view, mode: 'operators', page: 1 })}>По операторам</Button>
        </div>
        <div className="library-toolbar">
          <div className="library-search">
            <Search aria-hidden="true" className="size-4" />
            <Input type="search" disabled={mode === 'operators' && serverFolders} aria-label="Поиск звонков" placeholder="Название звонка или файла" value={query} onChange={(event) => onViewChange({ ...view, query: event.currentTarget.value, page: 1 })} />
          </div>
          <Select disabled={mode === 'operators' && serverFolders} aria-label="Статус анализа" value={status} onChange={(event) => onViewChange({ ...view, status: event.currentTarget.value, page: 1 })}>
            <option value="all">Все статусы</option>
            {Object.entries(statuses).map(([key, { label }]) => <option key={key} value={key}>{label}</option>)}
          </Select>
        </div>
        <p className="mb-3 flex items-center gap-2 text-sm text-muted">
          <ArrowDownWideNarrow aria-hidden="true" className="size-4 shrink-0" />
          {mode === 'operators' && serverFolders ? 'Серверные папки по стабильному ID оператора' : 'Известная критичность — сначала; без оценки — по дате. Поиск только по загруженным страницам. Статус «Без оценки» не отражает очередь: откройте рабочее пространство звонка.'}
        </p>
        {mode === 'operators' && serverFolders ? <ServerFolders legacyRecords={calls.filter(call => !call.demo && !call.operatorId)} /> : total ? (
          mode === 'all' ? <CallRows calls={filtered.slice(start, end)} /> : <div className="operator-folders">
            {groups.slice(start, end).map((group) => <details key={group.key} className="operator-folder">
              <summary><Folder aria-hidden="true" className="size-4 text-brand-ink" /><span>{group.name}</span><Badge>{group.calls.length}</Badge>
                {group.calls[0].priorityScore != null && <Badge variant="warning">Макс. {group.calls[0].priorityScore} из 100</Badge>}
              </summary>
              <CallRows calls={group.calls} />
            </details>)}
          </div>
        ) : (
          <EmptyState icon={Search} title="Звонки не найдены" description="Попробуйте изменить запрос или выбрать другой статус." />
        )}
        {!(mode === 'operators' && serverFolders) && <footer className="library-footer">
          <span role="status" className="text-sm text-muted">{total ? `${start + 1}–${end} из ${total}` : 'Найдено: 0'}</span>
          {pageCount > 1 && (
            <nav aria-label="Страницы журнала" className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" aria-label="Предыдущая страница" disabled={page === 1} onClick={() => onViewChange({ ...view, page: page - 1 })}><ChevronLeft className="size-4" aria-hidden="true" /></Button>
              <span className="text-sm text-muted">Страница {page} из {pageCount}</span>
              <Button variant="outline" size="sm" aria-label="Следующая страница" disabled={page === pageCount} onClick={() => onViewChange({ ...view, page: page + 1 })}><ChevronRight className="size-4" aria-hidden="true" /></Button>
            </nav>
          )}
          {onMore && <Button variant="outline" size="sm" loading={loading} onClick={onMore}>Загрузить больше записей</Button>}
          {onRefresh && <Button variant="outline" size="sm" loading={loading} onClick={onRefresh}>Обновить журнал</Button>}
        </footer>}
      </Card>
    </section>
  )
}
