import type { ComponentPropsWithoutRef, ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { useId } from 'react'
import { cn } from './utils'

export function Container({ className, ...props }: ComponentPropsWithoutRef<'div'>) {
  return <div className={cn('mx-auto w-full max-w-7xl px-4 sm:px-8 lg:px-10', className)} {...props} />
}

export function Masthead({ brand, children }: { brand: ReactNode; children?: ReactNode }) {
  return (
    <header className="masthead border-b">
      <Container className="flex min-h-19 flex-wrap items-center justify-between gap-x-6 gap-y-3 py-3">
        {brand}
        {children}
      </Container>
    </header>
  )
}

export function Hero({ label, title, description, actions }: {
  label?: string
  title: string
  description?: string
  actions?: ReactNode
}) {
  const titleId = useId()

  return (
    <section className="skynet-hero relative isolate overflow-hidden" aria-labelledby={titleId}>
      <div className="hero-signal" aria-hidden="true"><span /><span /><span /></div>
      <Container className="relative flex flex-wrap items-end justify-between gap-x-10 gap-y-5 py-8 sm:py-12 lg:py-14">
        <div className="min-w-0">
          {label && <p className="mb-3 text-sm font-bold text-brand">{label}</p>}
          <h1 id={titleId} className="font-display text-[clamp(2.25rem,5.3vw,4.35rem)] leading-[1.08] font-extrabold tracking-[-.05em] wrap-break-word">{title}</h1>
          {description && <p className="hero-description mt-3 max-w-xl text-base leading-relaxed sm:mt-4 sm:text-lg">{description}</p>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </Container>
    </section>
  )
}

export function EmptyState({ icon: Icon, title, description, className }: {
  icon?: LucideIcon
  title: string
  description?: string
  className?: string
}) {
  return (
    <div className={cn('grid min-h-48 place-items-center rounded-xl border border-dashed border-line bg-inset p-5 text-center', className)}>
      <div>
        {Icon && (
          <span className="mx-auto mb-3 grid size-12 place-items-center rounded-lg bg-brand-soft text-brand-ink">
            <Icon aria-hidden="true" className="size-5" />
          </span>
        )}
        <p className="text-base font-bold">{title}</p>
        {description && <p className="mt-1 text-sm text-muted">{description}</p>}
      </div>
    </div>
  )
}

export function CodeBlock({ className, ...props }: ComponentPropsWithoutRef<'pre'>) {
  return <pre className={cn('max-h-80 overflow-auto rounded-xl border border-line bg-inset p-4 font-mono text-sm leading-relaxed wrap-anywhere whitespace-pre-wrap', className)} {...props} />
}
