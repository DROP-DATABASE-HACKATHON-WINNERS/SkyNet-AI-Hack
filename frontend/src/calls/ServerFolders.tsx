import { Folder as FolderIcon } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Badge, Button } from '../components/ui'
import { callPath, RouteLink } from '../routes'
import { getFolder, listFolders } from './workspace-api'
import type { Folder, FolderRecord } from './workspace-api'

function FolderContents({ folder }: { folder: Folder }) {
  const [records, setRecords] = useState<FolderRecord[] | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (folder.operatorId == null) return
    const controller = new AbortController()
    setError('')
    void getFolder(folder.operatorId, controller.signal).then(next => {
      if (!controller.signal.aborted) setRecords(next.records)
    }).catch(problem => { if (!controller.signal.aborted) setError(problem.message) })
    return () => controller.abort()
  }, [folder.operatorId, attempt])
  if (folder.operatorId == null) return <p className="p-3 text-sm text-muted">Старые записи без назначенного оператора. Сервер не передал ID папки для открытия полного списка; доступные записи можно найти в загруженных страницах журнала.</p>
  return <div className="p-3">
    {error ? <div className="grid gap-2"><p role="alert" className="text-error text-sm">{error}</p><Button size="sm" variant="outline" onClick={() => setAttempt(attempt + 1)}>Повторить загрузку папки</Button></div> : records ? <ul className="call-list">{records.map(record => <li key={record.id}><RouteLink href={callPath(record.id)} className="call-link">{record.title}</RouteLink></li>)}</ul> : <p role="status">Загружаем все записи папки…</p>}
    {records?.length === 0 && <p className="text-sm text-muted">Папка пуста.</p>}
  </div>
}

export function ServerFolders({ legacyRecords }: { legacyRecords: FolderRecord[] }) {
  const [folders, setFolders] = useState<Folder[]>([])
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError('')
    void listFolders(controller.signal).then(next => { if (!controller.signal.aborted) setFolders(next.folders) })
      .catch(problem => { if (!controller.signal.aborted) setError(problem.message) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [attempt])
  return <div className="grid gap-3">
    <p className="text-sm text-muted">Полный серверный каталог папок, независимо от загруженных страниц журнала. Поиск и фильтр выше относятся только к вкладке «Все звонки». Демо не входит в серверный каталог.</p>
    <Button size="sm" variant="outline" loading={loading} onClick={() => setAttempt(attempt + 1)}>Обновить папки</Button>
    {error && <p role="alert" className="text-sm text-error">{error}</p>}
    {!loading && !error && folders.length === 0 && <p role="status">На сервере папок пока нет.</p>}
    <div className="operator-folders">{folders.map((folder, index) => {
      const key = folder.operatorId ?? `unassigned-${index}`
      return <details className="operator-folder" key={key} onToggle={event => {
        const expanded = event.currentTarget.open
        setOpen(current => current[key] === expanded ? current : { ...current, [key]: expanded })
      }}>
        <summary><FolderIcon className="size-4" aria-hidden="true" /><span>{folder.operatorName || (folder.operatorId ? 'Имя не указано' : 'Без назначения · старые записи')}{folder.operatorId && <span className="text-sm text-muted"> · ID: {folder.operatorId}</span>}</span><Badge>{folder.count}</Badge></summary>
        {open[key] && <FolderContents folder={folder} />}
      </details>
    })}</div>
    {legacyRecords.length > 0 && <details className="operator-folder">
      <summary><FolderIcon className="size-4" aria-hidden="true" /><span>Без данных о назначении · загруженные записи</span><Badge>{legacyRecords.length}</Badge></summary>
      <p className="p-3 text-sm text-muted">Это не серверная папка. Журнал не всегда передаёт ID оператора: запись может также находиться в папке выше. Здесь только уже загруженные страницы; для остальных используйте «Загрузить больше записей» во вкладке «Все звонки».</p>
      <ul className="call-list">{legacyRecords.map(record => <li key={record.id}><RouteLink className="call-link" href={callPath(record.id)}>{record.title}</RouteLink></li>)}</ul>
    </details>}
  </div>
}
