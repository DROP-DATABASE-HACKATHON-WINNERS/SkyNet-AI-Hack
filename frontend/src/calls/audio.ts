export const MAX_AUDIO_BYTES = 30 * 1024 ** 2
const encodingRate = 44100
const previewRate = 8000

function decodeAudio(data: ArrayBuffer, sampleRate = previewRate) {
  return new OfflineAudioContext(2, 1, sampleRate).decodeAudioData(data)
}

export async function makeWaveform(data: ArrayBuffer, bars = 104) {
  const audio = await decodeAudio(data)
  const channels = Array.from({ length: audio.numberOfChannels }, (_, index) => audio.getChannelData(index))
  const peaks = Array.from({ length: bars }, (_, index) => {
    const start = Math.floor(index * audio.length / bars)
    const end = Math.floor((index + 1) * audio.length / bars)
    const stride = Math.max(1, Math.floor((end - start) / 900))
    let peak = 0
    for (const channel of channels) {
      for (let frame = start; frame < end; frame += stride) {
        peak = Math.max(peak, Math.abs(channel[frame]))
      }
    }
    return peak
  })

  const loudest = Math.max(0.01, ...peaks)
  return peaks.map((peak) => 0.07 + 0.93 * Math.sqrt(peak / loudest))
}

async function encodeMp3(audio: AudioBuffer): Promise<Blob> {
  const channels = Array.from({ length: Math.min(2, audio.numberOfChannels) }, (_, index) => audio.getChannelData(index).slice())
  const worker = new Worker(new URL('./mp3.worker.ts', import.meta.url), { type: 'module' })

  try {
    return await new Promise<Blob>((resolve, reject) => {
      worker.onmessage = (event: MessageEvent<{ mp3?: Blob }>) => {
        if (event.data.mp3) resolve(event.data.mp3)
        else reject(new Error('Не удалось преобразовать WAV в MP3.'))
      }
      worker.onerror = () => reject(new Error('Не удалось запустить конвертер WAV.'))
      worker.onmessageerror = () => reject(new Error('Не удалось получить результат конвертации.'))
      worker.postMessage({ channels, sampleRate: audio.sampleRate }, channels.map((channel) => channel.buffer))
    })
  } finally {
    worker.terminate()
  }
}

export async function prepareRecording(file: File) {
  const converted = /\.wav$/i.test(file.name)
  const decoded = await decodeAudio(await file.arrayBuffer(), converted ? encodingRate : previewRate).catch(() => {
    throw new Error('Не удалось открыть аудио. Проверьте, что файл содержит запись в формате MP3 или WAV.')
  })
  const blob = converted ? await encodeMp3(decoded) : file
  return { blob, converted, duration: decoded.duration, fileName: file.name.replace(/\.wav$/i, '.mp3') }
}
