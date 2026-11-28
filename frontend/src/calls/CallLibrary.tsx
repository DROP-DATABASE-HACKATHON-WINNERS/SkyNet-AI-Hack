import { ChevronLeft, ChevronRight, Headphones, LockKeyhole, Plus, Search } from 'lucide-react'
import { useMemo } from 'react'
import { Badge, Button, Card, EmptyState, Input, Select } from '../components/ui'
import { callPath, RouteLink } from '../routes'
import { callDate, timecode } from './call-data'
import type { CallRecord } from './call-data'

const pageSize = 15
const statuses = {
  ready: { label: 'Разобран', tone: 'success' },
  processing: { label: 'Анализируется', tone: 'info' },
  unavailable: { label: 'Без анализа', tone: 'neutral' },
  error: { label: 'Ошибка анализа', tone: 'error' },
} as const

export type LibraryView = { query: string; status: string; page: number }
export const initialLibraryView: LibraryView = { query: '', status: 'all', page: 1 }

export function CallLibrary({ calls, view, onViewChange, onUpload, onUnlock, onMore, loading, notice }: {
  calls: CallRecord[]; view: LibraryView; onViewChange: (view: LibraryView) => void
  onUpload?: () => void; onUnlock?: () => void; onMore?: () => void; loading: boolean; notice?: string
}) {
  const { query, status } = view
  const filtered = useMemo(() => {
    const search = query.trim().normalize().toLocaleLowerCase('ru')
    return calls.filter((call) => (status === 'all' || call.analysis.status === status)
      && `${call.title} ${call.fileName}`.normalize().toLocaleLowerCase('ru').includes(search))
  }, [calls, query, status])
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize))
  const page = Math.min(view.page, pageCount)
  const start = (page - 1) * pageSize
  const visible = filtered.slice(start, start + pageSize)

  return (
    <section className="call-library" aria-labelledby="call-library-title">
      <header className="library-head">
        <h1 id="call-library-title">Журнал звонков</h1>
        {onUpload && <Button onClick={onUpload} aria-haspopup="dialog"><Plus className="size-4" aria-hidden="true" /> Добавить запись</Button>}
        {onUnlock && <Button variant="outline" onClick={onUnlock} aria-haspopup="dialog"><LockKeyhole className="size-4" aria-hidden="true" /> Войти для загрузки</Button>}
      </header>
      {notice && <p className="text-sm text-muted" role="status">{notice}</p>}
      <Card className="library-card" aria-label="Записи звонков">
        <div className="library-toolbar">
          <div className="library-search">
            <Search aria-hidden="true" className="size-4" />
            <Input type="search" aria-label="Поиск звонков" placeholder="Название звонка или файла" value={query} onChange={(event) => onViewChange({ ...view, query: event.currentTarget.value, page: 1 })} />
          </div>
          <Select aria-label="Статус анализа" value={status} onChange={(event) => onViewChange({ ...view, status: event.currentTarget.value, page: 1 })}>
            <option value="all">Все статусы</option>
            {Object.entries(statuses).map(([key, { label }]) => <option key={key} value={key}>{label}</option>)}
          </Select>
        </div>
        {visible.length ? (
          <ul className="call-list">
            {visible.map((call) => (
              <li key={call.id}>
                <RouteLink href={callPath(call.id)} className="call-link">
                  <span className="call-link-icon"><Headphones className="size-5" aria-hidden="true" /></span>
                  <span className="min-w-0 flex-1">
                    <span className="block break-words font-bold">{call.title}</span>
                    <span className="call-link-meta">
                      <time dateTime={call.date}>{callDate.format(new Date(call.date))}</time>
                      <span aria-hidden="true">·</span><span aria-label={`Длительность ${timecode(call.duration)}`}>{timecode(call.duration)}</span>
                      {call.demo && <><span aria-hidden="true">·</span><span>Демо</span></>}
                    </span>
                  </span>
                  <Badge variant={statuses[call.analysis.status].tone}>{statuses[call.analysis.status].label}</Badge>
                  <ChevronRight className="call-link-arrow size-4" aria-hidden="true" />
                </RouteLink>
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState icon={Search} title="Звонки не найдены" description="Попробуйте изменить запрос или выбрать другой статус." />
        )}
        <footer className="library-footer">
          <span role="status" className="text-sm text-muted">{visible.length ? `${start + 1}–${start + visible.length} из ${filtered.length}` : 'Найдено: 0'}</span>
          {pageCount > 1 && (
            <nav aria-label="Страницы журнала" className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" aria-label="Предыдущая страница" disabled={page === 1} onClick={() => onViewChange({ ...view, page: page - 1 })}><ChevronLeft className="size-4" aria-hidden="true" /></Button>
              <span className="text-sm text-muted">Страница {page} из {pageCount}</span>
              <Button variant="outline" size="sm" aria-label="Следующая страница" disabled={page === pageCount} onClick={() => onViewChange({ ...view, page: page + 1 })}><ChevronRight className="size-4" aria-hidden="true" /></Button>
            </nav>
          )}
          {onMore && <Button variant="outline" size="sm" loading={loading} onClick={onMore}>Загрузить больше записей</Button>}
        </footer>
      </Card>
    </section>
  )
}
