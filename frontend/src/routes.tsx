import type { ComponentPropsWithoutRef } from 'react'

export function callPath(id: string) {
  return `/calls/${encodeURIComponent(id)}`
}

export function readRoute(pathname = window.location.pathname) {
  if (pathname === '/' || pathname === '/calls' || pathname === '/calls/') return { page: 'library' } as const
  if (pathname === '/transcribe' || pathname === '/transcribe/') return { page: 'transcribe' } as const
  const match = /^\/calls\/([A-Za-z0-9-]+)\/?$/.exec(pathname)
  if (match) return { page: 'call', id: match[1] } as const
  return { page: 'missing' } as const
}

export function navigateTo(path: string) {
  if (window.location.pathname === path && !window.location.hash) return
  window.history.pushState(null, '', path)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

export function RouteLink({ href, ...props }: ComponentPropsWithoutRef<'a'> & { href: string }) {
  return <a {...props} href={href} onClick={(event) => {
    if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    navigateTo(href)
  }} />
}
