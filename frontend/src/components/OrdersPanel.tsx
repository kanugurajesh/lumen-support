import { useState } from 'react'
import { ChevronDown, MessageSquare } from 'lucide-react'
import type { Order } from '../api'
import { money, ORDER_STATUS, shortDate } from '../format'

function OrderRow({ order, onAsk }: { order: Order; onAsk?: (o: Order) => void }) {
  const [open, setOpen] = useState(false)
  const st = ORDER_STATUS[order.status] ?? { label: order.status, tone: 'neutral' }
  const when =
    order.status === 'delivered'
      ? `Delivered ${shortDate(order.delivered_at)}`
      : order.status === 'cancelled'
        ? `Placed ${shortDate(order.placed_at)}`
        : order.estimated_delivery
          ? `Arriving ${shortDate(order.estimated_delivery)}`
          : `Placed ${shortDate(order.placed_at)}`
  return (
    <li className="order">
      <button className="order__head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="order__id">{order.id}</span>
        <span className={`pill pill--${st.tone}`}>{st.label}</span>
        <span className="order__meta">
          {when}, {money(order.total)}
        </span>
        <span className="order__first">
          {order.items[0]?.name}
          {order.items.length > 1 ? ` + ${order.items.length - 1} more` : ''}
        </span>
        <ChevronDown size={16} className={`order__chev${open ? ' order__chev--open' : ''}`} aria-hidden />
      </button>
      {open && (
        <div className="order__body">
          <ul className="order__items">
            {order.items.map((i, idx) => (
              <li key={idx}>
                <span>
                  {i.name}
                  {i.quantity > 1 ? ` ×${i.quantity}` : ''}
                  {i.final_sale && <em className="tag">Final sale</em>}
                  {i.refunded_quantity > 0 && <em className="tag tag--good">Refunded</em>}
                </span>
                <span>{money(i.price)}</span>
              </li>
            ))}
          </ul>
          {order.tracking_number && (
            <p className="order__tracking">
              {order.carrier}, tracking {order.tracking_number}
            </p>
          )}
          {onAsk && (
            <button className="btn btn--outline btn--small" onClick={() => onAsk(order)}>
              <MessageSquare size={14} aria-hidden /> Ask Lumi about this order
            </button>
          )}
        </div>
      )}
    </li>
  )
}

export function OrdersPanel({ orders, onAsk }: { orders: Order[]; onAsk?: (o: Order) => void }) {
  if (!orders.length) return <p className="empty">No orders on this account yet.</p>
  return (
    <ul className="orders">
      {orders.map((o) => (
        <OrderRow key={o.id} order={o} onAsk={onAsk} />
      ))}
    </ul>
  )
}
