import React from 'react';

export function NotFound({ requestedPath, isAuthenticated, onGoHome, onNavigate }) {
  return (
    <div style={styles.page}>
      <div className="glass-card" style={styles.card}>
        <div style={styles.code}>404</div>
        <h1 style={styles.title}>Page not found</h1>
        <p style={styles.desc}>
          We couldn&apos;t find <code>{requestedPath || '/unknown'}</code>. It may have been moved or doesn&apos;t exist.
        </p>
        <div style={styles.actions}>
          <button type="button" className="btn btn-primary" onClick={onGoHome}>
            {isAuthenticated ? 'Back to Dashboard' : 'Back to Home'}
          </button>
          {onNavigate && (
            <button type="button" className="btn btn-secondary" onClick={() => onNavigate('privacy')}>
              Privacy Policy
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

const styles = {
  page: {
    minHeight: '100vh',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    padding: '1.5rem',
    backgroundColor: '#F8FAFC',
  },
  card: {
    maxWidth: '460px',
    width: '100%',
    padding: '2.5rem 2rem',
    textAlign: 'center',
    background: '#FFFFFF',
    borderRadius: '16px',
    border: '1px solid #E2E8F0',
  },
  code: {
    fontSize: '4rem',
    fontWeight: '900',
    lineHeight: 1,
    color: '#6366F1',
    marginBottom: '0.5rem',
  },
  title: {
    margin: '0 0 0.75rem',
    fontSize: '1.65rem',
    fontWeight: '800',
    color: '#0F172A',
  },
  desc: {
    margin: '0 0 1.75rem',
    color: '#475569',
    fontSize: '0.95rem',
    lineHeight: '1.6',
  },
  actions: {
    display: 'flex',
    gap: '0.75rem',
    justifyContent: 'center',
    flexWrap: 'wrap',
  },
};
