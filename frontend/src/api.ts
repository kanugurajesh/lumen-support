// Typed client for the FastAPI backend, including the SSE chat stream.

export type Role = 'user' | 'assistant' | 'human_agent' | 'event'

export interface Source {
  ref: number
  id: string
  doc_id: string
  title: string
  section: string
  snippet: string
  cited: boolean
  supported?: boolean
}

export interface Activity {
  name: string
  label: string
  ok: boolean
}

export interface MessageMeta {
  sources?: Source[]
  activity?: Activity[]
  action_ids?: string[]
  escalation?: { ticket_id: string; reason: string }
  tickets?: { id: string; subject: string; category: string }[]
  offer_escalation?: boolean
  latency_ms?: number
  redacted?: string[]
  staff_name?: string
  outcome?: string
  kind?: string
  error?: string
}

export interface Message {
  id: number
  role: Role
  content: string
  created_at: string
  metadata: MessageMeta
}

export type ActionStatus =
  | 'awaiting_confirmation' | 'executed' | 'declined' | 'expired' | 'awaiting_approval' | 'rejected' | 'failed'

export interface Action {
  id: string
  type: 'cancel_order' | 'refund' | 'change_address'
  order_id: string
  summary: string
  status: ActionStatus
  details: Record<string, string> | null
  result: { message?: string; outcome?: string } | null
  created_at?: string
  conversation_id?: string
  customer_name?: string
}

export interface Conversation {
  id: string
  customer_id: string
  title: string
  status: 'ai' | 'human' | 'closed'
  escalation_reason: string | null
  escalated_at: string | null
  created_at: string
  updated_at: string
}

export interface ConversationPayload {
  conversation: Conversation
  messages: Message[]
  actions: Action[]
}

export interface Customer {
  id: string
  name: string
  email: string
  tier: string
  orders?: number
}

export interface OrderItem {
  name: string
  quantity: number
  price: number
  final_sale: boolean
  refunded_quantity: number
}

export interface Order {
  id: string
  status: string
  placed_at: string
  delivered_at: string | null
  estimated_delivery: string | null
  total: number
  carrier: string | null
  tracking_number: string | null
  items: OrderItem[]
}

export interface Health {
  status: string
  llm: { model: string; reachable: boolean; detail: string | null; local: boolean }
  retrieval: { mode: string; chunks: number; detail: string | null }
}

export type StreamEvent =
  | { type: 'user_message'; message: Message }
  | { type: 'token'; text: string }
  | { type: 'text_reset' }
  | { type: 'tool_start'; id: string; name: string; args: Record<string, unknown> }
  | { type: 'tool_end'; id: string; name: string; ok: boolean; label: string }
  | { type: 'action'; action: Action }
  | { type: 'escalated'; ticket_id: string; reason: string }
  | { type: 'handoff_queued' }
  | { type: 'done'; message: Message }
  | { type: 'error'; message: string }

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

// ---- token storage (per browser; wrapped because storage can be unavailable) ----------------
function readToken(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}
function writeToken(key: string, value: string | null) {
  try {
    if (value) localStorage.setItem(key, value)
    else localStorage.removeItem(key)
  } catch {
    /* storage unavailable: session lasts for this page only */
  }
}

export const tokens = {
  customer: () => readToken('lumen.customerToken'),
  staff: () => readToken('lumen.staffToken'),
  setCustomer: (t: string | null) => writeToken('lumen.customerToken', t),
  setStaff: (t: string | null) => writeToken('lumen.staffToken', t),
}

type Who = 'customer' | 'staff' | 'none'

async function request<T>(path: string, who: Who, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = who === 'customer' ? tokens.customer() : who === 'staff' ? tokens.staff() : null
  if (token) headers.Authorization = `Bearer ${token}`
  let res: Response
  try {
    res = await fetch(path, { ...init, headers: { ...headers, ...(init.headers as Record<string, string>) } })
  } catch {
    throw new ApiError(0, 'Can’t reach the support server. Check that the backend is running.')
  }
  if (res.status >= 502 && res.status <= 504) {
    throw new ApiError(res.status, 'The support server isn’t responding yet. It may still be starting; try again in a few seconds.')
  }
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      /* non-JSON error */
    }
    throw new ApiError(res.status, detail)
  }
  return res.json() as Promise<T>
}

const post = <T,>(path: string, who: Who, body?: unknown) =>
  request<T>(path, who, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })

export const api = {
  health: () => request<Health>('/api/health', 'none'),
  demoCustomers: () => request<Customer[]>('/api/demo/customers', 'none'),
  login: (customer_id: string) => post<{ token: string; customer: Customer }>('/api/auth/demo-login', 'none', { customer_id }),
  staffLogin: () => post<{ token: string; staff: { id: string; name: string } }>('/api/auth/staff-login', 'none', {}),

  me: () => request<Customer>('/api/me', 'customer'),
  orders: () => request<Order[]>('/api/orders', 'customer'),
  conversations: () => request<Conversation[]>('/api/conversations', 'customer'),
  newConversation: () => post<ConversationPayload>('/api/conversations', 'customer'),
  conversation: (id: string, afterId = 0) =>
    request<ConversationPayload>(`/api/conversations/${id}?after_id=${afterId}`, 'customer'),
  escalate: (id: string) => post<ConversationPayload>(`/api/conversations/${id}/escalate`, 'customer'),
  confirmAction: (id: string) => post<{ action: Action; event: Message }>(`/api/actions/${id}/confirm`, 'customer'),
  declineAction: (id: string) => post<{ action: Action; event: Message }>(`/api/actions/${id}/decline`, 'customer'),

  staff: {
    queue: () => request<StaffQueue>('/api/staff/queue', 'staff'),
    stats: () => request<StaffStats>('/api/staff/stats', 'staff'),
    conversation: (id: string) => request<StaffConversation>(`/api/staff/conversations/${id}`, 'staff'),
    reply: (id: string, text: string) => post<Message>(`/api/staff/conversations/${id}/reply`, 'staff', { text }),
    handback: (id: string) => post<{ ok: boolean }>(`/api/staff/conversations/${id}/handback`, 'staff'),
    close: (id: string) => post<{ ok: boolean }>(`/api/staff/conversations/${id}/close`, 'staff'),
    resolveTicket: (id: string) => post<{ ok: boolean }>(`/api/staff/tickets/${id}/resolve`, 'staff'),
    decide: (id: string, approve: boolean, note = '') =>
      post<Action>(`/api/staff/actions/${id}/decision`, 'staff', { approve, note }),
    resetDemo: () => post<{ ok: boolean }>('/api/staff/reset-demo', 'staff'),
  },
}

/** POST a chat message and feed each server-sent event to `onEvent`. Resolves when the stream ends. */
export async function streamMessage(
  conversationId: string,
  text: string,
  onEvent: (e: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  let res: Response
  try {
    res = await fetch(`/api/conversations/${conversationId}/messages`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${tokens.customer() ?? ''}` },
      body: JSON.stringify({ text }),
      signal,
    })
  } catch (e) {
    if ((e as Error).name === 'AbortError') return
    throw new ApiError(0, 'Can’t reach the support server. Check your connection and try again.')
  }
  if (!res.ok || !res.body) {
    let detail = res.statusText
    try {
      detail = (await res.json()).detail ?? detail
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, String(detail))
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let idx: number
    while ((idx = buffer.indexOf('\n\n')) !== -1) {
      const chunk = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      for (const line of chunk.split('\n')) {
        if (line.startsWith('data: ')) {
          try {
            onEvent(JSON.parse(line.slice(6)) as StreamEvent)
          } catch {
            /* malformed event: skip */
          }
        }
      }
    }
  }
}

// ---- staff types ------------------------------------------------------------------------------
export interface QueueConversation extends Conversation {
  customer_name: string
  customer_tier: string
  last_role: string | null
  last_message: string | null
}

export interface Ticket {
  id: string
  customer_id: string
  customer_name?: string
  conversation_id: string | null
  subject: string
  description: string
  category: string
  priority: string
  status: 'open' | 'resolved'
  related_action_id: string | null
  created_at: string
}

export interface StaffQueue {
  conversations: QueueConversation[]
  tickets: Ticket[]
  approvals: Action[]
}

export interface StaffStats {
  conversations: number
  escalated: number
  resolved_by_ai_rate: number | null
  actions_executed: number
  actions_awaiting_approval: number
  refunded_total: number
  open_tickets: number
  median_reply_ms: number | null
}

export interface RawMessage {
  id: number
  role: 'user' | 'assistant' | 'tool' | 'human_agent' | 'event'
  content: string | null
  tool_calls: { id: string; name: string; arguments: string }[] | null
  tool_call_id: string | null
  name: string | null
  metadata: MessageMeta & { label?: string; ok?: boolean }
  created_at: string
}

export interface StaffConversation {
  conversation: Conversation
  customer: Customer
  messages: RawMessage[]
  actions: Action[]
  orders: Order[]
  tickets: Ticket[]
}
