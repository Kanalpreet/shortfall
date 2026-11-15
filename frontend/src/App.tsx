const stages = [
  {
    number: '01',
    title: 'Gap Atlas',
    description: 'See where expected payments and invoice balances leave a gap.',
    status: 'Planned',
  },
  {
    number: '02',
    title: 'Cause Lens',
    description: 'Understand the evidence and potential causes behind each dispute.',
    status: 'Planned',
  },
  {
    number: '03',
    title: 'Resolution Navigator',
    description: 'Review a clear path toward resolving an invoice dispute.',
    status: 'Planned',
  },
]

function App() {
  return (
    <main className="app-shell">
      <nav className="navbar px-4 px-lg-5 py-3">
        <a className="brand d-flex align-items-center gap-2 text-decoration-none" href="#home" aria-label="Shortfall home">
          <span className="brand-mark">s</span>
          <span>shortfall</span>
        </a>
        <span className="workspace-label">RECOVERY WORKSPACE</span>
      </nav>

      <div className="container py-5" id="home">
        <section className="welcome-panel p-4 p-lg-5 mb-4">
          <div className="eyebrow mb-3">INVOICE DISPUTE &amp; PAYMENT RECOVERY</div>
          <div className="row align-items-end g-4">
            <div className="col-lg-8">
              <h1 className="display-title mb-3">A clearer path from dispute to payment.</h1>
              <p className="lead-copy mb-0">Shortfall brings the signals, context, and next steps for invoice recovery into one focused workspace.</p>
            </div>
            <div className="col-lg-4 text-lg-end">
              <span className="setup-badge"><span className="status-dot" /> Foundation preview</span>
            </div>
          </div>
        </section>

        <section aria-labelledby="stages-heading">
          <div className="section-heading d-flex justify-content-between align-items-end mb-3">
            <div>
              <div className="eyebrow mb-2">THE WORKFLOW</div>
              <h2 id="stages-heading" className="h4 mb-0">Three stages, one recovery journey</h2>
            </div>
            <span className="text-secondary small d-none d-sm-inline">Product preview</span>
          </div>
          <div className="row g-3">
            {stages.map((stage) => (
              <div className="col-md-4" key={stage.number}>
                <article className="stage-card h-100 p-4">
                  <div className="d-flex justify-content-between align-items-center mb-4">
                    <span className="stage-number">{stage.number}</span>
                    <span className="planned-badge">{stage.status}</span>
                  </div>
                  <h3 className="h5 mb-2">{stage.title}</h3>
                  <p className="stage-description mb-0">{stage.description}</p>
                </article>
              </div>
            ))}
          </div>
        </section>

        <footer className="mt-5 pt-3 d-flex justify-content-between flex-wrap gap-2">
          <span>Shortfall <span className="footer-separator">/</span> Project foundation</span>
          <span>Designed for clarity and control</span>
        </footer>
      </div>
    </main>
  )
}

export default App
