import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'

/** Hero = the real live display, running inside a TV frame. */
export default function Landing() {
  const stageRef = useRef(null)
  const [scale, setScale] = useState(0.4)

  useEffect(() => {
    const el = stageRef.current
    const ro = new ResizeObserver(() => setScale(el.clientWidth / 1920))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  return (
    <main className="landing">
      <nav className="landing-nav">
        <span className="wordmark"><Mark /> Defect Display</span>
        <span className="nav-links">
          <Link to="/user" className="nav-link">User dashboard</Link>
          <Link to="/admin" className="nav-link">Admin dashboard</Link>
        </span>
      </nav>

      <section className="landing-hero">
        <h1>Every defect, understood on the floor.</h1>
        <p className="landing-sub">
          Customer complaints with photos marked correct or defective, explained in Hindi and Tamil,
          on every screen in the plant.
        </p>
        <nav className="choice" aria-label="Choose a dashboard">
          <Link to="/user" className="choice-card">
            <span className="choice-title">User dashboard</span>
            <span className="choice-text">See live quality alerts, defect details and photos. No sign-in.</span>
            <span className="choice-go" aria-hidden="true">Open</span>
          </Link>
          <Link to="/admin" className="choice-card is-admin">
            <span className="choice-title">Admin dashboard</span>
            <span className="choice-text">Create, approve and publish complaints. Sign-in required.</span>
            <span className="choice-go" aria-hidden="true">Sign in</span>
          </Link>
        </nav>
        <Link to="/display" className="choice-tv">Open the factory TV display</Link>
      </section>

      <figure className="tv" aria-label="Live preview of the factory display">
        <div className="tv-bezel">
          <div className="tv-screen" ref={stageRef}>
            <iframe title="Live display" src="/display?embed=1" tabIndex={-1}
              style={{ transform: `scale(${scale})` }} />
          </div>
        </div>
        <div className="tv-stand" aria-hidden="true" />
        <figcaption className="muted small">Live: this is what the factory screens are showing right now.</figcaption>
      </figure>
    </main>
  )
}

export function Mark() {
  return (
    <svg width="22" height="22" viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="8" fill="currentColor" />
      <path d="M7 16.5l3.2 3.2L16 13" stroke="#2FC266" strokeWidth="2.6" fill="none" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M19 12l6 6M25 12l-6 6" stroke="#FF4D40" strokeWidth="2.6" strokeLinecap="round" />
    </svg>
  )
}
