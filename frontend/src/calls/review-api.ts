// Annotation types shared with the explicitly local, synthetic demo only.
export type ReviewFinding = { id: string; phrase: number; kind: 'error' | 'opportunity'; severity: string; at: number; end: number; title: string; detail: string; improvement: string }
export type TranscriptRange = { phrase: number; start: number; end: number; text: string }
export type TranscriptMark = { id: string; ranges: TranscriptRange[] }
export type AnnotationEdit = { action: 'add_mark'; ranges: TranscriptRange[] }
  | { action: 'remove_mark' | 'dismiss_finding' | 'restore_finding'; id: string }
export type Review = {
  summary: string; body: string; findings: ReviewFinding[]; dismissedFindings: ReviewFinding[]; marks: TranscriptMark[]
}
