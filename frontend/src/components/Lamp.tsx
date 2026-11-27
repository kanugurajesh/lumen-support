/** Lumi's avatar: a small lamp that warms up while the assistant is working. */
export function Lamp({ on = false, size = 32 }: { on?: boolean; size?: number }) {
  return (
    <span
      className={`lamp${on ? ' lamp--on' : ''}`}
      style={{ width: size, height: size }}
      role="img"
      aria-label={on ? 'Lumi is working' : 'Lumi'}
    >
      <span className="lamp__halo" />
      <span className="lamp__core" />
    </span>
  )
}

export function SpecialistAvatar({ name, size = 32 }: { name: string; size?: number }) {
  const initials = name
    .split(' ')
    .map((p) => p[0])
    .join('')
    .slice(0, 2)
  return (
    <span className="specialist-avatar" style={{ width: size, height: size }} aria-hidden>
      {initials}
    </span>
  )
}
