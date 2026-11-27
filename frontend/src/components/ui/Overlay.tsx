import { X } from 'lucide-react'
import { useEffect, useId, useRef } from 'react'
import type { ReactNode } from 'react'
import { Button } from './Button'
import { cn } from './utils'

type OverlayProps = {
  open: boolean
  onClose: () => void
  title: string
  children: ReactNode
}

function Overlay({ open, onClose, title, children, drawer }: OverlayProps & { drawer?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  const titleId = useId()

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    if (!open && dialog.open) dialog.close()
    return () => { if (dialog.open) dialog.close() }
  }, [open])

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onClick={(event) => { if (event.target === event.currentTarget) onClose() }}
      onCancel={(event) => { event.preventDefault(); onClose() }}
      className={cn(
        'border border-line bg-surface p-0 text-ink shadow-2xl backdrop:bg-graphite-deep/65',
        drawer
          ? 'inset-y-0 end-0 start-auto m-0 h-dvh max-h-dvh w-full max-w-md rounded-s-2xl'
          : 'm-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg rounded-2xl',
      )}
    >
      <div className="min-h-full p-5 sm:p-6">
        <header className="mb-5 flex items-start justify-between gap-4">
          <h2 id={titleId} className="min-w-0 font-display text-2xl leading-tight font-bold wrap-anywhere">{title}</h2>
          <Button size="sm" variant="ghost" aria-label="Закрыть" className="w-9 px-0" onClick={onClose}>
            <X aria-hidden="true" className="size-5" />
          </Button>
        </header>
        {open && children}
      </div>
    </dialog>
  )
}

export function Modal(props: OverlayProps) {
  return <Overlay {...props} />
}

export function Drawer(props: OverlayProps) {
  return <Overlay {...props} drawer />
}
