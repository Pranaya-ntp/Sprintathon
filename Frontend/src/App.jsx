import { useState } from 'react'
import demoCsv from '../demo_fake_bank_statement.csv?raw'

const rs = (n) => '₹' + Math.round(n).toLocaleString('en-IN')

export default function App() {
  const [page, setPage] = useState('Home')
  const [file, setFile] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [subs, setSubs] = useState(null)
  const [marks, setMarks] = useState({})

  async function pick(f) {
    setFile(null)
    setError('')
    if (!f) return
    if (!f.name.toLowerCase().endsWith('.csv')) return setError('Choose a .csv file')
    const header = (await f.text()).split('\n')[0].toLowerCase()
    const cols = header.split(',').map((c) => c.replace(/"/g, '').trim())
    const missing = ['date', 'payee', 'amount'].filter((c) => !cols.includes(c))
    if (missing.length) return setError('Missing columns: ' + missing.join(', '))
    setFile(f)
  }

  async function analyze(statement = file) {
    if (!statement) return
    setLoading(true)
    setError('')
    try {
      const form = new FormData()
      form.append('file', statement)
      const res = await fetch('/analyze', { method: 'POST', body: form })
      if (!res.ok) throw new Error()
      const { data } = await res.json()
setSubs(data.subscriptions.map((s) => {
  const hike = data.alerts.find((a) => a.alert_type === 'price_increase' && a.payee === s.payee)
  return {
    payee: s.payee,
    count: s.occurrences,
    monthly_cost: s.latest_monthly_charge,
    yearly_cost: s.estimated_yearly_cost,
    status: s.classification.replaceAll('_', ' '),
    previous_price: hike?.values.previous_amount,
    current_price: hike?.values.latest_amount,
  }
}))
      setMarks({})
      setPage('Dashboard')
    } catch {
      setError('Analysis failed. Check that Flask is running.')
    }
    setLoading(false)
  }

  function runDemo() {
    const demoFile = new File([demoCsv], 'demo_fake_bank_statement.csv', { type: 'text/csv' })
    setFile(demoFile)
    setPage('Upload')
    analyze(demoFile)
  }

  const list = subs || []
  const monthly = list.reduce((t, s) => t + s.monthly_cost, 0)
  const yearly = list.reduce((t, s) => t + s.yearly_cost, 0)
  const hikes = list.filter((s) => s.previous_price && s.current_price > s.previous_price)
  const max = Math.max(1, ...list.map((s) => s.monthly_cost))

  return (
    <div className="app-shell">
      <nav className="topbar">
        <button className="brand" onClick={() => setPage('Home')} aria-label="LeakLens home">
          <span className="brand-mark"><span /></span>
          <span>LeakLens</span>
        </button>
        <div className="nav-links">
          {['Home', 'Upload', 'Dashboard'].map((p) => (
            <button key={p} className={page === p ? 'nav-link active' : 'nav-link'} onClick={() => setPage(p)}>
              {p}
            </button>
          ))}
        </div>
      </nav>

      <main className="main-content">
        {page === 'Home' && (
          <section className="hero">
            <div className="hero-copy">
              <div className="eyebrow"><span /> Money clarity, finally</div>
              <h1>Stop subscriptions from quietly <em>draining</em> you.</h1>
              <p className="hero-lead">LeakLens scans your statement to find forgotten renewals, unexpected hikes, and recurring costs you can live without.</p>
              <div className="hero-actions">
                <button className="primary-button" onClick={() => setPage('Upload')}>Scan my statement <span>↗</span></button>
                <button className="text-button" onClick={runDemo}>View demo <span>→</span></button>
              </div>
              <div className="trust-row">
                <div className="avatars"><i>AM</i><i>RK</i><i>SL</i></div>
                <p><b>2,400+ statements</b><br />scanned this month</p>
              </div>
            </div>

            <div className="hero-art" aria-hidden="true">
              <div className="orbit orbit-one" />
              <div className="orbit orbit-two" />
              <div className="red-disc"><span>₹</span></div>
              <div className="float-card float-netflix">
                <span className="app-icon netflix-icon">N</span>
                <div><small>Entertainment</small><b>Netflix</b></div>
                <strong>₹649</strong>
              </div>
              <div className="float-card float-cloud">
                <span className="app-icon cloud-icon">☁</span>
                <div><small>Storage</small><b>Cloud Plus</b></div>
                <strong>₹299</strong>
              </div>
              <div className="float-card float-alert">
                <span className="alert-icon">↗</span>
                <div><small>Price alert</small><b>₹250 / year</b></div>
              </div>
              <div className="receipt">
                <div className="receipt-top"><span>SUBSCRIPTIONS</span><b>2026</b></div>
                <div className="receipt-total"><small>Monthly spend</small><strong>₹1,847</strong></div>
                <div className="receipt-row"><span>Detected</span><b>08</b></div>
                <div className="receipt-row"><span>Potential savings</span><b>₹2,388</b></div>
                <div className="receipt-dots" />
              </div>
            </div>
          </section>
        )}

        {page === 'Upload' && (
          <section className="upload-page">
            <div className="section-heading">
              <div><div className="eyebrow"><span /> Upload</div><h2>Bring your statement</h2></div>
              <p>We only analyse recurring patterns. Your file stays local to the analysis session.</p>
            </div>
            <label className={file ? 'drop-zone has-file' : 'drop-zone'}
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => { e.preventDefault(); pick(e.dataTransfer.files[0]) }}>
              <input type="file" accept=".csv" onChange={(e) => pick(e.target.files[0])} />
              <span className="upload-icon">{file ? '✓' : '↑'}</span>
              <strong>{file ? file.name : 'Drop your CSV statement here'}</strong>
              <small>{file ? 'Ready to analyse' : 'or click to browse · Max 10 MB'}</small>
              <div className="format-pill">date <span>·</span> payee <span>·</span> amount</div>
            </label>
            {error && <p className="error">{error}</p>}
            <button className="demo-button" disabled={loading} onClick={runDemo}>
              {loading ? 'Analysing demo…' : 'No CSV? Run the demo with fictional data →'}
            </button>
            <div className="upload-footer">
              <p><span>01</span> Export CSV from your bank</p>
              <p><span>02</span> Upload and scan</p>
              <button className="primary-button" disabled={!file || loading} onClick={analyze}>
                {loading ? 'Analysing…' : 'Analyse statement'} <span>→</span>
              </button>
            </div>
          </section>
        )}

        {page === 'Dashboard' && !subs && (
          <section className="empty-dashboard">
            <div className="empty-icon">↗</div>
            <h2>No statement to scan yet</h2>
            <p>Upload a CSV to reveal subscriptions and savings.</p>
            <button className="primary-button" onClick={() => setPage('Upload')}>Upload CSV <span>→</span></button>
          </section>
        )}

        {page === 'Dashboard' && subs && (
          <section className="dashboard-page">
            <div className="section-heading">
              <div><div className="eyebrow"><span /> Analysis complete</div><h2>Your spending, uncovered.</h2></div>
              <button className="secondary-button" onClick={() => setPage('Upload')}>Upload another</button>
            </div>
            <div className="metric-grid">
              <div className="metric-card"><small>Subscriptions</small><strong>{list.length}</strong><span>Recurring services</span></div>
              <div className="metric-card"><small>Monthly cost</small><strong>{rs(monthly)}</strong><span>Average per month</span></div>
              <div className="metric-card featured"><small>Yearly cost</small><strong>{rs(yearly)}</strong><span>Annual impact</span></div>
              <div className="metric-card"><small>Price hikes</small><strong>{hikes.length}</strong><span>Need attention</span></div>
            </div>

            {hikes.map((s) => (
              <div className="alert-card" key={s.payee}>
                <div className="alert-symbol">↗</div>
                <div><small>Price increase detected</small><b>{s.payee}</b></div>
                <p>{rs(s.previous_price)} <span>→</span> {rs(s.current_price)}</p>
                <strong>+{((s.current_price / s.previous_price - 1) * 100).toFixed(1)}%</strong>
              </div>
            ))}

            <div className="table-card">
              <table>
                <thead><tr><th>Payee</th><th>Count</th><th>Monthly</th><th>Yearly</th><th>Status</th><th>Review</th></tr></thead>
                <tbody>
                  {list.map((s) => (
                    <tr key={s.payee}>
                      <td>{s.payee}</td><td>{s.count}</td><td>{rs(s.monthly_cost)}</td><td>{rs(s.yearly_cost)}</td><td>{s.status}</td>
                      <td>
                        <select value={marks[s.payee] || 'Review'} onChange={(e) => setMarks({ ...marks, [s.payee]: e.target.value })}>
                          <option>Keep</option><option>Review</option><option>Unwanted</option>
                        </select>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div className="spend-list">
              {list.map((s) => (
                <div className="spend-row" key={s.payee}>
                  <div className="spend-name"><span>{s.payee.charAt(0)}</span><b>{s.payee}</b></div>
                  <div className="spend-bar"><i style={{ width: (s.monthly_cost / max) * 100 + '%' }} /></div>
                  <strong>{rs(s.monthly_cost)}<small>/mo</small></strong>
                </div>
              ))}
            </div>
          </section>
        )}
      </main>
    </div>
  )
}
