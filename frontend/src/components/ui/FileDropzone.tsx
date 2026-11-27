import { FileAudio2, FileImage, FileText, FileUp, X } from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import type { DragEvent, ReactNode } from 'react'
import { Button } from './Button'
import { cn } from './utils'

type FileDropzoneProps = {
  files: readonly File[]
  onFilesChange: (files: File[]) => void
  onReject?: (message: string) => void
  accept?: string
  hint?: ReactNode
  multiple?: boolean
  maxFiles?: number
  maxBytes?: number
  disabled?: boolean
  label?: string
}

export function fileKey(file: File) {
  return JSON.stringify([file.name, file.size, file.lastModified, file.type])
}

function acceptsFile(file: File, accept?: string) {
  if (!accept) return true
  const name = file.name.toLowerCase()
  const type = file.type.toLowerCase()
  return accept.toLowerCase().split(',').some((rule) => {
    const value = rule.trim()
    if (value.startsWith('.')) return name.endsWith(value)
    if (value.endsWith('/*')) return type.startsWith(value.slice(0, -1))
    return type === value
  })
}

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} Б`
  if (bytes < 1024 ** 2) return `${Math.round(bytes / 1024)} КБ`
  return `${(bytes / 1024 ** 2).toFixed(1)} МБ`
}

function FilePreview({ file }: { file: File }) {
  const [preview, setPreview] = useState<{ file: File; url: string }>()
  const image = file.type.startsWith('image/')
  const audio = file.type.startsWith('audio/')
  const video = file.type.startsWith('video/')

  useEffect(() => {
    if (!(image || audio || video)) return
    const url = URL.createObjectURL(file)
    setPreview({ file, url })
    return () => URL.revokeObjectURL(url)
  }, [file, image, audio, video])

  const url = preview?.file === file ? preview.url : undefined
  if (image && url) {
    return <img src={url} alt={`Предпросмотр ${file.name}`} className="size-12 shrink-0 rounded-lg object-cover" />
  }
  if (audio && url) {
    return <audio src={url} controls preload="metadata" aria-label={file.name} className="mt-2 h-9 w-full" />
  }
  if (video && url) {
    return <video src={url} controls preload="metadata" aria-label={file.name} className="mt-2 max-h-40 w-full rounded-lg bg-ink" />
  }
  return null
}

export function FileDropzone({
  files, onFilesChange, onReject, accept, hint, multiple = false, maxFiles = 12,
  maxBytes = 10 * 1024 ** 2, disabled = false, label = 'Выберите файл',
}: FileDropzoneProps) {
  const input = useRef<HTMLInputElement>(null)
  const dragDepth = useRef(0)
  const hintId = useId()
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')

  function addFiles(incoming: FileList | null) {
    if (disabled || !incoming?.length) return
    const next = multiple ? [...files] : []
    const known = new Set(next.map(fileKey))
    let problem = ''
    let added = 0

    for (const file of incoming) {
      if (known.has(fileKey(file))) continue
      if (!acceptsFile(file, accept)) {
        problem ||= `Формат файла «${file.name}» не поддерживается.`
        continue
      }
      if (file.size > maxBytes) {
        problem ||= `Файл «${file.name}» превышает лимит ${formatSize(maxBytes)}.`
        continue
      }
      if (next.length >= (multiple ? maxFiles : 1)) {
        problem ||= multiple ? `Можно выбрать до ${maxFiles} файлов.` : 'Можно выбрать один файл.'
        break
      }
      next.push(file)
      known.add(fileKey(file))
      added++
    }

    setError(problem)
    if (problem) onReject?.(problem)
    if (added) onFilesChange(next)
  }

  function onDragEnter(event: DragEvent<HTMLDivElement>) {
    if (!event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    dragDepth.current++
    if (!disabled) setDragging(true)
  }

  return (
    <div className="min-w-0 space-y-2">
      <div
        className={cn(
          'grid min-h-34 justify-items-center gap-2 rounded-xl border border-dashed px-4 py-4 text-center transition-colors',
          dragging && !disabled ? 'border-brand-ink bg-brand-soft' : 'border-brand-line bg-inset',
          disabled && 'opacity-65',
        )}
        onDragEnter={onDragEnter}
        onDragOver={(event) => {
          if (!event.dataTransfer.types.includes('Files')) return
          event.preventDefault()
          event.dataTransfer.dropEffect = disabled ? 'none' : 'copy'
        }}
        onDragLeave={() => {
          dragDepth.current = Math.max(0, dragDepth.current - 1)
          if (!dragDepth.current) setDragging(false)
        }}
        onDrop={(event) => {
          event.preventDefault()
          dragDepth.current = 0
          setDragging(false)
          addFiles(event.dataTransfer.files)
        }}
      >
        <span className="grid size-9 place-items-center rounded-lg bg-brand-soft text-brand-ink">
          <FileUp aria-hidden="true" className="size-[18px]" />
        </span>
        <div className="flex flex-wrap items-center justify-center gap-x-1.5 text-sm">
          <button
            type="button"
            disabled={disabled}
            aria-describedby={hintId}
            onClick={() => input.current?.click()}
            className="rounded-xs font-semibold text-brand-ink underline-offset-4 enabled:hover:underline"
          >
            {label}
          </button>
          <span className="text-muted">или перетащите сюда</span>
        </div>
        <p id={hintId} className="text-xs leading-relaxed text-muted">{hint ?? `До ${formatSize(maxBytes)} на файл`}</p>
        <input
          ref={input}
          type="file"
          hidden
          accept={accept}
          multiple={multiple}
          disabled={disabled}
          onChange={(event) => {
            addFiles(event.currentTarget.files)
            event.currentTarget.value = ''
          }}
        />
      </div>
      {error && <p role="alert" className="text-xs leading-relaxed text-error">{error}</p>}
      {files.length > 0 && (
        <ul aria-label="Выбранные файлы" className="space-y-2">
          {files.map((file) => {
            const photo = file.type.startsWith('image/')
            const Icon = photo ? FileImage : file.type.startsWith('audio/') ? FileAudio2 : FileText
            return (
              <li key={fileKey(file)} className="rounded-xl border border-line bg-surface p-2.5">
                <div className="flex items-center gap-2.5">
                  {photo && <FilePreview file={file} />}
                  {!photo && <Icon aria-hidden="true" className="size-5 shrink-0 text-brand-ink" />}
                  <div className="min-w-0 flex-1">
                    <p className="text-xs font-semibold wrap-anywhere">{file.name}</p>
                    <p className="mt-0.5 text-xs text-muted">{formatSize(file.size)}</p>
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="w-9 px-0"
                    aria-label={`Убрать ${file.name}`}
                    disabled={disabled}
                    onClick={() => {
                      setError('')
                      onFilesChange(files.filter((item) => fileKey(item) !== fileKey(file)))
                    }}
                  >
                    <X aria-hidden="true" className="size-4" />
                  </Button>
                </div>
                {!photo && <FilePreview file={file} />}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
