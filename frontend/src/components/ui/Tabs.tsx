import { useId } from 'react'
import type { KeyboardEvent, ReactNode } from 'react'
import { cn } from './utils'

type Tab<T extends string> = { value: T; label: ReactNode; ariaLabel?: string }

export function useTabIds() {
  const id = useId()
  return { tabId: (value: string) => `${id}-tab-${value}`, panelId: (value: string) => `${id}-panel-${value}` }
}

type TabIds = ReturnType<typeof useTabIds>

export function Tabs<T extends string>({
  items, value, onChange, ids, label, className,
}: { items: readonly Tab<T>[]; value: T; onChange: (value: T) => void; ids: TabIds; label: string; className?: string }) {
  function navigate(event: KeyboardEvent<HTMLButtonElement>, current: number) {
    let index: number
    switch (event.key) {
      case 'ArrowRight': index = (current + 1) % items.length; break
      case 'ArrowLeft': index = (current + items.length - 1) % items.length; break
      case 'Home': index = 0; break
      case 'End': index = items.length - 1; break
      default: return
    }
    event.preventDefault()
    const next = items[index].value
    onChange(next)
    document.getElementById(ids.tabId(next))?.focus()
  }

  return (
    <div role="tablist" aria-label={label} className={cn('flex gap-1 overflow-x-auto sm:gap-3', className)}>
      {items.map((item, index) => {
        const selected = value === item.value
        return (
          <button
            type="button"
            role="tab"
            id={ids.tabId(item.value)}
            aria-label={item.ariaLabel}
            aria-controls={ids.panelId(item.value)}
            aria-selected={selected}
            tabIndex={selected ? 0 : -1}
            key={item.value}
            onClick={() => onChange(item.value)}
            onKeyDown={(event) => navigate(event, index)}
            className={cn(
              'inline-flex min-h-13 shrink-0 items-center gap-1.5 border-b-3 px-0.5 text-sm font-bold focus-visible:outline-offset-[-4px] min-[380px]:px-2 sm:gap-2 sm:px-4',
              selected ? 'border-brand bg-brand-soft text-brand-ink' : 'border-transparent text-muted hover:bg-inset hover:text-brand-ink',
            )}
          >
            {item.label}
          </button>
        )
      })}
    </div>
  )
}

export function TabPanel({ ids, value, active, children }: { ids: TabIds; value: string; active: boolean; children: ReactNode }) {
  return (
    <div
      role="tabpanel"
      tabIndex={0}
      id={ids.panelId(value)}
      aria-labelledby={ids.tabId(value)}
      hidden={!active}
      className="rounded-xl"
    >
      {active && children}
    </div>
  )
}
