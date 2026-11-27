import { useEffect, useState } from 'react'
import { Headset } from 'lucide-react'
import { api, ApiError, type Customer } from '../api'
import { Lamp } from '../components/Lamp'
import { tierLabel } from '../format'
import { navigate } from '../nav'

const BLURB: Record<string, string> = {
  cus_maya: 'Has a parcel in transit, an order still being packed, and a recent delivery with a Final Sale vase.',
  cus_james: 'Just received a $899 sofa, has an unshipped kitchen order, and a rug bought on clearance.',
  cus_sofia: 'Has a speaker out for delivery, an air purifier past its return window, and a parcel that stopped moving.',
}

export function SignIn({ onSignedIn }: { onSignedIn: (token: string) => void }) {
  const [customers, setCustomers] = useState<Customer[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)

  const fetchCustomers = () => api.demoCustomers().then(setCustomers).catch((e: ApiError) => setError(e.message))
  const load = () => {
    setError(null)
    fetchCustomers()
  }
  useEffect(() => {
    fetchCustomers()
  }, [])

  const signIn = async (id: string) => {
    setBusy(id)
    setError(null)
    try {
      const r = await api.login(id)
      onSignedIn(r.token)
    } catch (e) {
      setError((e as ApiError).message)
      setBusy(null)
    }
  }

  return (
    <main className="signin">
      <div className="signin__intro">
        <div className="brand brand--large">
          <Lamp size={44} on />
          <span>Lumen Home</span>
        </div>
        <h1>Help with your orders, any time.</h1>
        <p className="signin__lede">
          Lumi, our support assistant, can track parcels, explain our policies, cancel or refund orders once you confirm,
          and bring in a person from our team whenever you want.
        </p>
      </div>

      <section className="signin__panel" aria-labelledby="signin-title">
        <h2 id="signin-title">Choose a demo customer</h2>
        <p className="muted">
          This is a demo store with sample accounts. Sign in as one of them to chat with Lumi about their real order
          history.
        </p>
        {error && (
          <p className="alert alert--error">
            {error}
            {!customers && <button className="btn btn--outline btn--small" onClick={load}>Try again</button>}
          </p>
        )}
        {!customers && !error && <p className="muted">Loading accounts…</p>}
        <ul className="customer-list">
          {customers?.map((c) => (
            <li key={c.id}>
              <button className="customer-option" onClick={() => signIn(c.id)} disabled={busy !== null}>
                <span className="customer-option__name">{c.name}</span>
                <span className="customer-option__meta">
                  {tierLabel(c.tier)}, {c.orders} orders
                </span>
                <span className="customer-option__blurb">{BLURB[c.id]}</span>
                <span className="customer-option__cta">{busy === c.id ? 'Signing in…' : `Continue as ${c.name.split(' ')[0]}`}</span>
              </button>
            </li>
          ))}
        </ul>
        <button className="btn btn--outline signin__console" onClick={() => navigate('/console')}>
          <Headset size={16} aria-hidden /> Open the support team console
        </button>
      </section>
    </main>
  )
}
