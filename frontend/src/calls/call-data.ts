export type Speaker = 'Оператор' | 'Клиент' | 'Неизвестно'
export type Emotion = 'спокойно' | 'напряжённо' | 'нейтрально'

export type Utterance = {
  at: number
  end: number
  speaker: Speaker
  text: string
  emotion?: Emotion
  issue?: string
}

type Finding = { kind?: 'error' | 'opportunity'; title: string; detail: string; at: number }

export type CallAnalysis = {
  summary: string
  reviewHistory?: unknown[]
  pending?: { comment?: string; reason?: string; question?: string }[]
  findings: Finding[]
  transcript: Utterance[]
}

export type AnalysisState =
  | { status: 'processing' | 'unavailable' }
  | { status: 'ready'; result: CallAnalysis }
  | { status: 'error'; message: string }

export type CallRecord = {
  id: string
  title: string
  date: string
  fileName: string
  audio: string
  duration: number
  pipelineStatus?: "ready" | "processing" | "error"
  converted?: boolean
  demo?: boolean
  transcript?: Utterance[] | null
  operatorId?: string | null
  operatorName?: string | null
  priorityScore?: number | null
  analysis: AnalysisState
}

export type AiSettings = {
  provider: string
  endpoint: string
  model: string
  apiKey: string
  timeoutSeconds: number
}

export const providers = [
  { id: 'demo', label: 'Демо-режим', endpoint: '' },
  { id: 'routerai', label: 'RouterAI', endpoint: 'https://routerai.ru/api/v1' },
  { id: 'yandex', label: 'Yandex AI Studio', endpoint: 'https://ai.api.cloud.yandex.net/v1' },
  { id: 'compatible', label: 'Свой OpenAI-совместимый API', endpoint: '' },
]

export const initialSettings: AiSettings = { provider: 'demo', endpoint: '', model: '', apiKey: '', timeoutSeconds: 30 }

export const callDate = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
})

export function timecode(seconds: number) {
  const total = Math.max(0, Math.floor(seconds))
  const two = (value: number) => String(value).padStart(2, '0')
  const minutes = Math.floor(total / 60)
  return `${minutes >= 60 ? `${Math.floor(minutes / 60)}:` : ''}${two(minutes % 60)}:${two(total % 60)}`
}

// Replace these adapters when the transcription, analysis and chat services are connected.
export async function analyzeCall(_audio: Blob, _settings: AiSettings): Promise<AnalysisState> {
  return { status: 'unavailable' }
}

export async function askAboutCall(call: CallRecord, question: string, _settings: AiSettings) {
  if (call.analysis.status !== 'ready') {
    if (call.transcript?.length) return 'Подключите LLM в технических настройках, чтобы задать вопрос по записи.'
    return 'Для ответа по этой записи нужна расшифровка. Сейчас можно попробовать чат на демонстрационном звонке.'
  }

  const { summary, findings } = call.analysis.result
  if (/кратк|итог|суть|перескаж/i.test(question)) return summary
  if (/улучш|ответить|порекомендуй|совет/i.test(question)) {
    return 'Попросите клиента уточнить, какие устройства теряют связь. Затем согласуйте время следующего контакта и повторите его перед завершением разговора.'
  }
  if (/ошиб|наруш|замечан|проблем|момент/i.test(question)) {
    return findings.map(({ at, title, detail }) => `${timecode(at)} · ${title}. ${detail}`).join('\n\n')
  }
  return 'В демо доступны ответы об итогах звонка, замечаниях и вариантах ответа оператора. Для других вопросов понадобится подключение модели.'
}
