import type { CallRecord } from './call-data'
import { demoTranscript } from './demo-transcript'

const details: Record<string, string> = {
  'Совет дан до уточнения проблемы': 'Следовало уточнить, когда начались обрывы, на всех ли устройствах они возникают и что клиент уже пробовал.',
  'Не согласован срок обратной связи': 'Клиент прямо спросил о сроке. Оператор завершил звонок без ответа на этот вопрос.',
}

export const demoCall: CallRecord = {
  id: 'demo',
  title: 'Интернет периодически пропадает',
  date: '2026-11-28T11:24:00+03:00',
  fileName: 'demo-call.mp3',
  audio: `${import.meta.env.BASE_URL}demo-call.mp3`,
  duration: 28.74,
  operatorName: 'Ирина (демо)',
  demo: true,
  analysis: {
    status: 'ready',
    result: {
      summary: 'Клиент сообщил о повторяющихся обрывах связи. Оператор предложил перезагрузку и передал обращение в технический отдел. Срок обратной связи остался открытым.',
      findings: demoTranscript.flatMap(({ at, issue }) => issue ? [{ title: issue, detail: details[issue], at }] : []),
      transcript: demoTranscript,
    },
  },
}
