import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { AudioLines, Check, ChevronDown, CircleHelp, FileAudio, Headphones, MessageSquareText, Search, Send, Sparkles, Upload, X } from 'lucide-react'
import { toast, Toaster } from 'sonner'

type Segment = { id: string; start_ms: number; end_ms: number; speaker: string; text: string; emotion: string; emotion_confidence?: number | null }
type Finding = { id: string; category: string; severity: string; confidence: number | null; title: string; explanation: string; impact: string; suggestion: string; evidence_ids: string[]; question_status?: string | null; status: string; manager_note: string }
type Message = { id: string; role: string; content: string }
type Call = { id: string; agent_name: string; customer_address?: string | null; source_file?: string | null; duration_seconds?: number | null; processing_status: string; processing_stage?: string | null; processing_error?: string | null; review_status: string; priority_score: number; priority_reasons: string[]; summary: string; final_feedback: string; finding_count: number; segments?: Segment[]; findings?: Finding[]; messages?: Message[] }
type Tariff = { code: string; name: string; speed: string; price_from: number; promo: boolean; promo_terms: string; availability: string }

const api = (path: string, init?: RequestInit) => fetch(path.startsWith('/api') || path === '/health' ? path : `/api${path}`, init)
const timecode = (ms: number) => `${Math.floor(ms / 60000).toString().padStart(2, '0')}:${Math.floor(ms / 1000 % 60).toString().padStart(2, '0')}`
const emotionLabel: Record<string, string> = { friendly: 'доброжелательно', neutral: 'нейтрально', angry: 'злость', irritated: 'раздражение', unknown: 'эмоция не определена' }
const speakerLabel: Record<string, string> = { operator: 'Оператор', client: 'Клиент', unknown: 'Говорящий не определён' }

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await api(path.startsWith('/api') ? path : `/api${path}`, init)
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(body.detail || `Ошибка запроса (${response.status})`)
  return body as T
}

export default function App() {
  const [calls, setCalls] = useState<Call[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [call, setCall] = useState<Call | null>(null)
  const [tariffs, setTariffs] = useState<Tariff[]>([])
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [uploadOpen, setUploadOpen] = useState(false)
  const [transcript, setTranscript] = useState('')
  const [audioFiles, setAudioFiles] = useState<File[]>([])
  const [busy, setBusy] = useState(false)
  const [chatText, setChatText] = useState('')
  const [address, setAddress] = useState('')
  const [coverage, setCoverage] = useState('')
  const audioRef = useRef<HTMLAudioElement>(null)

  const refreshQueue = useCallback(async (search = query) => {
    const rows = await json<Call[]>(`/calls?q=${encodeURIComponent(search)}`)
    setCalls(rows)
    if (!selectedId && rows[0]) setSelectedId(rows[0].id)
  }, [query, selectedId])

  const loadCall = useCallback(async (id: string) => {
    if (!id) return
    const detail = await json<Call>(`/calls/${id}`)
    setCall(detail)
    if (detail.customer_address) setAddress(detail.customer_address)
  }, [])

  useEffect(() => {
    let mounted = true
    Promise.all([json<Call[]>('/calls'), json<Tariff[]>('/tariffs')]).then(([rows, offers]) => {
      if (!mounted) return
      setCalls(rows); setTariffs(offers); setSelectedId(rows[0]?.id ?? '')
    }).catch((error: Error) => toast.error(error.message)).finally(() => mounted && setLoading(false))
    return () => { mounted = false }
  }, [])
  useEffect(() => { if (selectedId) void loadCall(selectedId).catch((e: Error) => toast.error(e.message)) }, [selectedId, loadCall])
  useEffect(() => {
    const timeout = window.setTimeout(() => void refreshQueue(query).catch(() => undefined), 250)
    return () => window.clearTimeout(timeout)
  }, [query, refreshQueue])

  useEffect(() => {
    if (tariffs.length) return
    const timer = window.setInterval(() => {
      void json<Tariff[]>('/tariffs').then(setTariffs).catch(() => {})
    }, 6000)
    return () => window.clearInterval(timer)
  }, [tariffs.length])

  const findings = call?.findings ?? []
  const transcriptById = useMemo(() => new Map((call?.segments ?? []).map((segment) => [segment.id, segment])), [call])
  useEffect(() => {
    if (!call || !['queued','processing'].includes(call.processing_status)) return
    const timer = window.setInterval(() => { void loadCall(call.id).catch(() => {}) }, 3000)
    return () => window.clearInterval(timer)
  }, [call, loadCall])

  const reload = async (id = selectedId) => { await refreshQueue(); if (id) await loadCall(id) }
  const jumpTo = (segment: Segment) => {
    if (audioRef.current) { audioRef.current.currentTime = segment.start_ms / 1000; void audioRef.current.play().catch(() => undefined) }
  }

  async function saveDecision(finding: Finding, decision: 'accepted' | 'edited' | 'rejected') {
    const note = decision === 'rejected' ? window.prompt('Почему снимаем замечание? Это поможет учесть решение в итоговом разборе.', finding.manager_note || '')
      : decision === 'edited' ? window.prompt('Уточните рекомендацию оператору.', finding.suggestion || '') : finding.manager_note
    if (decision === 'rejected' && note === null) return
    if (decision === 'edited' && note === null) return
    try {
      await json(`/findings/${finding.id}/decision`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision, note: decision === 'rejected' ? note ?? '' : '', suggestion: decision === 'edited' ? note ?? '' : undefined }) })
      await reload(); toast.success(decision === 'rejected' ? 'Замечание снято' : 'Решение сохранено')
    } catch (error) { toast.error((error as Error).message) }
  }

  async function completeReview() {
    if (!call) return
    try { await json(`/calls/${call.id}/review/complete`, { method: 'POST' }); await reload(); toast.success('Разбор сохранён') }
    catch (error) { toast.error((error as Error).message) }
  }

  async function askAgent(message = chatText) {
    if (!call || !message.trim()) return
    setBusy(true)
    try {
      await json(`/calls/${call.id}/chat`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message }) })
      setChatText(''); await loadCall(call.id)
    } catch (error) { toast.error((error as Error).message) } finally { setBusy(false) }
  }

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (busy) return
    setBusy(true)
    try {
      let newest = ''
      if (audioFiles.length > 1) {
        const data = new FormData(); audioFiles.forEach((file) => data.append('files', file))
        const created = await json<Call[]>('/calls/batch', { method: 'POST', body: data }); newest = created[0]?.id ?? ''
      } else {
        const data = new FormData(); if (audioFiles[0]) data.append('file', audioFiles[0]); data.append('transcript', transcript); data.append('agent_name', 'Не указан')
        const created = await json<Call>('/calls', { method: 'POST', body: data }); newest = created.id
      }
      setUploadOpen(false); setAudioFiles([]); setTranscript(''); await refreshQueue(); if (newest) setSelectedId(newest)
      toast.success('Звонок добавлен в очередь')
    } catch (error) { toast.error((error as Error).message) } finally { setBusy(false) }
  }

  async function saveTranscript() {
    if (!call || !transcript.trim()) return
    setBusy(true)
    try {
      const updated = await json<Call>(`/calls/${call.id}/transcript`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ transcript }) })
      setCall(updated); await refreshQueue(); toast.success('Расшифровка разобрана')
    } catch (error) { toast.error((error as Error).message) } finally { setBusy(false) }
  }

  async function checkAddress(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const data = new FormData(); data.append('address', address)
    try { const result = await json<{ status: string; message?: string; offers: string[] }>('/tariffs/check', { method: 'POST', body: data }); setCoverage(result.status === 'available' ? `Доступны: ${result.offers.join(', ')}` : result.message ?? 'Подключение недоступно') }
    catch (error) { toast.error((error as Error).message) }
  }

  return <div className="workspace">
    <header className="topbar"><div className="brand"><span className="brand-mark"><Headphones size={21}/></span><span>SkyNet <b>QA</b></span></div><div className="topbar-right"><span className="live-dot"/> Рабочее место руководителя <button className="button button-primary" onClick={() => setUploadOpen(true)}><Upload size={16}/> Загрузить звонки</button></div></header>
    <section className="workspace-hero"><div><span className="eyebrow">Контроль качества · поддержка</span><h1>Разбор разговоров</h1><p>Найдите важный эпизод, проверьте вывод агента и сохраните конкретную обратную связь оператору.</p></div><div className="hero-stat"><strong>{calls.length}</strong><span>звонков в очереди</span></div></section>

    <main className="layout">
      <aside className="queue panel"><div className="panel-heading"><div><h2>Очередь звонков</h2><p>Сначала разговоры с возможными проблемами</p></div><span className="count-pill">{calls.length}</span></div><label className="search"><Search size={16}/><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Оператор или фраза"/></label>
        <div className="call-list">{loading ? <p className="empty-state">Загружаем звонки…</p> : calls.map((item) => <button key={item.id} className={`call-row ${selectedId === item.id ? 'selected' : ''}`} onClick={() => setSelectedId(item.id)}><span className={`priority priority-${item.priority_score > 30 ? 'high' : item.priority_score > 0 ? 'medium' : 'low'}`}/><span className="call-row-main"><strong>{item.agent_name}</strong><small>{item.source_file || (item.segments?.length ? 'Расшифровка готова' : 'Запись загружена')}</small><small>{item.priority_reasons?.[0] || 'Нужна проверка руководителя'}</small></span><span className="call-row-meta"><b>{item.finding_count}</b><small>замеч.</small></span></button>)}{!loading && !calls.length && <p className="empty-state">Звонков пока нет. Загрузите запись или начните с текста расшифровки.</p>}</div>
        <div className="queue-note"><CircleHelp size={16}/> Приоритет — подсказка агента, итоговую оценку задаёт руководитель.</div>
      </aside>

      <section className="review-column">{call ? <>
        <div className="panel call-header"><div><span className="eyebrow">Разговор · {call.review_status === 'reviewed' ? 'разбор сохранён' : 'ожидает решения'}</span><h2>{call.agent_name}</h2><p>{call.source_file || 'Учебный диалог'}{call.customer_address ? ` · ${call.customer_address}` : ''}</p></div><span className={`status-chip ${call.review_status === 'reviewed' ? 'done' : ''}`}>{call.review_status === 'reviewed' ? 'Готово' : call.processing_status === 'analysis_ready' ? 'Можно разбирать' : 'Ожидает расшифровки'}</span></div>
        <div className="panel recording"><div className="section-title"><div><h3><AudioLines size={17}/> Запись и транскрипт</h3><p>Нажмите на таймкод, чтобы перейти к эпизоду</p></div></div>{call.source_file ? <audio ref={audioRef} controls preload="none" src={`/api/calls/${call.id}/audio`}/> : <div className="audio-empty"><FileAudio size={18}/> В демо-диалоге нет аудиофайла — можно проверить логику по расшифровке.</div>}
          {call.segments?.length ? <div className="transcript">{call.segments.map((segment) => <article className="utterance" key={segment.id}><button className="timecode" onClick={() => jumpTo(segment)}>{timecode(segment.start_ms)}</button><div className="utterance-body"><div className="utterance-meta"><b>{speakerLabel[segment.speaker] ?? segment.speaker}</b><span className={`emotion emotion-${segment.emotion}`}>{emotionLabel[segment.emotion] ?? emotionLabel.unknown}</span></div><p className={`utterance-text emotion-text-${segment.emotion}`}>{segment.text}</p></div></article>)}</div> : <div className="transcript-editor"><textarea value={transcript} onChange={(event) => setTranscript(event.target.value)} placeholder={'00:00 Клиент: Здравствуйте, подскажите…\n00:04 Оператор: Добрый день!'} rows={5}/><button className="button button-primary" disabled={busy || !transcript.trim()} onClick={() => void saveTranscript()}><Sparkles size={16}/> Разобрать текст</button><small>Формат: таймкод, роль «Оператор» или «Клиент», реплика. Если нет времени — укажите 00:00.</small></div>}
          {call.processing_error && <p className="processing-note"><CircleHelp size={15}/>{call.processing_error}</p>}
        </div>
        <div className="panel summary"><div className="section-title"><div><h3>Краткая выжимка</h3><p>Черновик по сохранённой расшифровке</p></div><button className="button button-soft" disabled={busy} onClick={() => void askAgent('Перегенерируй выжимку по расшифровке') }><Sparkles size={15}/> Перегенерировать</button></div><p>{call.summary || 'Выжимка появится после загрузки расшифровки.'}</p></div>
        <div className="panel findings"><div className="section-title"><div><h3>Эпизоды для проверки</h3><p>Откройте фрагменты и подтвердите, уточните или снимите замечание</p></div><span className="count-pill">{findings.filter((item) => item.status === 'proposed').length} на проверке</span></div>
          {findings.length ? findings.map((finding) => <article key={finding.id} className={`finding ${finding.status !== 'proposed' ? 'resolved' : ''}`}><div className="finding-heading"><span className={`category category-${finding.category}`}>{['fact','factual'].includes(finding.category) ? 'Факт' : ['logic','logical'].includes(finding.category) ? 'Логика' : finding.category === 'timing' ? 'Своевременность' : finding.category === 'empathy' ? 'Эмпатия' : 'Пропуск'}</span>{finding.confidence != null && <span className="confidence">уверенность {Math.round(finding.confidence * 100)}%</span>}{finding.status !== 'proposed' && <span className="resolved-label">{finding.status === 'rejected' ? 'Снято руководителем' : 'Подтверждено'}</span>}</div><h4>{finding.title}</h4><p>{finding.explanation}</p><div className="evidence">{finding.evidence_ids.map((id) => { const segment = transcriptById.get(id); return segment ? <button key={id} onClick={() => jumpTo(segment)}><span>{timecode(segment.start_ms)}</span> «{segment.text}»</button> : null })}</div><div className="coaching"><b>Что можно сделать в следующем разговоре</b><p>{finding.suggestion}</p></div>{finding.status === 'proposed' && <div className="decision-actions"><button className="button button-primary" onClick={() => void saveDecision(finding, 'accepted')}><Check size={15}/> Подтвердить</button><button className="button button-secondary" onClick={() => void saveDecision(finding, 'edited')}><MessageSquareText size={15}/> Уточнить</button><button className="button button-quiet" onClick={() => void saveDecision(finding, 'rejected')}><X size={15}/> Снять</button></div>}</article>) : <div className="empty-state finding-empty">Нет черновых замечаний. Руководитель может завершить разбор, если считает разговор удачным.</div>}
          {call.final_feedback && <div className="saved-feedback"><b>Итог для оператора</b><p>{call.final_feedback}</p></div>}<div className="review-footer"><span>Сохранённое решение обновит итоговый разбор.</span><button className="button button-primary" onClick={() => void completeReview()}><Check size={16}/> Сохранить разбор</button></div>
        </div>
      </> : <div className="panel empty-detail">{loading ? 'Загружаем рабочее место…' : 'Выберите звонок в очереди или загрузите новый.'}</div>}</section>

      <aside className="side-column"><div className="panel assistant"><div className="assistant-title"><span><Sparkles size={16}/></span><div><h3>Помощник разбора</h3><small>Работает по этой расшифровке</small></div></div><div className="chat-messages">{call?.messages?.length ? call.messages.slice(-4).map((message) => <p key={message.id} className={`chat-bubble ${message.role}`}>{message.content}</p>) : <p className="chat-hint">Спросите про спорный эпизод или попросите обновить выжимку.</p>}</div><form className="chat-form" onSubmit={(event) => { event.preventDefault(); void askAgent() }}><input value={chatText} onChange={(event) => setChatText(event.target.value)} placeholder="Напишите вопрос…"/><button aria-label="Отправить" disabled={busy || !call}><Send size={16}/></button></form><button className="quick-action" disabled={busy || !call} onClick={() => void askAgent('Перегенерируй выжимку')}>Перегенерировать выжимку <ChevronDown size={14}/></button><small className="demo-label">Черновой помощник прототипа</small></div>
        <div className="panel tariff-panel"><div className="section-title"><div><h3>Каталог тарифов SkyNet</h3><p>Акционные условия требуют проверки по адресу</p></div></div><form className="address-form" onSubmit={(event) => void checkAddress(event)}><input value={address} onChange={(event) => setAddress(event.target.value)} placeholder="Адрес подключения"/><button className="button button-secondary" disabled={!address.trim()}>Проверить</button></form>{coverage && <p className="coverage-result">{coverage}</p>}<div className="tariff-list">{tariffs.map((tariff) => <div className="tariff-row" key={tariff.code}><span><b>{tariff.name}</b><small>{tariff.speed}{tariff.promo ? ' · акция' : ''}</small></span><strong>{tariff.price_from == null ? 'По условиям тарифа' : tariff.price_from + ' ₽/мес.'}</strong></div>)}</div><p className="tariff-disclaimer">Доступность подтверждается для конкретного дома.</p></div>
      </aside>
    </main>

    {uploadOpen && <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setUploadOpen(false) }}><form className="upload-modal panel" onSubmit={(event) => void upload(event)}><div className="modal-title"><div><span className="eyebrow">Новый разговор</span><h2>Добавить звонки</h2></div><button type="button" className="icon-button" onClick={() => setUploadOpen(false)} aria-label="Закрыть"><X size={19}/></button></div><label className="upload-drop"><Upload size={20}/><b>Выберите аудиофайлы</b><span>MP3, WAV, M4A, OGG или WEBM · до 100 МБ на запись</span><input type="file" accept="audio/*,.mp3" multiple onChange={(event) => setAudioFiles(Array.from(event.target.files ?? []))}/></label>{audioFiles.length > 0 && <p className="selected-files">Выбрано файлов: {audioFiles.length}</p>}{audioFiles.length <= 1 && <label className="form-label">Или вставьте учебный диалог<textarea value={transcript} onChange={(event) => setTranscript(event.target.value)} rows={5} placeholder={'00:00 Клиент: А после акции столько же?\n00:04 Оператор: Сейчас уточню условия…'}/></label>}<div className="modal-actions"><button type="button" className="button button-quiet" onClick={() => setUploadOpen(false)}>Отмена</button><button className="button button-primary" disabled={busy || (!audioFiles.length && !transcript.trim())}>{busy ? 'Добавляем…' : 'Добавить в очередь'}</button></div><small className="upload-help">После загрузки без ASR настройки запись останется в очереди, а транскрипт можно внести вручную.</small></form></div>}
    <Toaster position="bottom-right" richColors/>
  </div>
}
