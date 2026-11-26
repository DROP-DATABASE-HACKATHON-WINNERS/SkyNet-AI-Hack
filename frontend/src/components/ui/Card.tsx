import type { ComponentPropsWithoutRef } from 'react'
import { cn } from './utils'

export function Card({ className, ...props }: ComponentPropsWithoutRef<'section'>) {
  return <section className={cn('min-w-0 rounded-2xl border border-line bg-surface shadow-card', className)} {...props} />
}

export function CardHeader({ className, ...props }: ComponentPropsWithoutRef<'header'>) {
  return <header className={cn('space-y-1 px-5 pt-5 sm:px-6 sm:pt-6', className)} {...props} />
}

export function CardTitle({ className, ...props }: ComponentPropsWithoutRef<'h2'>) {
  return <h2 className={cn('font-display text-2xl leading-tight font-bold text-ink', className)} {...props} />
}

export function CardDescription({ className, ...props }: ComponentPropsWithoutRef<'p'>) {
  return <p className={cn('text-sm leading-relaxed text-muted', className)} {...props} />
}

export function CardContent({ className, ...props }: ComponentPropsWithoutRef<'div'>) {
  return <div className={cn('p-5 sm:p-6', className)} {...props} />
}

export function CardFooter({ className, ...props }: ComponentPropsWithoutRef<'footer'>) {
  return <footer className={cn('flex flex-wrap items-center gap-3 border-t border-line px-5 py-4 sm:px-6', className)} {...props} />
}
