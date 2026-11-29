import type { CallRecord, Utterance } from './call-data'
import demo from './demo-call.json'

export const demoCall: CallRecord = {
  id: 'demo',
  title: 'Интернет периодически пропадает',
  date: '2026-11-28T11:24:00+03:00',
  fileName: 'demo-call.mp3',
  audio: `${import.meta.env.BASE_URL}demo-call.mp3?v=${demo.version}`,
  duration: demo.duration,
  operatorName: 'Ирина (демо)',
  demo: true,
  analysis: {
    status: 'ready',
    result: {
      summary: demo.summary,
      findings: demo.findings.map(({ title, detail, phrase }) => ({ title, detail, at: demo.transcript[phrase].at })),
      transcript: demo.transcript as Utterance[],
    },
  },
}
