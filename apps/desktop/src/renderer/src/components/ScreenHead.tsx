import type { ReactNode } from 'react'

/** A screen's title, one line of context under it, and its actions on the right. */
export function ScreenHead({ title, sub, children }: { title: 'Queue' | 'Library' | 'Models' | 'Settings'; sub?: ReactNode; children?: ReactNode }) {
  return (
    <div className="screen-head">
      <div className="screen-heading">
        <span className={`relic ${title.toLowerCase()}`} aria-hidden />
        <div className="screen-title">
          <h1>{title}</h1>
          {sub !== undefined && <p className="sub">{sub}</p>}
        </div>
      </div>
      {children && <div className="screen-actions">{children}</div>}
    </div>
  )
}

/** Shortcuts for the long configuration screens. Focus follows the jump for keyboard users. */
export function SectionLinks({ label, links }: { label: string; links: [string, string][] }) {
  return (
    <nav className="section-links" aria-label={label}>
      {links.map(([id, text]) => (
        <button
          key={id}
          type="button"
          onClick={() => {
            const section = document.getElementById(id)
            section?.focus({ preventScroll: true })
            section?.scrollIntoView({ block: 'start' })
          }}
        >
          {text}
        </button>
      ))}
    </nav>
  )
}

export function SectionHead({ children }: { children: ReactNode }) {
  return (
    <div className="section-head">
      <h2>{children}</h2>
    </div>
  )
}
