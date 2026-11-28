import { Download, Pause, Play, RotateCcw, RotateCw, Volume2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import type { CSSProperties, RefObject } from 'react'
import { Button, Select } from '../components/ui'
import { makeWaveform } from './audio'
import { timecode } from './call-data'
import type { CallRecord } from './call-data'

export function CallPlayer({ call, audio, position, onPosition, error, onError }: {
  call: CallRecord
  audio: RefObject<HTMLAudioElement | null>
  position: number
  onPosition: (seconds: number) => void
  error: string
  onError: (message: string) => void
}) {
  const [duration, setDuration] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [speed, setSpeed] = useState(1)
  const [peaks, setPeaks] = useState<number[]>([])
  const [waveError, setWaveError] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    void fetch(call.audio, { signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error('Audio unavailable')
        return response.arrayBuffer()
      })
      .then((data) => makeWaveform(data))
      .then((wave) => { if (!controller.signal.aborted) setPeaks(wave) })
      .catch(() => { if (!controller.signal.aborted) setWaveError(true) })
    return () => controller.abort()
  }, [call.audio])

  function seek(seconds: number) {
    if (!audio.current || !duration) return
    audio.current.currentTime = Math.max(0, Math.min(duration, seconds))
    onPosition(audio.current.currentTime)
  }

  function togglePlayback() {
    const element = audio.current
    if (!element) return
    if (!element.paused) element.pause()
    else void element.play().catch(() => onError('Не удалось воспроизвести запись.'))
  }

  const progress = duration ? position / duration * 100 : 0

  return (
    <section className="call-player" aria-label="Аудиозапись">
      <audio
        ref={audio} src={call.audio} preload="metadata"
        onDurationChange={(event) => {
          const seconds = event.currentTarget.duration
          setDuration(Number.isFinite(seconds) ? seconds : 0)
        }}
        onTimeUpdate={(event) => onPosition(event.currentTarget.currentTime)}
        onPlaying={() => { setPlaying(true); onError('') }}
        onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)}
        onError={() => onError('Не удалось загрузить аудиозапись.')}
      />
      <div className="player-top">
        <div className="flex min-w-0 items-center gap-2">
          <Volume2 className="size-4 shrink-0 text-brand-hover" aria-hidden="true" />
          <span className="break-all text-sm font-semibold">{call.fileName}</span>
        </div>
        <a className="player-download" download={call.fileName} href={call.audio} aria-label="Скачать запись в MP3" title="Скачать MP3">
          <Download className="size-4" aria-hidden="true" />
        </a>
      </div>
      <div className="waveform" style={{ '--played': `${progress}%` } as CSSProperties}>
        {peaks.length > 0 && (
          <div className="wave-bars" aria-hidden="true">
            {peaks.map((peak, index) => (
              <span key={index} style={{ height: `${peak * 100}%` }} className={index / peaks.length * 100 < progress ? 'played' : ''} />
            ))}
          </div>
        )}
        <input
          type="range" className="wave-slider" min={0} max={duration || 1} step="any"
          value={Math.min(position, duration)} disabled={!duration}
          aria-label="Позиция воспроизведения" aria-valuetext={`${timecode(position)} из ${timecode(duration)}`}
          onChange={(event) => seek(event.currentTarget.valueAsNumber)}
          onKeyDown={(event) => {
            const direction = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[event.key]
            if (direction === undefined) return
            event.preventDefault()
            seek(position + direction * 5)
          }}
          onPointerUp={() => {
            if (audio.current?.paused) void audio.current.play().catch(() => onError('Не удалось воспроизвести запись.'))
          }}
        />
      </div>
      {waveError && !error && <p className="mb-2 text-sm text-white/75">Волна недоступна. Используйте ползунок для перемотки.</p>}
      <div className="player-controls">
        <div className="flex items-center gap-1.5">
          <Button variant="on-dark" size="sm" className="player-icon" aria-label="Назад на 10 секунд" disabled={!duration} onClick={() => seek(position - 10)}>
            <RotateCcw className="size-4" aria-hidden="true" /><span aria-hidden="true">10</span>
          </Button>
          <Button className="player-play" aria-label={playing ? 'Пауза' : 'Воспроизвести'} disabled={!duration} onClick={togglePlayback}>
            {playing ? <Pause className="size-5" aria-hidden="true" /> : <Play className="size-5" aria-hidden="true" />}
          </Button>
          <Button variant="on-dark" size="sm" className="player-icon" aria-label="Вперёд на 10 секунд" disabled={!duration} onClick={() => seek(position + 10)}>
            <RotateCw className="size-4" aria-hidden="true" /><span aria-hidden="true">10</span>
          </Button>
        </div>
        <span className="player-time">{timecode(position)} <span>/ {duration ? timecode(duration) : '—'}</span></span>
        <Select aria-label="Скорость воспроизведения" value={speed} onChange={(event) => {
          const rate = Number(event.currentTarget.value)
          setSpeed(rate)
          if (audio.current) audio.current.playbackRate = rate
        }}>
          {[1, 1.25, 1.5, 2].map((rate) => <option value={rate} key={rate}>{rate}×</option>)}
        </Select>
      </div>
      {error && <p className="mt-3 text-sm text-[#ffd7d7]" role="alert">{error}</p>}
    </section>
  )
}
