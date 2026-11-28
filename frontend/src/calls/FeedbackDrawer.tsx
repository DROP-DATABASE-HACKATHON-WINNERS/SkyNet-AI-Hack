import { Mail, RefreshCw, Save, Sparkles } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Drawer, Input, Modal, Select, Textarea } from '../components/ui'
import { timecode } from './call-data'
import type { CallRecord } from './call-data'
import type { Draft, MailSettings, Review, ReviewWorkspace } from './review-api'

export function feedbackErrors(call: CallRecord, review: Review) {
  const transcript = call.analysis.status === 'ready' ? call.analysis.result.transcript : call.transcript ?? []
  const errors = review.findings.filter(item => item.kind === 'error').map(item => ({
    id: item.id, at: item.at, title: item.title, detail: item.detail, manual: false,
    original: transcript[item.phrase]?.text, example: item.suggestedReply,
    correction: review.corrections?.[item.id],
  }))
  for (const mark of review.marks) {
    const parts = mark.ranges.filter(part => {
      const text = transcript[part.phrase]?.text
      return text && Array.from(text).slice(part.start, part.end).join('') === part.text
    })
    if (!parts.length) continue
    errors.push({
      id: mark.id, at: transcript[parts[0].phrase].at, title: 'Ошибка отмечена вручную', detail: '',
      manual: true, original: parts.map(part => part.text).join(' '), example: undefined,
      correction: review.corrections?.[mark.id],
    })
  }
  return errors.sort((a, b) => a.at - b.at)
}

type FeedbackProps = {
  call: CallRecord; workspace: ReviewWorkspace; draft: Draft; mail: MailSettings; busy: boolean
  onClose: () => void; onMailSettings: () => void; onChange: (draft: Draft) => void; onJump: (at: number) => void
  onSave: () => void; onSend: () => void; onCorrections: () => void; onGenerate: () => void
}

export function FeedbackDrawer({ call, workspace, draft, mail, busy, onClose, onMailSettings, onChange, onJump, onSave, onSend, onCorrections, onGenerate }: FeedbackProps) {
  const [confirm, setConfirm] = useState(false)
  const { review } = workspace
  const errors = feedbackErrors(call, review)
  const hasTranscript = Boolean(call.transcript?.length || call.demo)
  const operator = workspace.operators.find(item => item.id === draft.operatorId)
  const recipient = call.demo ? draft.demoRecipient : operator?.email
  const dirty = (['operatorId', 'demoRecipient', 'summary', 'subject', 'body'] as const).some(key => draft[key] !== review[key])
  const hasMail = Boolean(mail.provider && mail.sender.trim() && mail.password)
  const canSend = workspace.mailConfigured && (!workspace.requiresMailProfile || hasMail) && recipient
    && draft.subject.trim() && draft.body.trim() && !dirty && !['sending', 'sent', 'unknown'].includes(review.delivery ?? '')

  return <>
    <Drawer open onClose={onClose} title="Написать письмо" wide>
      <div className="grid gap-6">
        <section className="grid gap-2" aria-labelledby="feedback-errors-title">
          <h3 className="font-semibold" id="feedback-errors-title">Ошибки ({errors.length})</h3>
          {errors.length ? <ol className="grid gap-2">
            {errors.map(item => <li className="rounded-xl border border-line p-3" key={item.id}>
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" className="time-chip" aria-label={`Прослушать с ${timecode(item.at)}`} onClick={() => onJump(item.at)}>{timecode(item.at)}</button>
                <strong className="text-sm">{item.title}</strong>
              </div>
              {(item.manual ? item.original : item.detail) && <p className="mt-2 break-words text-sm text-muted">{item.manual ? item.original : item.detail}</p>}
            </li>)}
          </ol> : <p className="text-sm text-muted">Активных ошибок пока нет.</p>}
        </section>
        {errors.length > 0 && <section className="grid gap-2" aria-labelledby="feedback-corrections-title">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-semibold" id="feedback-corrections-title">Исправления</h3>
            <Button variant="outline" size="sm" disabled={busy || !workspace.aiConfigured || !hasTranscript} onClick={onCorrections}>
              <RefreshCw className="size-4" aria-hidden="true" /> Обновить исправления
            </Button>
          </div>
          {!workspace.aiConfigured && <p className="text-sm text-muted">Подключите LLM в технических настройках, чтобы получить варианты исправления.</p>}
          <ol className="grid gap-2">
            {errors.map(item => <li className="grid gap-2 rounded-xl border border-line p-3 text-sm" key={item.id}>
              <p className="font-semibold">{timecode(item.at)} · {item.title}</p>
              <div className="feedback-comparison">
                <div className="feedback-original"><Badge variant="error">Как было</Badge><p>{item.original ?? 'Реплика пока недоступна.'}</p></div>
                <div className="feedback-replacement">
                  <Badge variant="success">{item.example && !item.correction ? 'Пример исправления' : 'Вариант LLM'}</Badge>
                  <p>{item.correction || item.example || (busy ? 'Готовим вариант…' : 'Вариант ещё не создан.')}</p>
                </div>
              </div>
            </li>)}
          </ol>
        </section>}
        <section className="grid gap-3 border-t border-line pt-4" aria-labelledby="feedback-letter-title">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-semibold" id="feedback-letter-title">Черновик письма</h3>
            <Button variant="outline" size="sm" disabled={busy || !workspace.aiConfigured || !hasTranscript} onClick={onGenerate}>
              <Sparkles className="size-4" aria-hidden="true" /> Сгенерировать письмо
            </Button>
          </div>
          {call.demo ? (
            <label className="grid gap-2 text-sm font-semibold">Email для тестового письма
              <Input type="email" maxLength={254} placeholder="Ваш email" value={draft.demoRecipient ?? ''} disabled={busy}
                onChange={event => onChange({ ...draft, demoRecipient: event.currentTarget.value.trim() || null })} />
            </label>
          ) : (
            <label className="grid gap-2 text-sm font-semibold">Оператор
              <Select value={draft.operatorId ?? ''} disabled={busy} onChange={event => onChange({ ...draft, operatorId: event.currentTarget.value || null })}>
                <option value="">Не назначен</option>{workspace.operators.map(item => <option key={item.id} value={item.id}>{item.name} · {item.email}</option>)}
              </Select>
            </label>
          )}
          <label className="grid gap-2 text-sm font-semibold">Тема письма
            <Input maxLength={180} value={draft.subject} disabled={busy} onChange={event => onChange({ ...draft, subject: event.currentTarget.value })} />
          </label>
          <label className="grid gap-2 text-sm font-semibold">{call.demo ? 'Тестовое письмо' : 'Письмо оператору'}
            <Textarea rows={8} maxLength={16000} value={draft.body} disabled={busy} onChange={event => onChange({ ...draft, body: event.currentTarget.value })} />
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={event => {
              event.currentTarget.closest('dialog')?.close()
              onMailSettings()
            }}><Mail className="size-4" aria-hidden="true" /> Настройки почты</Button>
            {!workspace.mailConfigured && <p className="text-sm text-muted">Почтовый сервис не подключён. Черновик можно сохранить.</p>}
            {workspace.mailConfigured && workspace.requiresMailProfile && !hasMail && <p className="text-sm text-muted">Подключите свой ящик для отправки.</p>}
          </div>
          {review.delivery === 'sent' && <p className="text-sm text-success" role="status">Письмо отправлено.</p>}
          {review.delivery === 'unknown' && <p className="text-sm text-error" role="status">Статус доставки неизвестен. Проверьте исходящие письма перед повторной отправкой.</p>}
          {review.delivery === 'failed' && <p className="text-sm text-error" role="status">Почтовый сервис отклонил письмо.</p>}
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" disabled={busy || !dirty} onClick={onSave}><Save className="size-4" aria-hidden="true" /> Сохранить черновик</Button>
            <Button disabled={busy || !canSend} onClick={() => setConfirm(true)}><Mail className="size-4" aria-hidden="true" /> {call.demo ? 'Отправить тестовое письмо' : 'Отправить письмо'}</Button>
          </div>
        </section>
      </div>
    </Drawer>
    <Modal open={confirm} onClose={() => setConfirm(false)} title="Отправить обратную связь?">
      <p className="mb-4 break-words text-sm">Получатель {operator ? `${operator.name} (${recipient})` : recipient}.</p>
      {hasMail && <p className="mb-4 break-words text-sm">Отправитель {mail.sender}{mail.signature.trim() && '. Подпись будет добавлена к письму.'}</p>}
      <Button disabled={!canSend} onClick={() => { setConfirm(false); onSend() }}>Подтвердить отправку</Button>
    </Modal>
  </>
}
