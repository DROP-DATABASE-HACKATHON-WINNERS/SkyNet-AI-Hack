import { MessageSquare, Save, Sparkles } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Card, Textarea } from '../components/ui'
import type { Review } from './review-api'
import { timecode } from './call-data'

export function ManagerPanel({ review, onSummary, onJump, onFeedback }: {
  review: Review; onSummary: (summary: string) => void; onJump: (at: number) => void; onFeedback: () => void
}) {
  const [summary, setSummary] = useState(review.summary)
  return <Card className="call-section">
    <div className="section-title"><span className="section-icon"><Sparkles className="size-5" aria-hidden="true" /></span>
      <h2>Резюме разговора</h2><Badge variant="info">Локальное демо</Badge>
    </div>
    <p className="text-sm text-muted">Все правки демо хранятся только до перезагрузки. Исходные аудио и текст не меняются.</p>
    <label className="grid gap-2 text-sm font-semibold">Конспект руководителя
      <Textarea rows={4} maxLength={4000} value={summary} onChange={event => setSummary(event.currentTarget.value)} />
    </label>
    <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="outline" disabled={!summary.trim() || summary === review.summary} onClick={() => onSummary(summary.trim())}><Save className="size-4" aria-hidden="true" />Сохранить в демо</Button>
      <Button size="sm" variant="outline" onClick={onFeedback}><MessageSquare className="size-4" aria-hidden="true" />Обратная связь</Button>
    </div>
    <ul className="findings">{review.findings.map(item => <li key={item.id}><button type="button" className="finding" onClick={() => onJump(item.at)}>
      <span className="flex-1"><strong>{item.title}</strong><span className="finding-detail">{item.detail}</span></span><span className="time-chip">{timecode(item.at)}</span>
    </button></li>)}</ul>
  </Card>
}
