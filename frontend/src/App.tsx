import { useEffect, useState } from 'react'
import { tokens } from './api'
import { SignIn } from './pages/SignIn'
import { Chat } from './pages/Chat'
import { Console } from './pages/Console'

export default function App() {
  const [path, setPath] = useState(window.location.pathname)
  const [customerToken, setCustomerToken] = useState(tokens.customer())

  useEffect(() => {
    const onPop = () => setPath(window.location.pathname)
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  if (path.startsWith('/console')) return <Console />

  if (!customerToken) {
    return (
      <SignIn
        onSignedIn={(t) => {
          tokens.setCustomer(t)
          setCustomerToken(t)
        }}
      />
    )
  }
  return (
    <Chat
      onSignOut={() => {
        tokens.setCustomer(null)
        setCustomerToken(null)
      }}
    />
  )
}
