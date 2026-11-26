import { ChevronDown } from 'lucide-react'
import type { ComponentPropsWithRef } from 'react'
import { cn } from './utils'

const control = 'w-full min-w-0 rounded-xl border border-line bg-surface px-3.5 text-sm text-ink placeholder:text-muted/75 disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-error'

export function Input({ className, ...props }: ComponentPropsWithRef<'input'>) {
  return <input className={cn(control, 'min-h-11', className)} {...props} />
}

export function Textarea({ className, ...props }: ComponentPropsWithRef<'textarea'>) {
  return <textarea className={cn(control, 'block resize-y py-3 leading-relaxed', className)} {...props} />
}

export function Select({ className, ...props }: ComponentPropsWithRef<'select'>) {
  return (
    <div className="relative min-w-0">
      <select className={cn(control, 'min-h-11 appearance-none pe-9', className)} {...props} />
      <ChevronDown aria-hidden="true" className="pointer-events-none absolute end-3 top-1/2 size-4 -translate-y-1/2 text-muted" />
    </div>
  )
}
