import { Bot, Send, Settings2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Badge, Button, Drawer, EmptyState, Input, Modal, Select, TabPanel, Tabs, Textarea, useTabIds } from '../components/ui'
import { askAboutCall, initialSettings, providers } from './call-data'
import type { AiSettings, CallRecord } from './call-data'
import { unlockRecordings } from './recordings-api'
import type { RecordingsAccess } from './recordings-api'
import type { ChatAction } from './review-api'

const settingsTabs = [
  { value: 'product', label: 'Продуктовые' },
  { value: 'technical', label: 'Технические' },
] as const

function SettingsForm({ settings, onSave }: { settings: AiSettings; onSave: (settings: AiSettings) => void }) {
  const [tab, setTab] = useState<'product' | 'technical'>('technical')
  const [draft, setDraft] = useState(settings)
  const ids = useTabIds()

  return (
    <>
      <Tabs items={settingsTabs} value={tab} onChange={setTab} ids={ids} label="Разделы настроек" />
      <TabPanel value="product" active={tab === 'product'} ids={ids}>
        <div className="pt-5"><EmptyState icon={Settings2} title="Продуктовые настройки" description="Настройки разбора звонков появятся после подключения AI-пайплайна." /></div>
      </TabPanel>
      <TabPanel value="technical" active={tab === 'technical'} ids={ids}>
        <form className="settings-form" onSubmit={(event) => { event.preventDefault(); onSave(draft) }}>
          <p className="text-sm leading-relaxed text-muted">Настройки действуют до перезагрузки. Руководитель может использовать свой ключ RouterAI. Остальные провайдеры настраиваются на сервере.</p>
          <label>
            Провайдер LLM
            <Select value={draft.provider} onChange={(event) => {
              const provider = providers.find(({ id }) => id === event.currentTarget.value)
              if (provider) setDraft({ ...initialSettings, provider: provider.id, endpoint: provider.endpoint, timeoutSeconds: draft.timeoutSeconds })
            }}>
              {providers.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
            </Select>
          </label>
          {draft.provider !== 'demo' && (
            <>
              <label>Базовый URL API<Input type="url" value={draft.endpoint} readOnly={draft.provider === 'routerai'} placeholder="https://api.example.com/v1" required onChange={(event) => setDraft({ ...draft, endpoint: event.currentTarget.value })} /></label>
              <label>Модель<Input value={draft.model} placeholder="Идентификатор модели" required onChange={(event) => setDraft({ ...draft, model: event.currentTarget.value })} /></label>
              <label>API-ключ<Input type="password" autoComplete="off" value={draft.apiKey} placeholder="Ключ провайдера" onChange={(event) => setDraft({ ...draft, apiKey: event.currentTarget.value })} /></label>
              <label>Тайм-аут запроса, секунды<Input type="number" min={5} max={120} value={Number.isNaN(draft.timeoutSeconds) ? '' : draft.timeoutSeconds} required onChange={(event) => setDraft({ ...draft, timeoutSeconds: event.currentTarget.valueAsNumber })} /></label>
            </>
          )}
          <Button type="submit">Сохранить настройки</Button>
        </form>
      </TabPanel>
    </>
  )
}

export function SettingsDialog({ open, settings, onClose, onSave }: {
  open: boolean; settings: AiSettings; onClose: () => void; onSave: (settings: AiSettings) => void
}) {
  return <Modal open={open} onClose={onClose} title="Настройки"><SettingsForm settings={settings} onSave={onSave} /></Modal>
}

export function RecordingsAccessDialog({ onClose, onUnlock }: {
  onClose: () => void; onUnlock: (access: RecordingsAccess) => void
}) {
  const [code, setCode] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  return (
    <Modal open onClose={onClose} title="Вход в рабочее пространство">
      <form className="space-y-4" onSubmit={async (event) => {
        event.preventDefault()
        if (!code.trim() || pending) return
        setPending(true)
        setError('')
        try { onUnlock(await unlockRecordings(code.trim())) }
        catch (problem) { setError(problem instanceof Error ? problem.message : 'Не удалось открыть журнал.') }
        finally { setPending(false) }
      }}>
        <p className="text-sm text-muted">Введите код доступа к закрытому журналу и обратной связи SkyNet.</p>
        <label className="grid gap-2 text-sm font-semibold">Код доступа
          <Input type="password" autoComplete="current-password" value={code} maxLength={512} onChange={(event) => setCode(event.currentTarget.value)} />
        </label>
        {error && <p role="alert" className="text-sm text-error">{error}</p>}
        <Button type="submit" loading={pending} disabled={!code.trim()}>Войти</Button>
      </form>
    </Modal>
  )
}

export type ChatMessage = { role: 'user' | 'assistant'; text: string }
const suggestions = ['Кратко перескажи звонок', 'Какие ошибки были?', 'Как оператор мог ответить?']

export function CallChat({ open, call, settings, messages, onClose, onAppend, onAction }: {
  open: boolean
  call: CallRecord
  settings: AiSettings
  messages: ChatMessage[]
  onClose: () => void
  onAppend: (message: ChatMessage) => void
  onAction?: (action: ChatAction, message: string, history: ChatMessage[]) => Promise<string>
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
      const answer = onAction ? await onAction(action, trimmed, messages) : await askAboutCall(call, trimmed, settings)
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
          <Badge variant="neutral"><Bot className="size-3.5" aria-hidden="true" /> {onAction ? 'Помощник руководителя' : 'Демо'}</Badge>
          <p className="break-words text-sm text-muted">{call.title}</p>
        </div>
        {onAction && <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" disabled={pending} onClick={() => void send(question || 'Перегенерируй резюме по звонку.', 'summary')}>Перегенерировать резюме</Button>
          <Button variant="outline" size="sm" disabled={pending} onClick={() => void send(question || 'Перегенерируй письмо оператору.', 'feedback')}>Перегенерировать письмо</Button>
        </div>}
        {!onAction && messages.length === 0 && (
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
