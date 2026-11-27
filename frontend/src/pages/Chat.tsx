import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { LogOut, MessageSquarePlus, Package, PanelLeft, Send, UserRound, X, Headset } from 'lucide-react'
import {
  api, ApiError, streamMessage,
  type Action, type Conversation, type Customer, type Health, type Message, type Order, type StreamEvent,
} from '../api'
import { ChatMessage, StreamingMessage, type LiveActivity } from '../components/ChatMessage'
import { Lamp } from '../components/Lamp'
import { OrdersPanel } from '../components/OrdersPanel'
import { firstName, relative, tierLabel } from '../format'
import { navigate } from '../nav'

const PENDING_LABEL: Record<string, string> = {
  search_knowledge_base: 'Searching the help center',
  list_my_orders: 'Checking your orders',
  get_order_details: 'Looking up your order',
  cancel_order: 'Checking whether the order can be cancelled',
  request_refund: 'Checking refund eligibility',
  change_shipping_address: 'Checking the delivery address change',
  create_support_ticket: 'Opening a support ticket',
  escalate_to_human: 'Bringing in a specialist',
}

const MAX_CHARS = 2000

interface StreamState {
  draft: string
  activity: LiveActivity[]
  actions: Action[]
}

function suggestionsFor(orders: Order[]): string[] {
  const out: string[] = []
  const moving = orders.find((o) => o.status === 'shipped' || o.status === 'out_for_delivery')
  if (moving) out.push(`Where is my order ${moving.id}?`)
  const open = orders.find((o) => o.status === 'processing' || o.status === 'pending')
  if (open) out.push(`I'd like to cancel order ${open.id}`)
  const recent = orders.find(
    (o) => o.status === 'delivered' && o.delivered_at && Date.now() - new Date(o.delivered_at).getTime() < 30 * 864e5,
  )
  if (recent) out.push(`Can I return something from ${recent.id}?`)
  out.push('How long do refunds take to show up?')
  return out.slice(0, 4)
}

export function Chat({ onSignOut }: { onSignOut: () => void }) {
  const [me, setMe] = useState<Customer | null>(null)
  const [orders, setOrders] = useState<Order[] | null>(null)
  const [booting, setBooting] = useState(true)
  const [convs, setConvs] = useState<Conversation[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [conv, setConv] = useState<Conversation | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [actions, setActions] = useState<Record<string, Action>>({})
  const [stream, setStream] = useState<StreamState | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [input, setInput] = useState('')
  const [health, setHealth] = useState<Health | null>(null)
  const [drawer, setDrawer] = useState<'none' | 'chats' | 'orders'>('none')
  const [escalating, setEscalating] = useState(false)

  const scrollRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const lastIdRef = useRef(0)
  const streamingRef = useRef(false)

  useEffect(() => {
    lastIdRef.current = messages.reduce((m, x) => (x.id > m ? x.id : m), 0)
  }, [messages])

  const handleAuthError = useCallback(
    (e: unknown) => {
      if (e instanceof ApiError && e.status === 401) onSignOut()
      else setError(e instanceof Error ? e.message : 'Something went wrong')
    },
    [onSignOut],
  )

  const refreshSide = useCallback(() => {
    api.orders().then(setOrders).catch(handleAuthError)
    api.conversations().then(setConvs).catch(handleAuthError)
  }, [handleAuthError])

  const openConversation = useCallback(
    async (id: string) => {
      try {
        const p = await api.conversation(id)
        setActiveId(id)
        setConv(p.conversation)
        setMessages(p.messages)
        setActions(Object.fromEntries(p.actions.map((a) => [a.id, a])))
        setDrawer('none')
        setError(null)
      } catch (e) {
        handleAuthError(e)
      }
    },
    [handleAuthError],
  )

  // Initial load
  useEffect(() => {
    api.me().then(setMe).catch(handleAuthError)
    api.orders().then(setOrders).catch(handleAuthError)
    api
      .conversations()
      .then((cs) => {
        setConvs(cs)
        return cs.length ? openConversation(cs[0].id) : undefined
      })
      .catch(handleAuthError)
      .finally(() => setBooting(false))
    const loadHealth = () => api.health().then(setHealth).catch(() => setHealth(null))
    loadHealth()
    const t = window.setInterval(loadHealth, 30000)
    return () => window.clearInterval(t)
  }, [handleAuthError, openConversation])

  // Poll for specialist replies, approvals and status changes.
  useEffect(() => {
    if (!activeId) return
    const tick = async () => {
      if (streamingRef.current || document.hidden) return
      try {
        const p = await api.conversation(activeId, lastIdRef.current)
        if (streamingRef.current) return
        setConv(p.conversation)
        setActions((prev) => {
          const next = Object.fromEntries(p.actions.map((a) => [a.id, a]))
          const changed = p.actions.some((a) => prev[a.id]?.status !== a.status)
          if (changed) api.orders().then(setOrders).catch(() => {})
          return next
        })
        if (p.messages.length) {
          setMessages((prev) => {
            const seen = new Set(prev.map((m) => m.id))
            const fresh = p.messages.filter((m) => !seen.has(m.id))
            return fresh.length ? [...prev, ...fresh] : prev
          })
        }
      } catch {
        /* transient: try again next tick */
      }
    }
    const t = window.setInterval(tick, 4000)
    return () => window.clearInterval(t)
  }, [activeId])

  useEffect(() => {
    if (drawer === 'none') return
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setDrawer('none')
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [drawer])

  // Keep the newest content in view
  useEffect(() => {
    const el = scrollRef.current
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
  }, [messages, stream?.draft, stream?.activity.length, stream?.actions.length])

  const ensureConversation = async (): Promise<string> => {
    if (activeId) return activeId
    const p = await api.newConversation()
    setActiveId(p.conversation.id)
    setConv(p.conversation)
    setMessages([])
    setActions({})
    return p.conversation.id
  }

  const onEvent = (tempId: number) => (ev: StreamEvent) => {
    switch (ev.type) {
      case 'user_message':
        setMessages((m) => m.map((x) => (x.id === tempId ? ev.message : x)))
        break
      case 'token':
        setStream((s) => (s ? { ...s, draft: s.draft + ev.text } : s))
        break
      case 'text_reset':
        setStream((s) => (s ? { ...s, draft: '' } : s))
        break
      case 'tool_start':
        setStream((s) =>
          s
            ? { ...s, activity: [...s.activity, { id: ev.id, name: ev.name, label: PENDING_LABEL[ev.name] ?? ev.name, ok: true, pending: true }] }
            : s,
        )
        break
      case 'tool_end':
        setStream((s) =>
          s ? { ...s, activity: s.activity.map((a) => (a.id === ev.id ? { ...a, label: ev.label, ok: ev.ok, pending: false } : a)) } : s,
        )
        break
      case 'action':
        setActions((a) => ({ ...a, [ev.action.id]: ev.action }))
        setStream((s) => (s ? { ...s, actions: [...s.actions, ev.action] } : s))
        break
      case 'escalated':
        setConv((c) => (c ? { ...c, status: 'human' } : c))
        break
      case 'done':
        setMessages((m) => [...m, ev.message])
        setStream(null)
        break
      case 'handoff_queued':
      case 'error':
        break
    }
  }

  const send = async (raw: string) => {
    const text = raw.trim()
    if (!text || streamingRef.current) return
    if (text.length > MAX_CHARS) {
      setError(`Messages can be up to ${MAX_CHARS} characters.`)
      return
    }
    setError(null)
    streamingRef.current = true
    const tempId = -Date.now()
    let id: string
    try {
      id = await ensureConversation()
    } catch (e) {
      streamingRef.current = false
      handleAuthError(e)
      return
    }
    setInput('')
    setMessages((m) => [...m, { id: tempId, role: 'user', content: text, created_at: new Date().toISOString(), metadata: {} }])
    setStream({ draft: '', activity: [], actions: [] })
    try {
      await streamMessage(id, text, onEvent(tempId))
    } catch (e) {
      setMessages((m) => m.filter((x) => x.id !== tempId))
      setInput(text)
      handleAuthError(e)
    } finally {
      streamingRef.current = false
      setStream(null)
      refreshSide()
      inputRef.current?.focus()
    }
  }

  const confirmAction = async (actionId: string) => {
    try {
      const r = await api.confirmAction(actionId)
      setActions((a) => ({ ...a, [actionId]: r.action }))
      setMessages((m) => [...m, r.event])
      api.orders().then(setOrders).catch(() => {})
    } catch (e) {
      handleAuthError(e)
      if (activeId) openConversation(activeId)
    }
  }

  const declineAction = async (actionId: string) => {
    try {
      const r = await api.declineAction(actionId)
      setActions((a) => ({ ...a, [actionId]: r.action }))
      setMessages((m) => [...m, r.event])
    } catch (e) {
      handleAuthError(e)
      if (activeId) openConversation(activeId)
    }
  }

  const escalate = async () => {
    if (streamingRef.current) return
    setEscalating(true)
    setError(null)
    try {
      const id = await ensureConversation()
      const p = await api.escalate(id)
      setConv(p.conversation)
      setMessages(p.messages)
      setActions(Object.fromEntries(p.actions.map((a) => [a.id, a])))
      refreshSide()
    } catch (e) {
      handleAuthError(e)
    } finally {
      setEscalating(false)
    }
  }

  const newChat = () => {
    if (streamingRef.current) return
    setActiveId(null)
    setConv(null)
    setMessages([])
    setActions({})
    setError(null)
    setDrawer('none')
    inputRef.current?.focus()
  }

  const askAbout = (o: Order) => {
    setInput(`About order ${o.id}: `)
    setDrawer('none')
    window.setTimeout(() => {
      const el = inputRef.current
      if (el) {
        el.focus()
        el.setSelectionRange(el.value.length, el.value.length)
      }
    }, 0)
  }

  const suggestions = useMemo(() => suggestionsFor(orders ?? []), [orders])
  const withHuman = conv?.status === 'human'
  const offline = health !== null && !health.llm.reachable
  const busy = stream !== null

  return (
    <div className="app">
      <header className="topbar">
        <button className="icon-btn only-narrow" onClick={() => setDrawer(drawer === 'chats' ? 'none' : 'chats')} aria-label="Conversations">
          <PanelLeft size={20} />
        </button>
        <div className="brand">
          <Lamp size={26} on={busy} />
          <span>Lumen Home</span>
          <span className="brand__sub">Support</span>
        </div>
        <div className="topbar__spacer" />
        {health && (
          <span className={`health ${health.llm.reachable ? 'health--ok' : 'health--down'}`} title={
            `Model ${health.llm.model}${health.llm.local ? ' running locally' : ''}. Help center search: ${health.retrieval.mode}, ${health.retrieval.chunks} passages.`}>
            <span className="health__dot" /> {health.llm.reachable ? 'Lumi is online' : 'Lumi is offline'}
          </span>
        )}
        <button className="icon-btn only-narrow" onClick={() => setDrawer(drawer === 'orders' ? 'none' : 'orders')} aria-label="Your orders">
          <Package size={20} />
        </button>
        {me && (
          <div className="me">
            <span className="me__name">{me.name}</span>
            <span className="me__tier">{tierLabel(me.tier)}</span>
          </div>
        )}
        <button className="icon-btn" onClick={onSignOut} aria-label="Switch customer" title="Switch customer">
          <LogOut size={18} />
        </button>
      </header>

      <div className="layout">
        <aside className={`sidebar${drawer === 'chats' ? ' is-open' : ''}`} aria-label="Conversations">
          <button className="btn btn--primary btn--block" onClick={newChat} disabled={busy}>
            <MessageSquarePlus size={16} aria-hidden /> New conversation
          </button>
          <nav className="conv-list">
            {convs.length === 0 && <p className="empty">Your conversations will appear here.</p>}
            {convs.map((c) => (
              <button
                key={c.id}
                className={`conv-item${c.id === activeId ? ' is-active' : ''}`}
                onClick={() => !busy && openConversation(c.id)}
                aria-current={c.id === activeId}
              >
                <span className="conv-item__title">{c.title}</span>
                <span className="conv-item__meta">
                  {c.status === 'human' ? <span className="dot dot--human" /> : null}
                  {c.status === 'human' ? 'With support team, ' : c.status === 'closed' ? 'Resolved, ' : ''}
                  {relative(c.updated_at)}
                </span>
              </button>
            ))}
          </nav>
          <button className="link-btn" onClick={() => navigate('/console')}>
            <Headset size={14} aria-hidden /> Support team console
          </button>
        </aside>

        <main className="chat">
          {withHuman && (
            <div className="banner banner--human" role="status">
              <UserRound size={16} aria-hidden />
              You’re chatting with our support team. A specialist will reply right here (Mon–Sat, 8am–8pm ET).
            </div>
          )}
          {conv?.status === 'closed' && (
            <div className="banner" role="status">This conversation was resolved. Send a message to pick it up again with Lumi.</div>
          )}
          {offline && !withHuman && (
            <div className="banner banner--warn" role="alert">
              Lumi can’t reach its language model right now ({health?.llm.detail ?? 'unreachable'}). You can still ask for a person.
            </div>
          )}

          <div className="scroll" ref={scrollRef}>
            <div className="thread">
              {booting && <p className="muted thread__loading">Loading your conversations…</p>}
              {!booting && messages.length === 0 && !busy && (
                <div className="welcome">
                  <Lamp size={56} />
                  <h1>{me ? `Hi ${firstName(me.name)}, how can I help?` : 'How can I help?'}</h1>
                  <p className="muted">
                    I can track your orders, answer questions about our policies, and cancel, refund or change
                    deliveries after you confirm. Ask for a person whenever you like.
                  </p>
                  <div className="suggestions">
                    {suggestions.map((s) => (
                      <button key={s} className="chip" onClick={() => send(s)}>
                        {s}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {messages.map((m) => (
                <ChatMessage
                  key={m.id}
                  message={m}
                  actions={actions}
                  onConfirm={confirmAction}
                  onDecline={declineAction}
                  onEscalate={withHuman ? undefined : escalate}
                />
              ))}
              {stream && (
                <StreamingMessage
                  draft={stream.draft}
                  activity={stream.activity}
                  actions={stream.actions.map((a) => actions[a.id] ?? a)}
                  onConfirm={confirmAction}
                  onDecline={declineAction}
                />
              )}
            </div>
          </div>

          <form
            className="composer"
            onSubmit={(e) => {
              e.preventDefault()
              send(input)
            }}
          >
            {error && (
              <p className="alert alert--error composer__error" role="alert">
                {error}
                <button type="button" className="icon-btn icon-btn--small" onClick={() => setError(null)} aria-label="Dismiss">
                  <X size={14} />
                </button>
              </p>
            )}
            <div className="composer__box">
              <textarea
                ref={inputRef}
                value={input}
                rows={1}
                maxLength={MAX_CHARS + 200}
                placeholder={withHuman ? 'Message the support team…' : 'Ask about an order, a refund, delivery…'}
                aria-label="Message"
                onChange={(e) => {
                  setInput(e.target.value)
                  e.target.style.height = 'auto'
                  e.target.style.height = `${Math.min(e.target.scrollHeight, 160)}px`
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault()
                    send(input)
                  }
                }}
              />
              <button className="btn btn--primary composer__send" type="submit" disabled={busy || !input.trim()} aria-label="Send">
                <Send size={17} aria-hidden />
              </button>
            </div>
            <div className="composer__foot">
              {!withHuman ? (
                <button type="button" className="link-btn" onClick={escalate} disabled={busy || escalating}>
                  <UserRound size={14} aria-hidden /> {escalating ? 'Connecting…' : 'Talk to a person'}
                </button>
              ) : (
                <span className="muted">Your messages go to the support team.</span>
              )}
              {input.length > MAX_CHARS - 200 && (
                <span className={input.length > MAX_CHARS ? 'counter counter--over' : 'counter'}>
                  {input.length}/{MAX_CHARS}
                </span>
              )}
            </div>
          </form>
        </main>

        <aside className={`orders-pane${drawer === 'orders' ? ' is-open' : ''}`} aria-label="Your orders">
          <h2>Your orders</h2>
          {orders ? <OrdersPanel orders={orders} onAsk={askAbout} /> : <p className="empty">Loading orders…</p>}
        </aside>
        {drawer !== 'none' && <button className="scrim" aria-label="Close panel" onClick={() => setDrawer('none')} />}
      </div>
    </div>
  )
}
