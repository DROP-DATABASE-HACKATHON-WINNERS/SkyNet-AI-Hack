import { AudioLines } from 'lucide-react'
import { RouteLink } from '../routes'
import { RecordingUpload } from './RecordingUpload'
import type { OperatorIdentity } from './recordings-api'

export function TranscriptionPage({ available, onAdd }: {
  available: boolean; onAdd: (file: File, operator?: OperatorIdentity) => Promise<void>
}) {
  return <section className="mx-auto w-full max-w-4xl space-y-6">
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <p className="mb-2 flex items-center gap-2 text-sm font-bold text-brand"><AudioLines className="size-4" aria-hidden="true" />Блок 1</p>
        <h1 className="font-display text-3xl font-extrabold tracking-tight">Транскрибация звонка</h1>
        <p className="mt-2 max-w-2xl text-sm leading-relaxed text-muted">Сохраните аудио: новая запись автоматически ставится на обработку, даже без оператора. Карточка сама обновляет очередь, состояние и результат — запускать транскрипцию вручную не нужно. Выполнение требует настроенного worker; сохранение аудио само по себе не означает готовую расшифровку.</p>
      </div>
      <RouteLink href="/calls" className="call-breadcrumb">Вернуться в журнал</RouteLink>
    </div>
    <div className="space-y-4 rounded-2xl border border-line bg-white p-5 shadow-sm"><RecordingUpload available={available} onAdd={onAdd} /></div>
  </section>
}
