export type Operator = { id: string; name: string; email: string }
export type ReviewFinding = { kind: 'error' | 'opportunity'; severity: string; at: number; end: number; title: string; detail: string; improvement: string }
export type Draft = { operatorId: string | null; summary: string; subject: string; body: string }
export type Review = Draft & { priorityScore: number | null; findings: ReviewFinding[]; delivery: string | null }
export type ReviewWorkspace = { review: Review; operators: Operator[]; aiConfigured: boolean; mailConfigured: boolean }
export type ChatAction = 'question' | 'summary' | 'feedback' | 'review'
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

export const importOperators = (csv: string) => request<Operator[]>('/operators/import', 'POST', { csv })
export const getReview = (id: string) => request<ReviewWorkspace>(`/calls/${encodeURIComponent(id)}`)
export const saveReview = (id: string, draft: Draft) => request<Review>(`/calls/${encodeURIComponent(id)}`, 'PUT', draft)
export const sendFeedback = (id: string) => request<Review>(`/calls/${encodeURIComponent(id)}/send`, 'POST')
export const reviewChat = (id: string, action: ChatAction, message: string, history: ChatLine[], router?: RouterCredentials) =>
  request<ChatResult>(`/calls/${encodeURIComponent(id)}/chat`, 'POST', { action, message, history: history.slice(-12), router })
