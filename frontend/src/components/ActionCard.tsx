import { useState } from 'react'
import { Check, Clock, PackageX, ReceiptText, MapPin, X, AlertTriangle } from 'lucide-react'
import type { Action } from '../api'

const COPY: Record<Action['type'], { title: string; confirm: string; decline: string; done: string; icon: typeof Check }> = {
  cancel_order: { title: 'Cancel order', confirm: 'Confirm cancellation', decline: 'Keep my order', done: 'Order cancelled', icon: PackageX },
  refund: { title: 'Refund', confirm: 'Confirm refund', decline: 'Don’t refund', done: 'Refund issued', icon: ReceiptText },
  change_address: { title: 'Change delivery address', confirm: 'Confirm new address', decline: 'Keep current address', done: 'Address updated', icon: MapPin },
}

function statusLine(a: Action): { text: string; tone: string; icon: typeof Check } | null {
  const copy = COPY[a.type]
  switch (a.status) {
    case 'executed':
      return { text: copy.done, tone: 'good', icon: Check }
    case 'awaiting_approval':
      return { text: 'Submitted, waiting for specialist review', tone: 'pending', icon: Clock }
    case 'declined':
      return { text: 'You declined this request. Nothing was changed.', tone: 'muted', icon: X }
    case 'expired':
      return { text: 'Replaced by a newer request or expired', tone: 'muted', icon: Clock }
    case 'rejected':
      return { text: 'Not approved by our support team', tone: 'bad', icon: X }
    case 'failed':
      return { text: a.result?.message ?? 'Couldn’t be completed', tone: 'bad', icon: AlertTriangle }
    default:
      return null
  }
}

interface Props {
  action: Action
  onConfirm?: (id: string) => Promise<void>
  onDecline?: (id: string) => Promise<void>
  readOnly?: boolean
}

export function ActionCard({ action, onConfirm, onDecline, readOnly }: Props) {
  const [busy, setBusy] = useState<'confirm' | 'decline' | null>(null)
  const copy = COPY[action.type]
  const Icon = copy.icon
  const status = statusLine(action)
  const waiting = action.status === 'awaiting_confirmation'

  const run = async (kind: 'confirm' | 'decline') => {
    const fn = kind === 'confirm' ? onConfirm : onDecline
    if (!fn) return
    setBusy(kind)
    try {
      await fn(action.id)
    } finally {
      setBusy(null)
    }
  }

  return (
    <section className={`action-card action-card--${action.status}`} aria-label={`${copy.title} request`}>
      <header className="action-card__head">
        <Icon size={18} aria-hidden />
        <h3>{copy.title}</h3>
        {waiting && !readOnly && <span className="action-card__flag">Needs your confirmation</span>}
      </header>
      {action.details && (
        <dl className="action-card__details">
          {Object.entries(action.details).map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}
      {waiting && !readOnly && (
        <div className="action-card__buttons">
          <button className="btn btn--primary" disabled={busy !== null} onClick={() => run('confirm')}>
            {busy === 'confirm' ? 'Working…' : copy.confirm}
          </button>
          <button className="btn btn--ghost" disabled={busy !== null} onClick={() => run('decline')}>
            {copy.decline}
          </button>
        </div>
      )}
      {waiting && readOnly && <p className="action-card__status tone-pending">Waiting for the customer to confirm</p>}
      {status && (
        <p className={`action-card__status tone-${status.tone}`}>
          <status.icon size={15} aria-hidden /> {status.text}
        </p>
      )}
    </section>
  )
}
