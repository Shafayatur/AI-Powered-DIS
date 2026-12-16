type FeedbackProps = {
  title: string
  message: string
}

export function Loading({ message = 'Loading…' }: { message?: string }) {
  return (
    <div className="flex items-center gap-3 text-sm text-muted" role="status">
      <span
        aria-hidden="true"
        className="size-4 animate-spin rounded-pill border-2 border-line border-t-accent"
      />
      {message}
    </div>
  )
}

export function EmptyState({ title, description }: {
  title: string
  description: string
}) {
  return (
    <div className="rounded-card border border-line bg-surface p-8 text-center">
      <h2 className="text-lg font-medium text-ink">{title}</h2>
      <p className="mt-2 text-sm text-muted">{description}</p>
    </div>
  )
}

export function ErrorState({ title, message }: FeedbackProps) {
  return (
    <div
      className="rounded-card border border-line bg-surface p-8"
      role="alert"
    >
      <h2 className="text-lg font-medium text-ink">{title}</h2>
      <p className="mt-2 text-sm text-muted">{message}</p>
    </div>
  )
}
