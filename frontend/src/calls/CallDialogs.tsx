import { Bot, Send } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Drawer, Input, Modal, Textarea } from '../components/ui'
import { askAboutCall } from './call-data'
import type { CallRecord } from './call-data'
import { unlockRecordings } from './recordings-api'
import type { RecordingsAccess } from './recordings-api'

export function SettingsDialog({ open, access, onClose, onUnlock }: {
  open: boolean; access: RecordingsAccess | null; onClose: () => void; onUnlock: (access: RecordingsAccess) => void
}) {
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [reauthorize, setReauthorize] = useState(false)
  return <Modal open={open} onClose={onClose} title="Доступ и настройки">
    <div className="grid gap-4">
      <p className="text-sm text-muted">AI-провайдер настраивается на сервере. Почта не подключена: отправки писем и сбора почтовых паролей нет.</p>
      {access?.unlocked && !reauthorize ? <div className="grid gap-3"><p role="status">Закрытый журнал открыт. Сессия хранится в HttpOnly cookie, не в localStorage.</p><Button variant="outline" onClick={() => setReauthorize(true)}>Ввести код заново / обновить сессию</Button></div> : <form className="grid gap-3" onSubmit={async event => {
        event.preventDefault()
        if (busy) return
        setBusy(true); setError('')
        try { const next = await unlockRecordings(code); setCode(''); onUnlock(next); onClose() }
        catch (problem) { setError(problem instanceof Error ? problem.message : 'Не удалось открыть доступ.') }
        finally { setBusy(false) }
      }}>
        <label className="grid gap-2 text-sm font-semibold">Код доступа к закрытому журналу
          <Input type="password" autoComplete="off" maxLength={512} required value={code} onChange={event => setCode(event.target.value)} />
        </label>
        <p className="text-sm text-muted">Код не сохраняется в браузерном хранилище. Автоматическое открытие сайта не предоставляет доступ к закрытым данным.</p>
        {error && <p role="alert" className="text-sm text-error">{error}</p>}
        <Button type="submit" loading={busy} disabled={!code}>Открыть доступ</Button>
      </form>}
    </div>
  </Modal>
}

export type ChatMessage = { role: 'user' | 'assistant'; text: string }
export function CallChat({ open, call, messages, onClose, onAppend }: {
  open: boolean; call: CallRecord; messages: ChatMessage[]; onClose: () => void; onAppend: (message: ChatMessage) => void
}) {
  const [question, setQuestion] = useState('')
  const [pending, setPending] = useState(false)
  const log = useRef<HTMLOListElement>(null)
  useEffect(() => { if (open && log.current) log.current.scrollTop = log.current.scrollHeight }, [open, messages.length])
  async function send() {
    const text = question.trim()
    if (!text || pending) return
    setPending(true)
    onAppend({ role: 'user', text })
    try { onAppend({ role: 'assistant', text: await askAboutCall(call, text) }); setQuestion('') }
    finally { setPending(false) }
  }
  return <Drawer open={open} onClose={onClose} title="Локальный демо-чат">
    <div className="chat-layout">
      <Badge variant="info"><Bot className="size-4" aria-hidden="true" /> Синтетические ответы · без AI и внешней отправки</Badge>
      <p className="text-sm text-muted">Можно спросить об итогах и замечаниях демо-звонка. История хранится только до перезагрузки.</p>
      <ol ref={log} className="chat-log" aria-label="Сообщения демо" aria-live="polite">{messages.map((message, index) => <li key={index} className={`chat-bubble ${message.role === 'user' ? 'chat-user' : ''}`}>
        <strong className="text-xs">{message.role === 'user' ? 'Вы' : 'Демо'}</strong><p className="whitespace-pre-wrap">{message.text}</p>
      </li>)}</ol>
      <form className="chat-form" onSubmit={event => { event.preventDefault(); void send() }}>
        <label className="grid gap-2 text-sm font-semibold">Вопрос по демо<Textarea rows={2} value={question} maxLength={2000} onChange={event => setQuestion(event.target.value)} /></label>
        <Button type="submit" loading={pending} disabled={!question.trim()}><Send className="size-4" aria-hidden="true" /> Спросить локально</Button>
      </form>
    </div>
  </Drawer>
}
