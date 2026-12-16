import { useEffect, useState } from 'react'
import { Link, NavLink, Outlet } from 'react-router-dom'
import { ApiError, getStats } from '../api/client'

type ApiState = 'checking' | 'connected' | 'key-rejected' | 'unreachable'

const apiStateLabels: Record<ApiState, string> = {
  checking: 'Checking API…',
  connected: 'API connected',
  'key-rejected': 'API key rejected',
  unreachable: 'API unreachable',
}

const apiStateDotClasses: Record<ApiState, string> = {
  checking: 'bg-muted',
  connected: 'bg-success',
  'key-rejected': 'bg-danger',
  unreachable: 'bg-danger',
}

const navItems = [
  { label: 'Upload', to: '/upload' },
  { label: 'Documents', to: '/documents' },
  { label: 'Search', to: '/search' },
]

export function Layout() {
  const [apiState, setApiState] = useState<ApiState>('checking')

  useEffect(() => {
    let active = true
    getStats()
      .then(() => {
        if (active) setApiState('connected')
      })
      .catch((error: unknown) => {
        if (!active) return
        setApiState(
          error instanceof ApiError && error.status === 401
            ? 'key-rejected'
            : 'unreachable',
        )
      })

    return () => {
      active = false
    }
  }, [])

  return (
    <div className="min-h-screen bg-canvas text-ink">
      <header className="border-b border-header bg-header text-on-header">
        <div className="mx-auto flex max-w-7xl flex-col gap-4 px-4 py-4 sm:px-6 lg:flex-row lg:items-center lg:justify-between lg:px-8">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <Link
              className="inline-flex items-center gap-3 rounded-pill text-lg font-semibold tracking-tight text-on-header focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-highlight focus-visible:ring-offset-2 focus-visible:ring-offset-header"
              to="/documents"
            >
              <span
                aria-hidden="true"
                className="grid size-9 place-items-center rounded-control bg-accent text-accent-foreground"
              >
                <svg
                  className="size-5"
                  fill="none"
                  viewBox="0 0 24 24"
                  stroke="currentColor"
                  strokeWidth="1.8"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="M7 3.75h7l4 4v12.5H7a2 2 0 0 1-2-2v-12.5a2 2 0 0 1 2-2Z"
                  />
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="M14 3.75v4h4M8.5 12h7M8.5 15.5h7"
                  />
                </svg>
              </span>
              Document Intelligence
            </Link>
            <p
              className="inline-flex items-center gap-2 text-xs font-medium text-on-header"
              aria-live="polite"
              role="status"
            >
              <span
                aria-hidden="true"
                className={`size-3 rounded-pill border-2 border-on-header ${apiStateDotClasses[apiState]}`}
              />
              {apiStateLabels[apiState]}
            </p>
          </div>

          <nav
            aria-label="Main navigation"
            className="flex flex-wrap items-center gap-1"
          >
            {navItems.map((item) => (
              <NavLink
                className={({ isActive }) =>
                  [
                    'relative rounded-pill px-4 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-highlight focus-visible:ring-offset-2 focus-visible:ring-offset-header',
                    isActive
                      ? 'text-on-header after:absolute after:inset-x-4 after:bottom-1 after:h-0.5 after:rounded-pill after:bg-highlight'
                      : 'text-on-header/70 hover:bg-on-header/10 hover:text-on-header',
                  ].join(' ')
                }
                key={item.to}
                to={item.to}
              >
                {item.label}
              </NavLink>
            ))}
          </nav>
        </div>
      </header>

      <main className="mx-auto w-full max-w-7xl px-4 py-8 sm:px-6 lg:px-8 lg:py-12">
        <Outlet />
      </main>
    </div>
  )
}
