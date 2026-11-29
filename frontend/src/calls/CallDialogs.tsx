import { Bot, Mail, Send } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Badge, Button, Drawer, Input, Modal, Select, Textarea } from '../components/ui'
import { askAboutCall, initialSettings } from './call-data'
import type { AiSettings, CallRecord } from './call-data'
import { emptyMailSettings } from './review-api'
import type { ChatAction, MailSettings } from './review-api'
import type { ServerAI } from './recordings-api'

function SettingsForm({ settings, onSave, mail, onSaveMail, workspaceId, serverAI }: {
  settings: AiSettings; onSave: (settings: AiSettings) => void
  mail: MailSettings; onSaveMail: (settings: MailSettings) => void; workspaceId?: string; serverAI?: ServerAI | null
}) {
  const [draft, setDraft] = useState(settings)

  return (
    <>
      {workspaceId && <div className="settings-form border-b border-line pb-5">
        <h3 className="font-semibold">Локальный GPU-агент</h3>
        <label>ID рабочего пространства<Input readOnly value={workspaceId} onFocus={event => event.currentTarget.select()} /></label>
        <p className="text-sm text-muted">Укажите этот ID в настройках агента на ноутбуке, чтобы он обрабатывал загрузки из этого браузера.</p>
      </div>}
      <MailSettingsForm settings={mail} onSave={onSaveMail} />
      <section className="settings-form">
        <h3 className="font-semibold">AI-провайдер · RouterAI</h3>
        <p className="text-sm text-muted">{serverAI?.state === 'ready' ? `Сервер подключён. Чат и ручная генерация используют ${serverAI.model}.`
          : serverAI?.state === 'workspace_not_linked' ? 'Ключ есть на сервере. Это пространство ещё не добавлено в REVIEW_LLM_WORKSPACES.'
          : serverAI?.state === 'key_missing' ? 'Веб-сервер не получил ROUTERAI_API_KEY. Ключ локального GPU-агента настраивается отдельно.'
          : 'Статус сервера появится после открытия рабочего пространства.'}</p>
        <dl className="grid gap-2 text-sm">
          <div><dt className="font-semibold">Ошибки и роли</dt><dd>GPT‑4o mini по умолчанию</dd></div>
          <div><dt className="font-semibold">Эмоции по тексту, регламент, факты и учебный диалог</dt><dd>GLM‑5.3 Flash</dd></div>
          <div><dt className="font-semibold">Автоматическое резюме</dt><dd>DeepSeek V4.1 Flash 1017</dd></div>
          <div><dt className="font-semibold">Локальная обработка</dt><dd>Whisper, Community‑1 и HuBERT DUSHA</dd></div>
        </dl>
        <details>
          <summary className="cursor-pointer text-sm font-semibold">Другой ключ RouterAI для этой вкладки</summary>
          <form className="settings-form mt-3" onSubmit={(event) => { event.preventDefault(); onSave(draft) }}>
            <label>Модель чата<Input value={draft.model} required onChange={event => setDraft({ ...draft, model: event.currentTarget.value })} /></label>
            <label>API-ключ<Input type="password" autoComplete="off" value={draft.apiKey} onChange={event => setDraft({ ...draft, apiKey: event.currentTarget.value })} /></label>
            <Button type="submit">Применить к вкладке</Button>
            {settings.apiKey && <Button variant="outline" onClick={() => { setDraft(initialSettings); onSave(initialSettings) }}>Вернуть серверный ключ</Button>}
          </form>
        </details>
      </section>
    </>
  )
}

function MailSettingsForm({ settings, onSave }: { settings: MailSettings; onSave: (settings: MailSettings) => void }) {
  const [draft, setDraft] = useState(settings)
  return <form className="settings-form border-b border-line pb-5" onSubmit={event => {
    event.preventDefault()
    onSave(draft)
  }}>
    <h3 className="flex items-center gap-2 font-semibold"><Mail className="size-4" aria-hidden="true" /> Электронная почта</h3>
    <label>Почтовый провайдер
      <Select value={draft.provider} onChange={event => {
        const provider = event.currentTarget.value as MailSettings['provider']
        setDraft(provider ? { ...draft, provider, password: '' } : emptyMailSettings)
      }}>
        <option value="">Ящик не подключён</option><option value="yandex">Яндекс Почта</option><option value="mailru">Почта Mail</option>
      </Select>
    </label>
    {draft.provider && <>
      <label>Email отправителя
        <Input type="email" required maxLength={254} value={draft.sender} onChange={event => setDraft({ ...draft, sender: event.currentTarget.value })} />
      </label>
      <label>Пароль приложения
        <Input type="password" autoComplete="off" required maxLength={512} value={draft.password}
          onChange={event => setDraft({ ...draft, password: event.currentTarget.value })} />
      </label>
      <p className="text-sm text-muted">SkyNet хранит пароль только до перезагрузки страницы.</p>
      <label>Имя отправителя
        <Input maxLength={120} value={draft.name} onChange={event => setDraft({ ...draft, name: event.currentTarget.value })} />
      </label>
      <label>Адрес для ответов
        <Input type="email" maxLength={254} placeholder="По умолчанию — email отправителя" value={draft.replyTo}
          onChange={event => setDraft({ ...draft, replyTo: event.currentTarget.value })} />
      </label>
      <label>Подпись письма
        <Textarea rows={3} maxLength={1500} value={draft.signature} onChange={event => setDraft({ ...draft, signature: event.currentTarget.value })} />
      </label>
    </>}
    <Button type="submit" variant="outline">Сохранить почту</Button>
  </form>
}

export function SettingsDialog({ open, settings, onClose, onSave, mail, onSaveMail, workspaceId, serverAI }: {
  open: boolean; settings: AiSettings; onClose: () => void; onSave: (settings: AiSettings) => void
  mail: MailSettings; onSaveMail: (settings: MailSettings) => void; workspaceId?: string; serverAI?: ServerAI | null
}) {
  return <Modal open={open} onClose={onClose} title="Настройки">
    <SettingsForm settings={settings} onSave={onSave} mail={mail} onSaveMail={onSaveMail} workspaceId={workspaceId} serverAI={serverAI} />
  </Modal>
}

export type ChatMessage = { role: 'user' | 'assistant'; text: string }
const suggestions = ['Кратко перескажи звонок', 'Какие ошибки были?', 'Как оператор мог ответить?']

export function CallChat({ open, call, messages, onClose, onAppend, onAction, onSummary, annotationCount }: {
  open: boolean
  call: CallRecord
  messages: ChatMessage[]
  annotationCount: number
  onClose: () => void
  onAppend: (message: ChatMessage) => void
  onAction?: (action: ChatAction, message: string, history: ChatMessage[]) => Promise<string>
  onSummary: (feedback: string) => void
}) {
  const [question, setQuestion] = useState('')
  const [pending, setPending] = useState(false)
  const log = useRef<HTMLOListElement>(null)

  useEffect(() => {
    if (open && log.current) log.current.scrollTop = log.current.scrollHeight
  }, [open, messages.length])

  async function send(text: string, action: ChatAction = 'question') {
    const trimmed = text.trim()
    if (!trimmed || pending) return
    setQuestion('')
    setPending(true)
    onAppend({ role: 'user', text: trimmed })
    try {
      const answer = onAction ? await onAction(action, trimmed, messages) : await askAboutCall(call, trimmed)
      onAppend({ role: 'assistant', text: answer })
    } catch (problem) {
      onAppend({ role: 'assistant', text: problem instanceof Error ? problem.message : 'Не удалось получить ответ.' })
    } finally {
      setPending(false)
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void send(question)
  }

  return (
    <Drawer open={open} onClose={onClose} title="Чат по звонку">
      <div className="chat-layout">
        <div className="space-y-2">
          <Badge variant="neutral"><Bot className="size-3.5" aria-hidden="true" /> {onAction ? 'Помощник руководителя' : call.demo ? 'Демо' : 'Модель недоступна'}</Badge>
          <p className="break-words text-sm text-muted">{call.title}</p>
        </div>
        {onAction && <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" disabled={pending} onClick={() => onSummary(question)}>Перегенерировать резюме</Button>
          <Button variant="outline" size="sm" disabled={pending} onClick={() => void send(question || 'Перегенерируй письмо оператору.', 'feedback')}>Перегенерировать письмо</Button>
          {annotationCount > 0 && <Button variant="outline" size="sm" disabled={pending}
            onClick={() => void send(question || 'Что можно улучшить в отмеченных мной фрагментах? Учти снятые ошибки.')}>Обсудить разметку ({annotationCount})</Button>}
        </div>}
        {!onAction && call.demo && messages.length === 0 && (
          <div className="space-y-3">
            <p className="text-sm">Спросите об итогах разговора, замечаниях или возможном ответе оператора.</p>
            <div className="flex flex-wrap gap-2">
              {suggestions.map((item) => <Button key={item} variant="outline" size="sm" onClick={() => void send(item)}>{item}</Button>)}
            </div>
          </div>
        )}
        <ol ref={log} className="chat-log" aria-label="Сообщения" aria-live="polite" aria-relevant="additions">
          {messages.map(({ role, text }, index) => (
            <li key={index} className={`chat-bubble ${role === 'user' ? 'chat-user' : ''}`}>
              <span className="block text-xs font-bold text-muted">{role === 'user' ? 'Вы' : 'Помощник'}</span>
              <p className="whitespace-pre-wrap break-words">{text}</p>
            </li>
          ))}
        </ol>
        <form className="chat-form" onSubmit={submit}>
          <label className="grid gap-2 text-sm font-semibold" htmlFor="chat-question">Сообщение
            <Textarea id="chat-question" rows={2} maxLength={2000} placeholder="Что уточнить по звонку?" value={question} onChange={(event) => setQuestion(event.currentTarget.value)} onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault()
                void send(question)
              }
            }} />
          </label>
          <Button type="submit" loading={pending} disabled={!question.trim()}><Send className="size-4" aria-hidden="true" /> Отправить</Button>
        </form>
      </div>
    </Drawer>
  )
}
