import { Bot, Send } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Drawer, Modal, Textarea } from '../components/ui'
import { askAboutCall } from './call-data'
import type { CallRecord } from './call-data'
import type { RecordingsAccess } from './recordings-api'

export function SettingsDialog({ open, onClose, access }: {
  open: boolean; onClose: () => void; access: RecordingsAccess | null
}) {
  return <Modal open={open} onClose={onClose} title="Состояние подключения">
    <div className="settings-form">
      <h3 className="font-semibold">Локальное рабочее пространство</h3>
      <p className="text-sm text-muted">{!access ? 'Состояние доступа не получено.' : access.unlocked
        ? `Сервер предоставил сессию${access.workspaceId ? ` · ${access.workspaceId}` : ''}.`
        : access.publicAvailable ? 'Доступны публичные примеры. Частная сессия недоступна.' : 'Доступно только локальное демо.'}</p>
      <p className="text-sm text-muted">Сессией управляет сервер через HttpOnly cookie. Модели и обработка настраиваются на сервере; браузер не выбирает провайдера и не хранит ключи.</p>
      <p className="text-sm text-muted">Загрузка зависит от хранилища, история и решения — от PostgreSQL, выполнение этапов — от отдельного worker. Открытая сессия не подтверждает их доступность.</p>
      <p className="text-sm text-muted">Удаление, импорт справочника, PDF и отправка почты не подключены.</p>
    </div>
  </Modal>
}

export type ChatMessage = { role: 'user' | 'assistant'; text: string }
const suggestions = ['Кратко перескажи звонок', 'Какие ошибки были?', 'Как оператор мог ответить?']

// Used only for demo/public fallback. Never substitutes a canned reply for a
// real recording's durable workspace chat.
export function CallChat({ open, call, messages, onClose, onAppend }: {
  open: boolean; call: CallRecord; messages: ChatMessage[]; onClose: () => void
  onAppend: (message: ChatMessage) => void
}) {
  const [question, setQuestion] = useState('')
  const [pending, setPending] = useState(false)
  const log = useRef<HTMLOListElement>(null)
  useEffect(() => { if (open && log.current) log.current.scrollTop = log.current.scrollHeight }, [open, messages.length])
  async function send(text: string) {
    const trimmed = text.trim()
    if (!trimmed || pending || !call.demo) return
    setQuestion(''); setPending(true)
    onAppend({ role: 'user', text: trimmed })
    try { onAppend({ role: 'assistant', text: await askAboutCall(call, trimmed) }) }
    finally { setPending(false) }
  }
  return <Drawer open={open} onClose={onClose} title="Чат по звонку">
    <div className="chat-layout">
      <div className="space-y-2">
        <Badge variant="neutral"><Bot className="size-3.5" aria-hidden="true" />{call.demo ? 'Демо · готовые локальные ответы' : 'Частная сессия недоступна'}</Badge>
        <p className="text-sm text-muted">{call.demo ? 'Без модели и запросов к серверу. История хранится только до перезагрузки вкладки.' : 'Серверный чат доступен только в открытом рабочем пространстве. Публичный доступ к аудио не открывает историю и решения.'}</p>
      </div>
      {call.demo && messages.length === 0 && <div className="flex flex-wrap gap-2">{suggestions.map(item => <Button key={item} size="sm" variant="outline" onClick={() => void send(item)}>{item}</Button>)}</div>}
      <ol ref={log} className="chat-log" aria-label="Сообщения" aria-live="polite">{messages.map(({ role, text }, index) => <li key={index} className={`chat-bubble ${role === 'user' ? 'chat-user' : ''}`}>
        <span className="block text-xs font-bold text-muted">{role === 'user' ? 'Вы' : 'Демо-помощник'}</span><p className="whitespace-pre-wrap break-words">{text}</p>
      </li>)}</ol>
      <form className="chat-form" onSubmit={event => { event.preventDefault(); void send(question) }}>
        <label className="grid gap-2 text-sm font-semibold">Сообщение
          <Textarea rows={2} maxLength={2000} disabled={!call.demo} value={question} onChange={event => setQuestion(event.currentTarget.value)} />
        </label>
        <Button type="submit" loading={pending} disabled={!call.demo || !question.trim()}><Send className="size-4" aria-hidden="true" /> Отправить</Button>
      </form>
    </div>
  </Drawer>
}
