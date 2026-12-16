type StatusBadgeProps = {
  kind: 'status' | 'review'
  value: string
}

const statusColors: Record<string, string> = {
  processed: 'bg-success/10 text-success',
  reviewed: 'bg-success/10 text-success',
  queued: 'bg-soft text-muted',
  processing: 'bg-accent/10 text-accent',
  pending: 'bg-warning/10 text-warning',
  failed: 'bg-danger/10 text-danger',
  needs_review: 'bg-warning/10 text-warning',
  not_required: 'bg-soft text-muted',
}

export function StatusBadge({ kind, value }: StatusBadgeProps) {
  const label =
    kind === 'review' && value === 'pending'
      ? 'Needs review'
      : kind === 'review' && value === 'not_required'
        ? 'Not required'
        : value
            .replaceAll('_', ' ')
            .replace(/\b\w/g, (letter) => letter.toUpperCase())
  const colors = statusColors[value] ?? 'bg-soft text-muted'

  return (
    <span
      className={`inline-flex rounded-pill px-2.5 py-1 text-xs font-medium ${colors}`}
      data-kind={kind}
    >
      {label}
    </span>
  )
}
