import type { Key, ReactNode } from 'react'
import { cn } from './utils'

export type DataColumn<T> = {
  id: string
  label: string
  cell: (row: T) => ReactNode
  className?: string
}

export function DataTable<T>({
  columns, rows, rowKey, label, emptyMessage = 'Пока нет данных.',
}: { columns: readonly DataColumn<T>[]; rows: readonly T[]; rowKey: (row: T) => Key; label: string; emptyMessage?: ReactNode }) {
  return (
    <div role="region" aria-label={label} tabIndex={0} className="overflow-x-auto rounded-xl border border-line">
      <table className="w-full min-w-110 border-collapse text-left text-sm">
        <caption className="sr-only">{label}</caption>
        <thead className="bg-inset text-xs font-semibold text-muted">
          <tr>
            {columns.map((column) => (
              <th scope="col" key={column.id} className={cn('px-4 py-3', column.className)}>{column.label}</th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map((row) => (
            <tr key={rowKey(row)} className="transition-colors hover:bg-inset">
              {columns.map((column) => (
                <td key={column.id} className={cn('px-4 py-3 align-top', column.className)}>{column.cell(row)}</td>
              ))}
            </tr>
          ))}
          {!rows.length && (
            <tr><td colSpan={columns.length} className="px-4 py-9 text-center text-muted">{emptyMessage}</td></tr>
          )}
        </tbody>
      </table>
    </div>
  )
}
