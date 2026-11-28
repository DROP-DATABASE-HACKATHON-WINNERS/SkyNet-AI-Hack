import { Mp3Encoder } from '@breezystack/lamejs'

function pcm16(samples: Float32Array, start: number, end: number) {
  const pcm = new Int16Array(end - start)
  for (let frame = start; frame < end; frame++) {
    const value = Math.max(-1, Math.min(1, samples[frame]))
    pcm[frame - start] = value * (value < 0 ? 32768 : 32767)
  }
  return pcm
}

self.onmessage = ({ data }: MessageEvent<{ channels: Float32Array[]; sampleRate: number }>) => {
  const { channels, sampleRate } = data
  try {
    const [left, right] = channels
    const encoder = new Mp3Encoder(channels.length, sampleRate, 128)
    const chunks: BlobPart[] = []
    const frameSize = 1152
    for (let start = 0; start < left.length; start += frameSize) {
      const end = Math.min(start + frameSize, left.length)
      const first = pcm16(left, start, end)
      const second = right ? pcm16(right, start, end) : first
      const chunk = encoder.encodeBuffer(first, second)
      if (chunk.length) chunks.push(new Uint8Array(chunk))
    }
    chunks.push(new Uint8Array(encoder.flush()))
    self.postMessage({ mp3: new Blob(chunks, { type: 'audio/mpeg' }) })
  } catch {
    self.postMessage({})
  }
}
