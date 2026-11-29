export type Operator = { id: string; name: string; email: string | null }
export type ReviewFinding = { id: string; phrase: number; kind: 'error' | 'opportunity'; severity: string; at: number; end: number; title: string; detail: string; improvement: string; suggestedReply?: string }
export type TranscriptRange = { phrase: number; start: number; end: number; text: string }
export type TranscriptMark = { id: string; ranges: TranscriptRange[] }
export type AnnotationEdit = { action: 'add_mark'; ranges: TranscriptRange[] }
  | { action: 'remove_mark' | 'dismiss_finding' | 'restore_finding'; id: string }
export type Draft = {
  operatorId: string | null; demoRecipient: string | null; summary: string; subject: string; body: string
  mailNote: string; corrections: Record<string, string>
}
export type Review = Draft & {
  priorityScore: number | null; findings: ReviewFinding[]; dismissedFindings: ReviewFinding[];
  marks: TranscriptMark[]; delivery: string | null
}
export type ReviewWorkspace = { review: Review; operators: Operator[]; aiConfigured: boolean; mailConfigured: boolean; requiresMailProfile: boolean }
export type MailSettings = {
  provider: '' | 'yandex' | 'mailru'; sender: string; name: string; replyTo: string; signature: string; password: string
}
export const emptyMailSettings: MailSettings = { provider: '', sender: '', name: '', replyTo: '', signature: '', password: '' }
const mailSettingsKey = 'skynet-mail-settings'

export function readMailSettings(): MailSettings {
  try {
    const saved = JSON.parse(localStorage.getItem(mailSettingsKey) ?? 'null')
    if (!saved || !['', 'yandex', 'mailru'].includes(saved.provider)) return emptyMailSettings
    const { provider, sender, name, replyTo, signature } = saved
    return [sender, name, replyTo, signature].every(value => typeof value === 'string')
      ? { provider, sender, name, replyTo, signature, password: '' } : emptyMailSettings
  } catch {
    return emptyMailSettings
  }
}

export function rememberMailSettings({ provider, sender, name, replyTo, signature }: MailSettings) {
  localStorage.setItem(mailSettingsKey, JSON.stringify({ provider, sender, name, replyTo, signature }))
}
export type ChatAction = 'question' | 'summary' | 'feedback' | 'review' | 'corrections'
export type RouterCredentials = { model: string; apiKey: string }
type ChatLine = { role: 'user' | 'assistant'; text: string }
type ChatResult = { answer: string; summary: string; subject: string; body: string; review?: Review }

async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(`/api/review${path}`, {
    method, headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Не удалось завершить действие.')
  return data
}

export const importOperators = (text: string) => request<Operator[]>('/operators/import', 'POST', { text })
export const getReview = (id: string) => request<ReviewWorkspace>(`/calls/${encodeURIComponent(id)}`)
export const saveReview = (id: string, draft: Draft) => request<Review>(`/calls/${encodeURIComponent(id)}`, 'PUT', draft)
export const editReviewAnnotations = (id: string, edit: AnnotationEdit) =>
  request<Review>(`/calls/${encodeURIComponent(id)}/annotations`, 'PATCH', edit)
export const feedbackReportUrl = (id: string) => `/api/review/calls/${encodeURIComponent(id)}/report.pdf`
export const sendFeedback = (id: string, mail: MailSettings, includeAudio: boolean) => request<Review>(
  `/calls/${encodeURIComponent(id)}/send`, 'POST',
  { includeAudio, mail: mail.provider && mail.password ? { ...mail, replyTo: mail.replyTo.trim() || null } : undefined },
)
export const reviewChat = (id: string, action: ChatAction, message: string, history: ChatLine[], router?: RouterCredentials, persistSummary = false) =>
  request<ChatResult>(`/calls/${encodeURIComponent(id)}/chat`, 'POST', { action, message, history: history.slice(-12), router, persistSummary })
