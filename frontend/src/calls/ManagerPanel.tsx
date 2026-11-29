import { Save } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Card, Input, Textarea } from '../components/ui'
import { timecode } from './call-data'
import type { Review } from './review-api'

export function ManagerPanel({ review, onChange, onJump }: {
  review: Review; onChange: (review: Review) => void; onJump: (at: number) => void
}) {
  const [draft, setDraft] = useState({ summary: review.summary, body: review.body })
  const [saved, setSaved] = useState(false)
  return <Card className="call-section" aria-labelledby="manager-panel-title">
    <div className="section-title"><h2 id="manager-panel-title">Разбор и обратная связь</h2><Badge variant="info">Синтетическое демо</Badge></div>
    <p className="text-sm text-muted">Все правки локальны до перезагрузки страницы. Исходная аудиозапись не изменяется. Данные не отправляются на сервер или сотруднику.</p>
    <ul className="findings">{review.findings.map(item => <li className="rounded-xl border border-line p-3 space-y-2" key={item.id}>
      <div className="flex flex-wrap gap-2"><strong>{item.title}</strong><button className="time-chip" onClick={() => onJump(item.at)}>{timecode(item.at)} · Основание</button></div>
      <p className="text-sm text-muted">{item.detail}</p>
      <label className="grid gap-2 text-sm">Рекомендация (локальное редактирование)
        <Input value={item.improvement} onChange={event => onChange({ ...review, findings: review.findings.map(finding => finding.id === item.id ? { ...finding, improvement: event.target.value } : finding) })} />
      </label>
      <Button size="sm" variant="outline" onClick={() => onChange({ ...review, findings: review.findings.filter(finding => finding.id !== item.id), dismissedFindings: [...review.dismissedFindings, item] })}>Снять замечание</Button>
    </li>)}</ul>
    <form className="grid gap-3" onSubmit={event => { event.preventDefault(); onChange({ ...review, ...draft }); setSaved(true) }}>
      <label className="grid gap-2 text-sm font-semibold">Б6 · Краткий конспект
        <Textarea rows={3} value={draft.summary} onChange={event => { setSaved(false); setDraft({ ...draft, summary: event.target.value }) }} />
      </label>
      <label className="grid gap-2 text-sm font-semibold">Комментарий руководителя (не Б7)
        <Textarea rows={5} value={draft.body} onChange={event => { setSaved(false); setDraft({ ...draft, body: event.target.value }) }} />
      </label>
      <p className="text-sm text-muted">Б7 · Обучающая обратная связь сотруднику — в разработке. Почтовый сервис недоступен.</p>
      <Button type="submit" variant="outline"><Save className="size-4" aria-hidden="true" /> Сохранить локально</Button>
      {saved && <p role="status" className="text-sm text-success">Правки сохранены только в этом демо до перезагрузки.</p>}
    </form>
  </Card>
}
