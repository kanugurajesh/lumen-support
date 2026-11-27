import ReactMarkdown from 'react-markdown'
import {
  BookOpen, Check, List, MapPin, Package, PackageX, ReceiptText, Ticket, UserRound, X, Loader2, ShieldAlert,
} from 'lucide-react'
import type { Action, Activity, Message, Source } from '../api'
import { Lamp, SpecialistAvatar } from './Lamp'
import { ActionCard } from './ActionCard'
import { timeOf } from '../format'

const TOOL_ICON: Record<string, typeof Check> = {
  search_knowledge_base: BookOpen,
  list_my_orders: List,
  get_order_details: Package,
  cancel_order: PackageX,
  request_refund: ReceiptText,
  change_shipping_address: MapPin,
  create_support_ticket: Ticket,
  escalate_to_human: UserRound,
}

export interface LiveActivity extends Activity {
  id: string
  pending: boolean
}

export function ActivityTrail({ items }: { items: (Activity | LiveActivity)[] }) {
  if (!items.length) return null
  return (
    <ul className="activity" aria-label="What Lumi did">
      {items.map((a, i) => {
        const Icon = TOOL_ICON[a.name] ?? Check
        const pending = 'pending' in a && a.pending
        return (
          <li key={i} className={a.ok || pending ? '' : 'activity--bad'}>
            <Icon size={14} aria-hidden />
            <span>{a.label}</span>
            {pending ? <Loader2 size={13} className="spin" aria-label="in progress" /> : a.ok ? null : <X size={13} aria-label="failed" />}
          </li>
        )
      })}
    </ul>
  )
}

function withCitationLinks(text: string, sources: Source[]): string {
  return text.replace(/\[(\d{1,2})\]/g, (m, n) => (sources.some((s) => s.ref === Number(n)) ? `[${n}](#src-${n})` : m))
}

export function Markdown({ text, sources = [], msgId }: { text: string; sources?: Source[]; msgId?: number | string }) {
  return (
    <div className="md">
      <ReactMarkdown
        components={{
          a: ({ href, children }) => {
            if (href?.startsWith('#src-')) {
              const n = href.slice(5)
              return (
                <a className="cite" href={`#src-${msgId}-${n}`} aria-label={`Source ${n}`}>
                  {children}
                </a>
              )
            }
            return (
              <a href={href} target="_blank" rel="noreferrer noopener">
                {children}
              </a>
            )
          },
        }}
      >
        {withCitationLinks(text, sources)}
      </ReactMarkdown>
    </div>
  )
}

function SourceList({ sources, msgId }: { sources: Source[]; msgId: number }) {
  // Explicitly cited sources first, then ones the answer is demonstrably based on (server-side attribution).
  const cited = sources.filter((s) => s.cited || s.supported)
  const related = sources.filter((s) => !s.cited && !s.supported)
  if (!sources.length) return null
  return (
    <div className="sources">
      {cited.length > 0 && <p className="sources__label">Based on</p>}
      {cited.map((s) => (
        <details key={s.id} id={`src-${msgId}-${s.ref}`} className="source">
          <summary>
            <span className="source__ref">{s.ref}</span>
            {s.title}: {s.section}
          </summary>
          <p>{s.snippet}</p>
        </details>
      ))}
      {related.length > 0 && cited.length === 0 && (
        <details className="source source--related">
          <summary>Related help articles ({related.length})</summary>
          <ul>
            {related.map((s) => (
              <li key={s.id}>
                {s.title}: {s.section}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  )
}

interface Props {
  message: Message
  actions: Record<string, Action>
  onConfirm: (id: string) => Promise<void>
  onDecline: (id: string) => Promise<void>
  onEscalate?: () => void
}

export function ChatMessage({ message: m, actions, onConfirm, onDecline, onEscalate }: Props) {
  if (m.role === 'event') {
    return (
      <div className={`event-line event-line--${m.metadata.outcome ?? m.metadata.kind ?? 'info'}`} role="status">
        {m.content}
      </div>
    )
  }
  if (m.role === 'user') {
    return (
      <div className="msg msg--user">
        <div className="bubble bubble--user">{m.content}</div>
        {m.metadata.redacted?.length ? (
          <p className="msg__note">
            <ShieldAlert size={13} aria-hidden /> Sensitive details were hidden before this message was saved.
          </p>
        ) : null}
        <time className="msg__time">{timeOf(m.created_at)}</time>
      </div>
    )
  }
  if (m.role === 'human_agent') {
    const name = m.metadata.staff_name ?? 'Support specialist'
    return (
      <div className="msg msg--agent msg--human">
        <SpecialistAvatar name={name} />
        <div className="msg__body">
          <p className="msg__author msg__author--human">{name}, Lumen Home support</p>
          <div className="bubble bubble--human">
            <Markdown text={m.content} msgId={m.id} />
          </div>
          <time className="msg__time">{timeOf(m.created_at)}</time>
        </div>
      </div>
    )
  }
  const meta = m.metadata
  const cards = (meta.action_ids ?? []).map((id) => actions[id]).filter(Boolean)
  return (
    <div className="msg msg--agent">
      <Lamp />
      <div className="msg__body">
        <p className="msg__author">Lumi</p>
        {meta.activity?.length ? <ActivityTrail items={meta.activity} /> : null}
        <div className="bubble bubble--agent">
          <Markdown text={m.content} sources={meta.sources} msgId={m.id} />
        </div>
        {cards.map((a) => (
          <ActionCard key={a.id} action={a} onConfirm={onConfirm} onDecline={onDecline} />
        ))}
        {meta.sources?.length ? (
          <SourceList
            // Answers built from order tools only list sources they actually used; loose "related" links are noise there.
            sources={meta.activity?.length ? meta.sources.filter((s) => s.cited || s.supported) : meta.sources}
            msgId={m.id}
          />
        ) : null}
        {meta.offer_escalation && onEscalate && (
          <button className="btn btn--outline btn--small" onClick={onEscalate}>
            <UserRound size={15} aria-hidden /> Talk to a person
          </button>
        )}
        <time className="msg__time">{timeOf(m.created_at)}</time>
      </div>
    </div>
  )
}

export function StreamingMessage({ draft, activity, actions, onConfirm, onDecline }: {
  draft: string
  activity: LiveActivity[]
  actions: Action[]
  onConfirm: (id: string) => Promise<void>
  onDecline: (id: string) => Promise<void>
}) {
  return (
    <div className="msg msg--agent" aria-live="polite">
      <Lamp on />
      <div className="msg__body">
        <p className="msg__author">Lumi</p>
        <ActivityTrail items={activity} />
        {draft ? (
          <div className="bubble bubble--agent">
            <Markdown text={draft} />
          </div>
        ) : (
          <p className="thinking">{activity.some((a) => a.pending) ? 'Working on it…' : 'Thinking…'}</p>
        )}
        {actions.map((a) => (
          <ActionCard key={a.id} action={a} onConfirm={onConfirm} onDecline={onDecline} />
        ))}
      </div>
    </div>
  )
}
