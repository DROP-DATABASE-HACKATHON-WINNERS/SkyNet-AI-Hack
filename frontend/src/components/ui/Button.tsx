import { LoaderCircle } from 'lucide-react'
import type { ComponentPropsWithRef } from 'react'
import { cn } from './utils'

const variants = {
  primary: 'border-brand bg-brand text-graphite-deep enabled:hover:border-brand-hover enabled:hover:bg-brand-hover',
  secondary: 'border-transparent bg-brand-soft text-brand-ink enabled:hover:border-brand-line',
  outline: 'border-line bg-surface text-ink enabled:hover:border-brand-line enabled:hover:bg-inset',
  ghost: 'border-transparent text-muted enabled:hover:bg-brand-soft enabled:hover:text-brand-ink',
  danger: 'border-error bg-error text-white enabled:hover:brightness-90',
  'on-dark': 'border-white/25 bg-graphite-deep/60 text-white enabled:hover:border-brand-hover enabled:hover:bg-graphite-deep',
}

const sizes = {
  sm: 'min-h-10 px-3 text-sm',
  md: 'min-h-11 px-4 text-sm',
  lg: 'min-h-12 px-5 text-sm',
}

type ButtonProps = ComponentPropsWithRef<'button'> & {
  variant?: keyof typeof variants
  size?: keyof typeof sizes
  loading?: boolean
}

export function Button({
  variant = 'primary', size = 'md', loading = false, disabled, type = 'button', className, children, ...props
}: ButtonProps) {
  return (
    <button
      {...props}
      type={type}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={cn(
        'inline-flex max-w-full shrink-0 items-center justify-center gap-2 rounded-lg border text-center font-bold transition-colors disabled:cursor-not-allowed disabled:opacity-60',
        variants[variant], sizes[size], className,
      )}
    >
      {loading && <LoaderCircle aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />}
      {children}
    </button>
  )
}
