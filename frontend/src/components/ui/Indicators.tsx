import type { LucideIcon } from 'lucide-react'
import type { ComponentPropsWithoutRef, ReactNode } from 'react'
import { Card } from './Card'
import { cn } from './utils'

const tones = {
  success: 'bg-success-soft text-success',
  warning: 'bg-warning-soft text-warning',
  error: 'bg-error-soft text-error',
  info: 'bg-info-soft text-info',
  neutral: 'bg-page text-muted',
  'on-dark': 'bg-white/10 text-white',
}

export function Badge({
  variant = 'neutral', className, ...props
}: ComponentPropsWithoutRef<'span'> & { variant?: keyof typeof tones }) {
  return (
    <span
      className={cn('inline-flex w-fit items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold whitespace-nowrap', tones[variant], className)}
      {...props}
    />
  )
}

export function MetricCard({
  label, value, detail, icon: Icon,
}: { label: string; value: ReactNode; detail?: ReactNode; icon?: LucideIcon }) {
  return (
    <Card className="flex items-start justify-between gap-3 p-5" aria-label={label}>
      <div className="min-w-0">
        <p className="text-sm font-semibold text-muted">{label}</p>
        <p className="mt-2 font-display text-3xl font-bold tracking-tight tabular-nums">{value}</p>
        {detail && <p className="mt-1 text-xs leading-relaxed text-muted">{detail}</p>}
      </div>
      {Icon && (
        <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-brand-soft text-brand-ink">
          <Icon aria-hidden="true" className="size-[18px]" />
        </span>
      )}
    </Card>
  )
}

export function Skeleton({ className, ...props }: ComponentPropsWithoutRef<'div'>) {
  return <div {...props} aria-hidden="true" className={cn('animate-pulse rounded-lg bg-brand-soft motion-reduce:animate-none', className)} />
}
