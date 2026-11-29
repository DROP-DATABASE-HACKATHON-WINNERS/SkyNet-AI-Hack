import { FileText, Mail, Save } from 'lucide-react'
import { useState } from 'react'
import type { ReactNode } from 'react'
import { Badge, Button, Drawer, Textarea } from '../components/ui'
import { timecode } from './call-data'
import type { Workspace, WorkspaceResult } from './workspace-api'
import { findingSegments } from './workspace-api'

type Decision = Workspace['decisions'][number]
const labels = { accept: 'Подтверждено', edit: 'Исправлено', reject: 'Снято' }
type FeedbackProps = {
  open: boolean; result: WorkspaceResult; decisions: Decision[]; disabled: boolean; local?: boolean; notice?: ReactNode
  onClose: () => void; onJump: (at: number) => void
  onDecide: (findingId: string, decision: Decision['decision'], text?: string) => void
}

function FeedbackItem({ finding, result, decision, disabled, local, onJump, onDecide }: {
  finding: WorkspaceResult['findings'][number]; result: WorkspaceResult; decision?: Decision
  disabled: boolean; local: boolean; onJump: FeedbackProps['onJump']; onDecide: FeedbackProps['onDecide']
}) {
  const [text, setText] = useState(decision?.decision === 'edit' ? decision.text ?? '' : finding.recommendation)
  const originals = findingSegments(result, finding)
  return <li className="grid gap-3 rounded-xl border border-line p-3 text-sm">
    <div className="flex flex-wrap items-center gap-2"><strong>{finding.text}</strong>
      {decision && <Badge variant={decision.decision === 'reject' ? 'neutral' : 'success'}>{labels[decision.decision]}</Badge>}
    </div>
    <div className="feedback-comparison">
      <div className="feedback-original"><Badge variant="error">Как было · исходные реплики</Badge>
        {originals.length ? originals.map(segment => <div key={segment.id} className="grid gap-1">
          {segment.startMs != null && Number.isFinite(segment.startMs) && segment.startMs >= 0 && <button type="button" className="time-chip" onClick={() => onJump(segment.startMs! / 1000)}>{timecode(segment.startMs / 1000)}</button>}
          <p>{segment.text}</p>
        </div>) : <p>Основания не переданы сервером. Цитата не подставлена автоматически.</p>}
      </div>
      <div className="feedback-replacement"><label className="grid w-full gap-2">
        <span className="font-semibold">Как исправить · рекомендация руководителя</span>
        <Textarea rows={4} maxLength={4000} disabled={disabled} value={text} onChange={event => setText(event.currentTarget.value)} />
      </label></div>
    </div>
    <p className="text-muted">Исходная рекомендация: {finding.recommendation || 'Не передана.'}</p>
    {decision?.text && <p>Сохранённое исправление: {decision.text}</p>}
    <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="outline" disabled={disabled} onClick={() => onDecide(finding.id, 'accept')}>Подтвердить исходную</Button>
      <Button size="sm" variant="outline" disabled={disabled || !text.trim()} onClick={() => onDecide(finding.id, 'edit', text.trim())}><Save className="size-4" aria-hidden="true" />{local ? 'Сохранить в демо' : 'Сохранить на сервере'}</Button>
      <Button size="sm" variant="outline" disabled={disabled} onClick={() => onDecide(finding.id, 'reject')}>Снять</Button>
    </div>
  </li>
}

// Main's comparison drawer, adapted to the durable workspace decision contract.
// No legacy mail/PDF endpoints or browser credentials are available here.
export function FeedbackDrawer({ open, result, decisions, disabled, local = false, notice, onClose, onJump, onDecide }: FeedbackProps) {
  return <Drawer open={open} onClose={onClose} title="Обратная связь по звонку" wide>
    <div className="grid gap-6">
      <p className="text-sm text-muted">{local ? 'Демо: изменения только в памяти вкладки, до перезагрузки.' : `Версия результата ${result.version}. Решения сохраняются в серверной истории этого звонка.`} Исправляется рекомендация, не исходный разговор.</p>
      {notice}
      <section className="grid gap-3" aria-labelledby="feedback-errors-title">
        <h3 className="font-semibold" id="feedback-errors-title">Замечания и исправления ({result.findings.length})</h3>
        <ol className="grid gap-3">{result.findings.map(finding => {
          const decision = decisions.filter(item => item.resultVersion === result.version && item.findingId === finding.id).at(-1)
          return <FeedbackItem key={`${result.version}:${finding.id}:${decision?.decision}:${decision?.text}`} finding={finding} result={result} decision={decision}
            disabled={disabled} local={local} onJump={onJump} onDecide={onDecide} />
        })}</ol>
        {!result.findings.length && <p className="text-sm text-muted">Замечаний в доступном результате нет. Это не подтверждает полноту проверки.</p>}
      </section>
      <section className="grid gap-3 border-t border-line pt-4">
        <h3 className="font-semibold">Обратная связь по подтверждённым решениям</h3>
        <p className="whitespace-pre-wrap text-sm">{result.feedback || 'Подтверждённых пунктов пока нет. Пустой текст не означает отсутствие ошибок.'}</p>
        <p className="text-sm text-muted">Это не готовый учебный диалог Б7 и не отправленное письмо. PDF и внешняя доставка не поддерживаются локальным API.</p>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled><FileText className="size-4" aria-hidden="true" />PDF недоступен</Button>
          <Button disabled><Mail className="size-4" aria-hidden="true" />Отправка недоступна</Button>
        </div>
      </section>
    </div>
  </Drawer>
}
