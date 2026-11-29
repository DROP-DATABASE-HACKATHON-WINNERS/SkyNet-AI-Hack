import { Badge, Card } from '../components/ui'
import { timecode } from './call-data'
import { categoryLabels, findingCategory } from './workspace-api'
import type { Workspace, WorkspaceFinding, WorkspaceResult, WorkspaceSegment } from './workspace-api'

export const knownTime = (value: number | null | undefined): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0
export const segmentElementId = (id: string) => `workspace-segment-${encodeURIComponent(id)}`
export const decisionLabels = { accept: 'Принято', edit: 'Исправлено', reject: 'Отклонено' }

type WordRange = { segmentId: string; wordId: number; start: number; end: number }
function sourceWords(result: WorkspaceResult): WordRange[] {
  let wordId = 0
  return result.segments.flatMap(segment => {
    const chars = Array.from(segment.text)
    return (segment.words ?? []).flatMap(word => {
      // Match the backend's global source-word ordinals, including gaps.
      const id = wordId++
      const start = word.char_start, end = word.char_end
      return typeof start === 'number' && typeof end === 'number'
        && Number.isInteger(start) && Number.isInteger(end) && start >= 0 && start < end && end <= chars.length
        && chars.slice(start, end).join('') === word.text
        ? [{ segmentId: segment.id, wordId: id, start, end }] : []
    })
  })
}

function rangesFor(segment: WorkspaceSegment, finding: WorkspaceFinding, words: WordRange[]) {
  return words.filter(word => word.segmentId === segment.id && finding.spans?.some(([first, last]) =>
    Number.isInteger(first) && Number.isInteger(last) && first >= 0 && first <= word.wordId && word.wordId <= last))
}

function annotatedText(segment: WorkspaceSegment, findings: WorkspaceFinding[], words: WordRange[]) {
  const chars = Array.from(segment.text)
  const annotations = findings.flatMap(finding => rangesFor(segment, finding, words).map(range => ({ ...range, finding })))
  const edges = [...new Set([0, chars.length, ...annotations.flatMap(range => [range.start, range.end])])].sort((a, b) => a - b)
  return edges.slice(0, -1).map((start, index) => {
    const end = edges[index + 1]
    const covered = annotations.filter(range => range.start <= start && end <= range.end)
    const part = chars.slice(start, end).join('')
    return covered.length ? <mark className="phrase-mark" key={start}
      aria-label={`Фрагмент замечания: ${covered.map(item => item.finding.text).join('; ')}. ${part}`}>{part}</mark> : part
  })
}

export function WorkspaceTranscript({ result, decisions, focused, onJump }: {
  result: WorkspaceResult | null; decisions: Workspace['decisions']; focused: string[]; onJump: (seconds: number) => void
}) {
  const words = result ? sourceWords(result) : []
  return <Card className="call-section" aria-labelledby="workspace-transcript-title">
    <div className="section-title"><h2 id="workspace-transcript-title">3. Весь диалог</h2></div>
    <p className="text-sm text-muted">Исходный порядок и текст сохранены. Замечания видны сразу; точные слова выделяются только при проверенном соответствии серверных диапазонов исходному тексту. Иначе основанием служит вся реплика. Неизвестные эмоции, роли и время не восстанавливаются догадкой.</p>
    {result?.segments.length ? <div className="transcript-prose">{result.segments.map(segment => {
      const findings = result.findings.filter(finding => finding.segmentIds?.includes(segment.id) || segment.findingIds?.includes(finding.id))
      const unresolved = (segment.findingIds ?? []).filter(id => !findings.some(finding => finding.id === id))
      const score = segment.emotionScore ?? segment.emotion
      const emotion = typeof score === 'number' && Number.isFinite(score) ? `Эмоция: ${score}` : 'Эмоция: неизвестна'
      return <div id={segmentElementId(segment.id)} tabIndex={-1} key={segment.id}
        className={`transcript-turn workspace-evidence${findings.length || unresolved.length ? ' evidence-annotated' : ''}${focused.includes(segment.id) ? ' evidence-focused' : ''}`}>
        <div className="turn-byline">
          <span className="speaker">{segment.speaker === 'operator' ? 'Оператор' : segment.speaker === 'customer' ? 'Клиент' : segment.speaker === 'unknown' || !segment.speaker ? 'Роль не определена' : segment.speaker}</span>
          {knownTime(segment.startMs) ? <button type="button" className="time-chip"
            aria-label={`Прослушать реплику с ${timecode(segment.startMs / 1000)}`}
            onClick={() => { if (knownTime(segment.startMs)) onJump(segment.startMs / 1000) }}>{timecode(segment.startMs / 1000)}</button>
            : <span className="text-xs text-muted">Время не определено</span>}
          <span className="text-xs text-muted" aria-label={`${emotion}${segment.emotionReason ? `. ${segment.emotionReason}` : ''}`}>{emotion}</span>
        </div>
        <p className="turn-text whitespace-pre-wrap">{annotatedText(segment, findings, words)}</p>
        {findings.length > 0 && <ul className="grid gap-2 mt-2" aria-label="Замечания к исходной реплике">{findings.map(finding => {
          const decision = decisions.filter(item => item.resultVersion === result.version && item.findingId === finding.id).at(-1)
          return <li key={finding.id} className="text-sm workspace-inline-finding">
            <div className="flex flex-wrap gap-2 items-center"><Badge variant={decision?.decision === 'reject' ? 'neutral' : 'error'}>{categoryLabels[findingCategory(finding)]}</Badge>
              <span>{decision ? decisionLabels[decision.decision] : 'Не рассмотрено'}</span>
              <span className="text-muted">{rangesFor(segment, finding, words).length ? 'Точные слова выделены' : 'Основание: вся реплика · точный диапазон не передан или не подтверждён'}</span>
            </div><p className="whitespace-pre-wrap">{finding.text}</p>
          </li>
        })}</ul>}
        {unresolved.map(id => <p key={id} className="text-sm text-warning">Ссылка на замечание {id}: описание не передано сервером.</p>)}
      </div>
    })}</div> : <p className="text-sm text-muted">{result ? 'Исходные реплики в доступном результате не переданы.' : 'Диалог появится после публикации результата обработки.'} Пустой текст не означает, что разговор отсутствовал.</p>}
  </Card>
}
