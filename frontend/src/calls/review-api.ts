// Local annotation model for the synthetic demo only. Real recordings use
// workspace-api.ts; the local backend has no legacy review HTTP endpoints.
import demo from './demo-call.json'

export type ReviewFinding = { id: string; phrase: number; kind: 'error' | 'opportunity'; severity: string; at: number; end: number; title: string; detail: string; improvement: string; suggestedReply?: string }
export type TranscriptRange = { phrase: number; start: number; end: number; text: string }
export type TranscriptMark = { id: string; ranges: TranscriptRange[] }
export type AnnotationEdit = { action: 'add_mark'; ranges: TranscriptRange[] }
  | { action: 'remove_mark' | 'dismiss_finding' | 'restore_finding'; id: string }
export type Review = {
  summary: string; findings: ReviewFinding[]; dismissedFindings: ReviewFinding[]; marks: TranscriptMark[]
}

export function createDemoReview(): Review {
  return {
    summary: demo.summary, dismissedFindings: [], marks: [],
    findings: demo.findings.map((item, index) => ({ ...item, kind: item.kind as 'error', id: `demo-${index}`,
      at: demo.transcript[item.phrase].at, end: demo.transcript[item.phrase].end })),
  }
}

export function editDemoAnnotations(review: Review, edit: AnnotationEdit): Review {
  if (edit.action === 'add_mark') return { ...review, marks: [...review.marks, { id: crypto.randomUUID(), ranges: edit.ranges }] }
  if (edit.action === 'remove_mark') return { ...review, marks: review.marks.filter(mark => mark.id !== edit.id) }
  if (edit.action === 'dismiss_finding') return { ...review,
    findings: review.findings.filter(item => item.id !== edit.id),
    dismissedFindings: [...review.dismissedFindings, ...review.findings.filter(item => item.id === edit.id)],
  }
  return { ...review, findings: [...review.findings, ...review.dismissedFindings.filter(item => item.id === edit.id)],
    dismissedFindings: review.dismissedFindings.filter(item => item.id !== edit.id) }
}
