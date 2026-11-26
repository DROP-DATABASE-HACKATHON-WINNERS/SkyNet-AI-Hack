import { LoaderCircle } from 'lucide-react'
import type { ComponentPropsWithRef } from 'react'
import { cn } from './utils'

const variants = {
  primary: 'border-wine bg-wine text-white enabled:hover:border-wine-deep enabled:hover:bg-wine-deep',
  secondary: 'border-transparent bg-rosewash text-wine-deep enabled:hover:bg-[#efdbdc]',
  outline: 'border-line bg-surface text-ink enabled:hover:border-wine/35 enabled:hover:bg-inset',
  ghost: 'border-transparent text-muted enabled:hover:bg-rosewash enabled:hover:text-wine',
  danger: 'border-error bg-error text-white enabled:hover:bg-wine-deep',
}

const sizes = {
  sm: 'min-h-9 px-3 text-xs',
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
        'inline-flex shrink-0 items-center justify-center gap-2 rounded-xl border font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-60',
        variants[variant], sizes[size], className,
      )}
    >
      {loading && <LoaderCircle aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />}
      {children}
    </button>
  )
}
