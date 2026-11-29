export type Speaker = 'Оператор' | 'Клиент'
export type Emotion = 'спокойно' | 'напряжённо' | 'нейтрально'

export type Utterance = {
  at: number
  end: number
  speaker: Speaker
  text: string
  emotion?: Emotion
  issue?: string
}

type Finding = { title: string; detail: string; at: number }

export type CallAnalysis = {
  summary: string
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
  converted?: boolean
  demo?: boolean
  transcript?: Utterance[] | null
  operatorId?: string | null
  operatorName?: string | null
  priorityScore?: number | null
  analysis: AnalysisState
}

export const callDate = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
})

export function timecode(seconds: number) {
  const total = Math.max(0, Math.floor(seconds))
  const two = (value: number) => String(value).padStart(2, '0')
  const minutes = Math.floor(total / 60)
  return `${minutes >= 60 ? `${Math.floor(minutes / 60)}:` : ''}${two(minutes % 60)}:${two(total % 60)}`
}

// This bounded helper never contacts a model or pretends to analyze a recording.
// Real call chat and stage execution live in workspace-api.ts.
export async function askAboutCall(call: CallRecord, question: string) {
  if (!call.demo || call.analysis.status !== 'ready') return 'Локальные ответы доступны только для синтетического демо.'

  const { summary, findings } = call.analysis.result
  if (/кратк|итог|суть|перескаж/i.test(question)) return summary
  if (/улучш|ответить|порекомендуй|совет/i.test(question)) {
    return 'Попросите клиента уточнить, какие устройства теряют связь. Затем согласуйте время следующего контакта и повторите его перед завершением разговора.'
  }
  if (/ошиб|наруш|замечан|проблем|момент/i.test(question)) {
    return findings.map(({ at, title, detail }) => `${timecode(at)} · ${title}. ${detail}`).join('\n\n')
  }
  return 'В локальном демо доступны готовые ответы об итогах звонка, замечаниях и вариантах ответа оператора. Это не ответ AI-сервиса.'
}
