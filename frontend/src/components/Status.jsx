const STATUS = {
  draft: ['Draft', 'neutral'],
  published: ['On display', 'pass'],
  unpublished: ['Unpublished', 'neutral'],
  archived: ['Archived', 'muted'],
}

export function StatusPill({ status }) {
  const [label, tone] = STATUS[status] || [status, 'neutral']
  return <span className={`pill pill-${tone}`}>{tone === 'pass' && <span className="live-dot" aria-hidden="true" />}{label}</span>
}

const TAMIL = {
  none: ['No Tamil yet', 'muted'],
  draft: ['Tamil awaiting approval', 'amber'],
  approved: ['Tamil approved', 'pass'],
  stale: ['Tamil needs review', 'reject'],
  partial: ['Tamil on some parts', 'amber'],
}

export function TamilPill({ state }) {
  const [label, tone] = TAMIL[state] || [state, 'neutral']
  return <span className={`pill pill-${tone}`}>{label}</span>
}

const HINDI = {
  none: ['No Hindi yet', 'muted'],
  draft: ['Hindi awaiting approval', 'amber'],
  approved: ['Hindi approved', 'pass'],
  stale: ['Hindi needs review', 'reject'],
  partial: ['Hindi on some parts', 'amber'],
}

export function TranslationPill({ state, lang = 'ta' }) {
  if (lang === 'hi') {
    const [label, tone] = HINDI[state] || [state, 'neutral']
    return <span className={`pill pill-${tone}`}>{label}</span>
  }
  return <TamilPill state={state} />
}

// Per-part translation status (server: hindi_status / tamil_status)
const TR_STATUS = {
  pending: ['Pending', 'muted'],
  generated: ['Generated', 'amber'],
  approved: ['Approved', 'pass'],
  failed: ['Failed', 'reject'],
  needs_review: ['Needs Review', 'reject'],
}

export function TranslationStatusPill({ status, name }) {
  const [label, tone] = TR_STATUS[status] || [status || 'Pending', 'neutral']
  return <span className={`pill pill-${tone}`} title={name ? `${name}: ${label}` : undefined}>{label}</span>
}
