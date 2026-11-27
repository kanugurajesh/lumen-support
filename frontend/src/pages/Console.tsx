import { useCallback, useEffect, useState } from 'react'
import { ArrowLeft, Bot, Check, RotateCcw, Send, Undo2, X, Wrench, CircleCheck } from 'lucide-react'
import {
  api, ApiError, tokens,
  type Action, type RawMessage, type StaffConversation, type StaffQueue, type StaffStats, type Ticket,
} from '../api'
import { ActionCard } from '../components/ActionCard'
import { Markdown } from '../components/ChatMessage'
import { Lamp, SpecialistAvatar } from '../components/Lamp'
import { OrdersPanel } from '../components/OrdersPanel'
import { money, relative, tierLabel, timeOf } from '../format'
import { navigate } from '../nav'

type Tab = 'waiting' | 'approvals' | 'tickets' | 'all'

export function Console() {
  const [token, setToken] = useState(tokens.staff())
  const [error, setError] = useState<string | null>(null)

  if (!token) {
    return (
      <main className="signin signin--console">
        <section className="signin__panel">
          <div className="brand">
            <Lamp size={28} />
            <span>Lumen Home</span>
            <span className="brand__sub">Support team</span>
          </div>
          <h1 className="signin__title">Support team console</h1>
          <p className="muted">
            Pick up conversations Lumi handed over, approve large refunds and work through tickets. This demo signs you in
            as the sample specialist Alex Morgan.
          </p>
          {error && <p className="alert alert--error">{error}</p>}
          <button
            className="btn btn--primary"
            onClick={async () => {
              try {
                const r = await api.staffLogin()
                tokens.setStaff(r.token)
                setToken(r.token)
              } catch (e) {
                setError((e as ApiError).message)
              }
            }}
          >
            Sign in as Alex Morgan
          </button>
          <button className="link-btn" onClick={() => navigate('/')}>
            <ArrowLeft size={14} aria-hidden /> Back to customer chat
          </button>
        </section>
      </main>
    )
  }
  return (
    <ConsoleApp
      onSignOut={() => {
        tokens.setStaff(null)
        setToken(null)
      }}
    />
  )
}

function ConsoleApp({ onSignOut }: { onSignOut: () => void }) {
  const [queue, setQueue] = useState<StaffQueue | null>(null)
  const [stats, setStats] = useState<StaffStats | null>(null)
  const [tab, setTab] = useState<Tab>('waiting')
  const [selected, setSelected] = useState<string | null>(null)
  const [detail, setDetail] = useState<StaffConversation | null>(null)
  const [reply, setReply] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [confirmReset, setConfirmReset] = useState(false)
  const [sending, setSending] = useState(false)

  const fail = useCallback(
    (e: unknown) => {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) onSignOut()
      else setError(e instanceof Error ? e.message : 'Something went wrong')
    },
    [onSignOut],
  )

  const refresh = useCallback(async () => {
    try {
      const [q, s] = await Promise.all([api.staff.queue(), api.staff.stats()])
      setQueue(q)
      setStats(s)
      if (selected) setDetail(await api.staff.conversation(selected))
    } catch (e) {
      fail(e)
    }
  }, [selected, fail])

  useEffect(() => {
    refresh()
    const t = window.setInterval(() => !document.hidden && refresh(), 4000)
    return () => window.clearInterval(t)
  }, [refresh])

  const open = async (id: string | null) => {
    setSelected(id)
    setReply('')
    if (!id) return setDetail(null)
    try {
      setDetail(await api.staff.conversation(id))
    } catch (e) {
      fail(e)
    }
  }

  const act = async (fn: () => Promise<unknown>) => {
    setError(null)
    try {
      await fn()
      await refresh()
    } catch (e) {
      fail(e)
    }
  }

  const sendReply = async () => {
    if (!selected || !reply.trim()) return
    setSending(true)
    await act(() => api.staff.reply(selected, reply.trim()))
    setReply('')
    setSending(false)
  }

  const waiting = queue?.conversations.filter((c) => c.status === 'human') ?? []
  const openTickets = queue?.tickets.filter((t) => t.status === 'open') ?? []
  const tabs: { id: Tab; label: string; count?: number }[] = [
    { id: 'waiting', label: 'With a specialist', count: waiting.length },
    { id: 'approvals', label: 'Refund approvals', count: queue?.approvals.length },
    { id: 'tickets', label: 'Tickets', count: openTickets.length },
    { id: 'all', label: 'All chats' },
  ]

  return (
    <div className="app app--console">
      <header className="topbar">
        <div className="brand">
          <Lamp size={26} />
          <span>Lumen Home</span>
          <span className="brand__sub">Support team</span>
        </div>
        <div className="topbar__spacer" />
        {confirmReset ? (
          <span className="reset-confirm">
            Reset all orders, chats and tickets to the demo starting point?
            <button className="btn btn--danger btn--small" onClick={() => act(async () => {
              await api.staff.resetDemo()
              setConfirmReset(false)
              open(null)
            })}>Reset demo data</button>
            <button className="btn btn--ghost btn--small" onClick={() => setConfirmReset(false)}>Keep data</button>
          </span>
        ) : (
          <button className="btn btn--ghost btn--small" onClick={() => setConfirmReset(true)}>
            <RotateCcw size={14} aria-hidden /> Reset demo data
          </button>
        )}
        <button className="btn btn--ghost btn--small" onClick={() => navigate('/')}>Customer chat</button>
        <SpecialistAvatar name="Alex Morgan" size={30} />
        <button className="link-btn" onClick={onSignOut}>Sign out</button>
      </header>

      {stats && (
        <dl className="stats" aria-label="Support metrics">
          <div><dt>Conversations</dt><dd>{stats.conversations}</dd></div>
          <div><dt>Handled by Lumi alone</dt><dd>{stats.resolved_by_ai_rate === null ? 'n/a' : `${Math.round(stats.resolved_by_ai_rate * 100)}%`}</dd></div>
          <div><dt>Handed to specialists</dt><dd>{stats.escalated}</dd></div>
          <div><dt>Actions completed</dt><dd>{stats.actions_executed}</dd></div>
          <div><dt>Refunded</dt><dd>{money(stats.refunded_total)}</dd></div>
          <div><dt>Open tickets</dt><dd>{stats.open_tickets}</dd></div>
          <div><dt>Median reply time</dt><dd>{stats.median_reply_ms === null ? 'n/a' : `${(stats.median_reply_ms / 1000).toFixed(1)} s`}</dd></div>
        </dl>
      )}
      {error && (
        <p className="alert alert--error console-error" role="alert">
          {error}
          <button className="icon-btn icon-btn--small" onClick={() => setError(null)} aria-label="Dismiss"><X size={14} /></button>
        </p>
      )}

      <div className="console">
        <aside className="queue">
          <div className="tabs" role="tablist">
            {tabs.map((t) => (
              <button key={t.id} role="tab" aria-selected={tab === t.id} className={`tab${tab === t.id ? ' is-active' : ''}`} onClick={() => setTab(t.id)}>
                {t.label}
                {t.count ? <span className="tab__count">{t.count}</span> : null}
              </button>
            ))}
          </div>
          <div className="queue__list">
            {!queue && <p className="empty">Loading…</p>}
            {queue && tab === 'waiting' && (waiting.length ? waiting.map((c) => (
              <QueueItem key={c.id} active={selected === c.id} onClick={() => open(c.id)} title={c.customer_name}
                sub={c.escalation_reason ?? c.title} preview={c.last_message} when={c.updated_at}
                badge={c.last_role === 'user' ? 'Customer waiting' : undefined} />
            )) : <p className="empty">No one is waiting for a specialist. Conversations appear here when Lumi hands over or a customer asks for a person.</p>)}

            {queue && tab === 'approvals' && (queue.approvals.length ? queue.approvals.map((a) => (
              <ApprovalItem key={a.id} action={a} active={selected === a.conversation_id}
                onOpen={() => open(a.conversation_id ?? null)}
                onDecide={(approve, note) => act(() => api.staff.decide(a.id, approve, note))} />
            )) : <p className="empty">No refunds are waiting for approval. Refunds over $500 land here after the customer confirms them.</p>)}

            {queue && tab === 'tickets' && (queue.tickets.length ? queue.tickets.map((t) => (
              <TicketItem key={t.id} ticket={t} active={selected === t.conversation_id}
                onOpen={() => t.conversation_id && open(t.conversation_id)}
                onResolve={() => act(() => api.staff.resolveTicket(t.id))} />
            )) : <p className="empty">No tickets yet.</p>)}

            {queue && tab === 'all' && (queue.conversations.length ? queue.conversations.map((c) => (
              <QueueItem key={c.id} active={selected === c.id} onClick={() => open(c.id)} title={c.customer_name}
                sub={c.title} preview={c.last_message} when={c.updated_at}
                badge={c.status === 'human' ? 'With specialist' : c.status === 'closed' ? 'Resolved' : 'Lumi'} />
            )) : <p className="empty">No conversations yet.</p>)}
          </div>
        </aside>

        <section className="transcript-pane">
          {!detail ? (
            <div className="placeholder">
              <p>Select a conversation to see the full transcript, including every tool Lumi used.</p>
            </div>
          ) : (
            <>
              <div className="transcript-head">
                <div>
                  <h2>{detail.conversation.title}</h2>
                  <p className="muted">
                    {detail.conversation.status === 'human' ? 'With a specialist' : detail.conversation.status === 'closed' ? 'Resolved' : 'Handled by Lumi'}
                    {detail.conversation.escalation_reason ? `. Handed over because: ${detail.conversation.escalation_reason}` : ''}
                  </p>
                </div>
                <div className="transcript-head__actions">
                  {detail.conversation.status === 'human' && (
                    <button className="btn btn--outline btn--small" onClick={() => act(() => api.staff.handback(detail.conversation.id))}>
                      <Undo2 size={14} aria-hidden /> Hand back to Lumi
                    </button>
                  )}
                  {detail.conversation.status !== 'closed' && (
                    <button className="btn btn--outline btn--small" onClick={() => act(() => api.staff.close(detail.conversation.id))}>
                      <CircleCheck size={14} aria-hidden /> Mark resolved
                    </button>
                  )}
                </div>
              </div>
              <Transcript messages={detail.messages} />
              <form className="composer composer--console" onSubmit={(e) => { e.preventDefault(); sendReply() }}>
                <div className="composer__box">
                  <textarea value={reply} rows={2} placeholder={`Reply to ${detail.customer.name.split(' ')[0]} as Alex Morgan…`}
                    aria-label="Reply to customer" onChange={(e) => setReply(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendReply() } }} />
                  <button className="btn btn--primary composer__send" disabled={sending || !reply.trim()} aria-label="Send reply">
                    <Send size={17} aria-hidden />
                  </button>
                </div>
                {detail.conversation.status === 'ai' && (
                  <p className="muted composer__hint">Replying takes this conversation over from Lumi until you hand it back.</p>
                )}
              </form>
            </>
          )}
        </section>

        <aside className="context-pane">
          {detail ? (
            <>
              <section>
                <h3>{detail.customer.name}</h3>
                <p className="muted">{tierLabel(detail.customer.tier)}, {detail.customer.email}</p>
              </section>
              {detail.actions.length > 0 && (
                <section>
                  <h3>Requests in this chat</h3>
                  {detail.actions.map((a) => (
                    <div key={a.id}>
                      <ActionCard action={a} readOnly />
                      {a.status === 'awaiting_approval' && (
                        <DecisionButtons onDecide={(approve, note) => act(() => api.staff.decide(a.id, approve, note))} />
                      )}
                    </div>
                  ))}
                </section>
              )}
              {detail.tickets.length > 0 && (
                <section>
                  <h3>Tickets</h3>
                  {detail.tickets.map((t) => (
                    <TicketItem key={t.id} ticket={t} onResolve={() => act(() => api.staff.resolveTicket(t.id))} />
                  ))}
                </section>
              )}
              <section>
                <h3>Orders</h3>
                <OrdersPanel orders={detail.orders} />
              </section>
            </>
          ) : (
            <p className="empty">Customer details, requests and orders show up here.</p>
          )}
        </aside>
      </div>
    </div>
  )
}

function QueueItem({ title, sub, preview, when, badge, active, onClick }: {
  title: string; sub: string; preview: string | null; when: string; badge?: string; active: boolean; onClick: () => void
}) {
  return (
    <button className={`queue-item${active ? ' is-active' : ''}`} onClick={onClick}>
      <span className="queue-item__top">
        <strong>{title}</strong>
        <span className="muted">{relative(when)}</span>
      </span>
      <span className="queue-item__sub">{sub}</span>
      {preview && <span className="queue-item__preview">{preview}</span>}
      {badge && <span className={`pill pill--${badge === 'Customer waiting' ? 'progress' : 'neutral'}`}>{badge}</span>}
    </button>
  )
}

function DecisionButtons({ onDecide }: { onDecide: (approve: boolean, note: string) => void }) {
  const [note, setNote] = useState('')
  return (
    <div className="decision">
      <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note to the customer (optional)" aria-label="Decision note" maxLength={500} />
      <div className="decision__buttons">
        <button className="btn btn--primary btn--small" onClick={() => onDecide(true, note)}><Check size={14} aria-hidden /> Approve refund</button>
        <button className="btn btn--ghost btn--small" onClick={() => onDecide(false, note)}><X size={14} aria-hidden /> Reject</button>
      </div>
    </div>
  )
}

function ApprovalItem({ action, active, onOpen, onDecide }: {
  action: Action; active: boolean; onOpen: () => void; onDecide: (approve: boolean, note: string) => void
}) {
  return (
    <div className={`queue-item queue-item--static${active ? ' is-active' : ''}`}>
      <button className="queue-item__open" onClick={onOpen}>
        <span className="queue-item__top"><strong>{action.customer_name}</strong><span className="muted">{relative(action.created_at)}</span></span>
        <span className="queue-item__sub">{action.summary}</span>
        {action.details?.Reason && <span className="queue-item__preview">Reason: {action.details.Reason}</span>}
      </button>
      <DecisionButtons onDecide={onDecide} />
    </div>
  )
}

const CATEGORY: Record<string, string> = {
  escalation: 'Handover', refund_approval: 'Refund approval', warranty: 'Warranty', shipping: 'Shipping',
  billing: 'Billing', account: 'Account', product: 'Product', general: 'General',
}

function TicketItem({ ticket: t, active, onOpen, onResolve }: { ticket: Ticket; active?: boolean; onOpen?: () => void; onResolve: () => void }) {
  return (
    <div className={`queue-item queue-item--static${active ? ' is-active' : ''}${t.status === 'resolved' ? ' is-done' : ''}`}>
      <button className="queue-item__open" onClick={onOpen} disabled={!onOpen || !t.conversation_id}>
        <span className="queue-item__top">
          <strong>{t.id}</strong>
          <span className={`pill pill--${t.priority === 'urgent' || t.priority === 'high' ? 'bad' : 'neutral'}`}>{t.priority}</span>
        </span>
        <span className="queue-item__sub">{t.subject}</span>
        <span className="queue-item__preview">{CATEGORY[t.category] ?? t.category}{t.customer_name ? `, ${t.customer_name}` : ''}, {relative(t.created_at)}</span>
        <span className="queue-item__desc">{t.description}</span>
      </button>
      {t.status === 'open' && t.category !== 'refund_approval' ? (
        <button className="btn btn--outline btn--small" onClick={onResolve}><Check size={14} aria-hidden /> Resolve ticket</button>
      ) : t.status === 'resolved' ? <span className="muted small">Resolved</span> : null}
    </div>
  )
}

function Transcript({ messages }: { messages: RawMessage[] }) {
  const results = new Map(messages.filter((m) => m.role === 'tool').map((m) => [m.tool_call_id, m]))
  return (
    <div className="transcript">
      {messages.map((m) => {
        if (m.role === 'tool') return null
        if (m.role === 'event') return <div key={m.id} className="event-line">{m.content}</div>
        if (m.role === 'assistant' && m.tool_calls?.length) {
          return (
            <div key={m.id} className="trace">
              {m.tool_calls.map((c) => {
                const r = results.get(c.id)
                // Calls the agent loop made itself, rather than the model, are labelled as such.
                const systemTag = c.id.startsWith('prefetch_') ? 'auto lookup'
                  : c.id.startsWith('auto_') || c.id.startsWith('guard_') ? 'made by guardrail' : null
                return (
                  <details key={c.id} className={`trace__call${r?.metadata?.ok === false ? ' trace__call--bad' : ''}`}>
                    <summary>
                      <Wrench size={13} aria-hidden />
                      <code>{c.name}</code>
                      <span className="trace__label">{r?.metadata?.label ?? 'no result'}</span>
                      {systemTag && <span className="tag">{systemTag}</span>}
                    </summary>
                    <div className="trace__body">
                      <p>Arguments</p>
                      <pre>{pretty(c.arguments)}</pre>
                      <p>Result</p>
                      <pre>{pretty(r?.content ?? '')}</pre>
                    </div>
                  </details>
                )
              })}
            </div>
          )
        }
        const who = m.role === 'user' ? 'Customer' : m.role === 'human_agent' ? (m.metadata.staff_name ?? 'Specialist') : 'Lumi'
        return (
          <div key={m.id} className={`tmsg tmsg--${m.role}`}>
            <div className="tmsg__head">
              {m.role === 'assistant' ? <Bot size={14} aria-hidden /> : null}
              <strong>{who}</strong>
              <span className="muted">{timeOf(m.created_at)}</span>
              {m.metadata.latency_ms ? <span className="muted">replied in {(m.metadata.latency_ms / 1000).toFixed(1)} s</span> : null}
            </div>
            <Markdown text={m.content ?? ''} msgId={`c${m.id}`} />
            {m.metadata.sources?.some((s) => s.cited || s.supported) && (
              <p className="tmsg__sources">Sources: {m.metadata.sources.filter((s) => s.cited || s.supported).map((s) => `${s.title} (${s.section})`).join('; ')}</p>
            )}
          </div>
        )
      })}
    </div>
  )
}

function pretty(raw: string): string {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2)
  } catch {
    return raw
  }
}
