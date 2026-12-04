import { useEffect, useMemo, useState } from 'react'

// Same-origin relative /api in production (Vercel serves the SPA and the
// Python function from one origin). In local dev, vite.config.js proxies
// /api to the FastAPI backend on port 8000. VITE_API_BASE can override.
const API = import.meta.env.VITE_API_BASE || ''

const US_STATES = ['AL','AK','AZ','AR','CA','CO','CT','DE','FL','GA','HI','ID','IL','IN','IA','KS','KY','LA','ME','MD','MA','MI','MN','MS','MO','MT','NE','NV','NH','NJ','NM','NY','NC','ND','OH','OK','OR','PA','RI','SC','SD','TN','TX','UT','VT','VA','WA','WV','WI','WY','DC']
const FALLBACK_NICHES = ['Auto Repair','Bakery','Cafe','Dentist','Electrician','Gym','HVAC','Hair Salon','Hotel','Lawyer','Plumber','Restaurant','Custom']

function scoreClass(s) { return s >= 70 ? 'score-high' : s >= 40 ? 'score-med' : 'score-low' }

function toCSV(rows) {
  const esc = (v) => `"${String(v ?? '').replace(/"/g, '""')}"`
  const header = ['Name','Category','Address','Phone','Email','Website','Opportunity Score']
  const lines = rows.map(l => [l.name, l.category, l.address, l.phone, l.email, l.website, l.opportunity_score].map(esc).join(','))
  return [header.map(esc).join(','), ...lines].join('\n')
}

export default function App() {
  const [niches, setNiches] = useState(FALLBACK_NICHES)
  const [niche, setNiche] = useState('Plumber')
  const [keyword, setKeyword] = useState('')
  const [city, setCity] = useState('')
  const [state, setState] = useState('TX')
  const [limit, setLimit] = useState(25)
  const [formError, setFormError] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [leads, setLeads] = useState([])
  const [searchedFor, setSearchedFor] = useState('')
  const [filter, setFilter] = useState('all')
  const [textFilter, setTextFilter] = useState('')
  const [audits, setAudits] = useState({})       // leadId -> audit result
  const [auditing, setAuditing] = useState({})   // leadId -> bool
  const [view, setView] = useState('search')     // 'search' | 'saved'
  const [saved, setSaved] = useState(() => {
    try { return JSON.parse(localStorage.getItem('lf_saved') || '[]') } catch { return [] }
  })

  useEffect(() => { localStorage.setItem('lf_saved', JSON.stringify(saved)) }, [saved])
  useEffect(() => {
    fetch(`${API}/api/niches`).then(r => r.json()).then(d => { if (d.niches?.length) setNiches(d.niches) }).catch(() => {})
  }, [])

  const savedIds = useMemo(() => new Set(saved.map(s => s.id)), [saved])

  async function onSearch(e) {
    e.preventDefault()
    setFormError('')
    if (!city.trim()) { setFormError('Please enter a city.'); return }
    if (niche === 'Custom' && !keyword.trim()) { setFormError('Please enter a keyword for a custom search (for example: "tattoo").'); return }
    setLoading(true); setError(''); setAudits({})
    try {
      const res = await fetch(`${API}/api/search`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ niche, city: city.trim(), state, limit: Number(limit), keyword: niche === 'Custom' ? keyword.trim() : null }),
      })
      const data = await res.json()
      if (!data.ok) { setError(data.error || 'Search failed. Please try again.'); setLeads([]); setSearchedFor('') }
      else { setLeads(data.leads); setSearchedFor(data.meta.city || `${city}, ${state}`) }
    } catch {
      setError('Could not reach the Lead Finder server. Please try again in a moment.')
      setLeads([]); setSearchedFor('')
    } finally { setLoading(false) }
  }

  async function onAudit(lead) {
    setAuditing(a => ({ ...a, [lead.id]: true }))
    try {
      const res = await fetch(`${API}/api/audit`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url: lead.website }),
      })
      const data = await res.json()
      setAudits(a => ({ ...a, [lead.id]: data }))
    } catch {
      setAudits(a => ({ ...a, [lead.id]: { reachable: false, weakness_score: 100, error: 'Audit request failed. Please try again.' } }))
    } finally { setAuditing(a => ({ ...a, [lead.id]: false })) }
  }

  function toggleSave(lead) {
    setSaved(s => savedIds.has(lead.id) ? s.filter(x => x.id !== lead.id) : [...s, lead])
  }

  const filtered = useMemo(() => {
    let rows = leads
    if (filter === 'nowebsite') rows = rows.filter(l => !l.website)
    if (filter === 'hasphone') rows = rows.filter(l => !!l.phone)
    if (filter === 'weak') rows = rows.filter(l => audits[l.id] && audits[l.id].weakness_score >= 25)
    const q = textFilter.trim().toLowerCase()
    if (q) rows = rows.filter(l => `${l.name} ${l.address} ${l.category}`.toLowerCase().includes(q))
    return rows
  }, [leads, filter, textFilter, audits])

  // Stats are computed FROM the full result set (not the filter) and the
  // counts below are derived from the same `leads` array the table renders,
  // so they always reconcile.
  const stats = useMemo(() => ({
    total: leads.length,
    noWebsite: leads.filter(l => !l.website).length,
    hasPhone: leads.filter(l => !!l.phone).length,
    avg: leads.length ? Math.round((leads.reduce((a, l) => a + l.opportunity_score, 0) / leads.length) * 10) / 10 : 0,
  }), [leads])

  function exportCSV() {
    const blob = new Blob([toCSV(filtered)], { type: 'text/csv' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = 'leads.csv'
    a.click()
    URL.revokeObjectURL(a.href)
  }

  function LeadCard({ lead, showSave = true }) {
    const audit = audits[lead.id]
    return (
      <div className="card" data-testid="lead-card">
        <div className="card-top">
          <h3>{lead.name}</h3>
          <span className={`badge ${scoreClass(lead.opportunity_score)}`} title="Opportunity score">
            {lead.opportunity_score}
          </span>
        </div>
        <p className="muted">{lead.category}{lead.address ? ` · ${lead.address}` : ''}</p>
        <p className="muted">{lead.phone ? `Phone: ${lead.phone}` : 'No phone listed'}{lead.email ? ` · ${lead.email}` : ''}</p>
        <div className="card-actions">
          {lead.website
            ? <a className="btn-link" href={lead.website} target="_blank" rel="noreferrer">Visit website</a>
            : <span className="badge badge-noweb">No website</span>}
          {lead.website && (
            <button className="btn btn-small" disabled={auditing[lead.id]} onClick={() => onAudit(lead)}>
              {auditing[lead.id] ? 'Auditing…' : 'Audit website'}
            </button>
          )}
          {showSave && (
            <button className="btn btn-small" onClick={() => toggleSave(lead)}>
              {savedIds.has(lead.id) ? 'Saved ✓' : 'Save lead'}
            </button>
          )}
          {!showSave && (
            <button className="btn btn-small" onClick={() => toggleSave(lead)}>Remove</button>
          )}
        </div>
        {audit && (
          <div className="audit-box">
            {audit.error && !audit.reachable
              ? <p><strong>Website weakness: 100/100</strong> — {audit.error}</p>
              : <>
                  <p><strong>Website weakness: {audit.weakness_score}/100</strong>
                     {' · '}{audit.reachable ? 'Reachable' : 'Not reachable'}
                     {' · '}{audit.https ? 'HTTPS ✓' : 'No HTTPS'}
                     {' · '}{audit.response_time_ms != null ? `${audit.response_time_ms} ms` : '—'}</p>
                  <p className="muted">
                    {audit.title ? `Title: ${audit.title} · ` : ''}
                    Mobile viewport: {audit.has_viewport ? 'Yes' : 'No'} · Phone on page: {audit.has_phone ? 'Yes' : 'No'} · Email on page: {audit.has_email ? 'Yes' : 'No'}
                  </p>
                </>}
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="page">
      <header className="header">
        <div className="header-inner">
          <span className="logo">Lead Finder</span>
          <nav>
            <button className={view === 'search' ? 'nav-active' : 'nav-btn'} onClick={() => setView('search')}>Search</button>
            <button className={view === 'saved' ? 'nav-active' : 'nav-btn'} onClick={() => setView('saved')}>
              Saved leads ({saved.length})
            </button>
          </nav>
        </div>
      </header>

      <main className="main">
        {view === 'saved' ? (
          <>
            <h1>Saved leads ({saved.length})</h1>
            {saved.length === 0
              ? <p className="muted">No saved leads yet. Search for businesses and tap “Save lead”.</p>
              : <div className="grid">{saved.map(l => <LeadCard key={l.id} lead={l} showSave={false} />)}</div>}
          </>
        ) : (
          <>
            <h1>Find small-business leads</h1>
            <p className="muted">Pick a trade, enter a US city, and get businesses sorted by how much they need a better online presence.</p>
            <form className="search-form" onSubmit={onSearch}>
              <label>Business type
                <select value={niche} onChange={e => setNiche(e.target.value)}>
                  {niches.map(n => <option key={n} value={n}>{n === 'Custom' ? 'Custom keyword…' : n}</option>)}
                </select>
              </label>
              {niche === 'Custom' && (
                <label>Keyword
                  <input value={keyword} onChange={e => setKeyword(e.target.value)} placeholder='e.g. tattoo' />
                </label>
              )}
              <label>City
                <input value={city} onChange={e => setCity(e.target.value)} placeholder="e.g. Fort Worth" />
              </label>
              <label>State
                <select value={state} onChange={e => setState(e.target.value)}>
                  {US_STATES.map(s => <option key={s} value={s}>{s}</option>)}
                </select>
              </label>
              <label>Max results
                <select value={limit} onChange={e => setLimit(e.target.value)}>
                  {[10, 25, 50, 100].map(n => <option key={n} value={n}>{n}</option>)}
                </select>
              </label>
              <button className="btn btn-primary" type="submit" disabled={loading}>
                {loading ? 'Searching…' : 'Search leads'}
              </button>
            </form>
            {formError && <p className="error" role="alert">{formError}</p>}

            {loading && <p className="muted">Searching OpenStreetMap… this can take up to a minute.</p>}
            {error && <p className="error" role="alert">{error}</p>}

            {!loading && !error && searchedFor && leads.length === 0 && (
              <p className="muted">No businesses found for this search in {searchedFor}. OpenStreetMap coverage varies by city — try a nearby city or a different business type.</p>
            )}

            {leads.length > 0 && (
              <>
                <div className="stats">
                  <div><strong>{stats.total}</strong><span>Total found</span></div>
                  <div><strong>{stats.noWebsite}</strong><span>No website</span></div>
                  <div><strong>{stats.hasPhone}</strong><span>Has phone</span></div>
                  <div><strong>{stats.avg}</strong><span>Avg opportunity score</span></div>
                </div>
                <p className="muted">Results for {searchedFor}, sorted by opportunity score (highest first).</p>
                <div className="toolbar">
                  <div className="filters" role="group" aria-label="Filters">
                    {[['all','All'],['nowebsite','No website'],['weak','Weak website'],['hasphone','Has phone']].map(([k, label]) => (
                      <button key={k} className={filter === k ? 'chip chip-active' : 'chip'} onClick={() => setFilter(k)}>{label}</button>
                    ))}
                  </div>
                  <input className="text-filter" value={textFilter} onChange={e => setTextFilter(e.target.value)} placeholder="Filter by name or address…" />
                  <button className="btn" onClick={exportCSV} disabled={filtered.length === 0}>
                    Export CSV ({filtered.length})
                  </button>
                </div>
                {filter === 'weak' && Object.keys(audits).length === 0 && (
                  <p className="muted">Run “Audit website” on a lead first — this filter shows audited sites with a weakness score of 25 or more.</p>
                )}
                {filtered.length === 0
                  ? <p className="muted">No leads match the current filter.</p>
                  : <div className="grid">{filtered.map(l => <LeadCard key={l.id} lead={l} />)}</div>}
              </>
            )}
          </>
        )}
      </main>
      <footer className="footer">
        <p>Data: OpenStreetMap (free, community-maintained). Coverage is incomplete and sometimes out of date — always verify a lead on its own website before contacting it. Opportunity score: no website +50, no phone +20, no email +15, no opening hours +15.</p>
      </footer>
    </div>
  )
}
