import React from 'react';

export function LegalPages({ type = 'privacy', onBack, onNavigate }) {
  const isPrivacy = type === 'privacy';

  return (
    <div style={styles.page}>
      <header style={styles.header} className="landing-header">
        <div style={styles.brand} onClick={onBack} role="button" tabIndex={0}>
          <span style={{ fontSize: '1.35rem' }}>🛍️</span>
          <span>Closely AI</span>
        </div>
        <div style={styles.navActions}>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => onNavigate(isPrivacy ? 'terms' : 'privacy')}
          >
            {isPrivacy ? 'Terms of Service' : 'Privacy Policy'}
          </button>
          <button type="button" className="btn btn-primary" onClick={onBack}>
            Back to Home
          </button>
        </div>
      </header>

      <main style={styles.container}>
        <article className="glass-card" style={styles.card}>
          <p style={styles.kicker}>{isPrivacy ? 'Privacy & Data Protection' : 'Platform Agreement'}</p>
          <h1 style={styles.title}>{isPrivacy ? 'Privacy Policy' : 'Terms of Service'}</h1>
          <p style={styles.updated}>Effective Date: December 6, 2026 · Closely Technologies Inc.</p>

          {isPrivacy ? (
            <>
              <section style={styles.section}>
                <h2 style={styles.h2}>1. Information We Process</h2>
                <p style={styles.p}>
                  Closely AI processes merchant account registration details (name, business email, boutique name),
                  catalog inventory metadata, and end-customer messaging threads received through connected WhatsApp
                  Business API and Instagram Graph API channels solely to automate conversational commerce on your behalf.
                </p>
              </section>
              <section style={styles.section}>
                <h2 style={styles.h2}>2. Multi-Tenant Isolation & Security</h2>
                <p style={styles.p}>
                  All merchant data is isolated in PostgreSQL using enforced Row-Level Security (RLS) scoped strictly
                  to your organization ID. Channel access tokens are encrypted at rest using AES-based Fernet encryption,
                  and session credentials are stored in HTTP-only cookies or verified RS256 Clerk sessions.
                </p>
              </section>
              <section style={styles.section}>
                <h2 style={styles.h2}>3. Payments & Third-Party Processors</h2>
                <p style={styles.p}>
                  Dynamic UPI payment links route customer payments directly to your configured NPCI VPA without
                  Closely AI holding funds. Infrastructure subprocessors include cloud PostgreSQL hosting, Redis queuing,
                  and Meta Platform APIs strictly necessary to deliver service functionality.
                </p>
              </section>
              <section style={styles.section}>
                <h2 style={styles.h2}>4. Your Rights & Account Deletion</h2>
                <p style={styles.p}>
                  You may disconnect channels, export product catalogs, or permanently delete your account and
                  associated workspace data at any time from Settings → Danger Zone → Delete Account.
                </p>
              </section>
            </>
          ) : (
            <>
              <section style={styles.section}>
                <h2 style={styles.h2}>1. Acceptance of Terms</h2>
                <p style={styles.p}>
                  By creating a Closely AI workspace or connecting a Meta WhatsApp Business / Instagram account,
                  you agree to operate in compliance with applicable commerce laws and Meta Platform messaging policies.
                </p>
              </section>
              <section style={styles.section}>
                <h2 style={styles.h2}>2. Merchant Responsibilities & Operating Modes</h2>
                <p style={styles.p}>
                  Merchants are responsible for accurate SKU pricing, stock counts, refund policies, and UPI payee details.
                  Closely AI provides Shadow, Human Approval, and Autonomous operating modes alongside an Emergency Kill
                  Switch so merchants retain full operational oversight over outbound customer messages.
                </p>
              </section>
              <section style={styles.section}>
                <h2 style={styles.h2}>3. Acceptable Use & Rate Limits</h2>
                <p style={styles.p}>
                  Automated unsolicited spam, deceptive pricing, or unauthorized credential sharing is strictly prohibited
                  and may result in immediate API throttling or workspace suspension.
                </p>
              </section>
              <section style={styles.section}>
                <h2 style={styles.h2}>4. Termination</h2>
                <p style={styles.p}>
                  You may terminate your use at any time via self-serve account deletion in Dashboard Settings. Upon
                  deletion, active Meta tokens are cleared and workspace records are deactivated per our Privacy Policy.
                </p>
              </section>
            </>
          )}
        </article>
      </main>
    </div>
  );
}

const styles = {
  page: {
    minHeight: '100vh',
    backgroundColor: '#F8FAFC',
    color: '#0F172A',
  },
  header: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    padding: '1.25rem 2rem',
    maxWidth: '1100px',
    margin: '0 auto',
  },
  brand: {
    display: 'flex',
    alignItems: 'center',
    gap: '0.5rem',
    fontWeight: '800',
    fontSize: '1.25rem',
    cursor: 'pointer',
  },
  navActions: {
    display: 'flex',
    gap: '0.75rem',
    alignItems: 'center',
    flexWrap: 'wrap',
  },
  container: {
    maxWidth: '840px',
    margin: '1rem auto 4rem',
    padding: '0 1.25rem',
  },
  card: {
    background: '#FFFFFF',
    borderRadius: '16px',
    padding: '2rem',
    border: '1px solid #E2E8F0',
  },
  kicker: {
    margin: 0,
    fontSize: '0.8rem',
    fontWeight: '700',
    textTransform: 'uppercase',
    letterSpacing: '0.06em',
    color: '#6366F1',
  },
  title: {
    margin: '0.35rem 0 0.25rem',
    fontSize: '2rem',
    fontWeight: '800',
  },
  updated: {
    margin: '0 0 1.75rem',
    color: '#64748B',
    fontSize: '0.9rem',
  },
  section: {
    marginBottom: '1.4rem',
  },
  h2: {
    margin: '0 0 0.4rem',
    fontSize: '1.1rem',
    fontWeight: '700',
    color: '#1E293B',
  },
  p: {
    margin: 0,
    color: '#475569',
    lineHeight: '1.65',
    fontSize: '0.95rem',
  },
};
