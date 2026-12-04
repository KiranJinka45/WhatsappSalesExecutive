import React, { useState, useEffect, lazy, Suspense } from 'react';
import { apiFetch } from './api';
import { UserButton, useClerk, useUser } from '@clerk/react';

// Lazily load components to minimize initial JS bundle size and speed up page load (Vite automatic code-splitting)
const Landing = lazy(() => import('./components/Landing'));
const Auth = lazy(() => import('./components/Auth'));
const Onboarding = lazy(() => import('./components/Onboarding'));
const Conversations = lazy(() => import('./components/Conversations'));
const Catalog = lazy(() => import('./components/Catalog'));
const Settings = lazy(() => import('./components/Settings'));
const Analytics = lazy(() => import('./components/Analytics'));
const Integrations = lazy(() => import('./components/Integrations'));
const PublicCatalog = lazy(() => import('./components/PublicCatalog'));
const ReconciliationQueue = lazy(() => import('./components/ReconciliationQueue'));

// Shimmer Loader for lazy loaded sections
const LazyShimmer = () => (
  <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem', padding: '2rem', width: '100%', height: '100%', minHeight: '300px' }}>
    <div style={{ height: '40px', width: '40%', background: 'rgba(255, 255, 255, 0.05)', borderRadius: '4px', animation: 'pulse 1.5s infinite ease-in-out' }} />
    <div style={{ height: '200px', width: '100%', background: 'rgba(255, 255, 255, 0.03)', borderRadius: '8px', animation: 'pulse 1.5s infinite ease-in-out' }} />
  </div>
);

export default function App() {
  const { isSignedIn: isClerkSignedIn, user: clerkUser } = useUser();
  const clerk = useClerk();
  const [token, setToken] = useState(null);
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [checkingAuth, setCheckingAuth] = useState(true);
  const [activeTab, setActiveTab] = useState('inbox');
  const [brandName, setBrandName] = useState('Closely Boutique');
  const [brandPhone, setBrandPhone] = useState(null);
  const [skipOnboarding, setSkipOnboarding] = useState(false);
  const [publicView, setPublicView] = useState('landing'); // 'landing', 'login', 'signup'
  const [isPublicCatalog, setIsPublicCatalog] = useState(false);
  const [tenantSlug, setTenantSlug] = useState('');
  const [currentUserEmail, setCurrentUserEmail] = useState('');

  useEffect(() => {
    if (isClerkSignedIn && clerkUser) {
      setIsAuthenticated(true);
      setCurrentUserEmail(clerkUser.primaryEmailAddress?.emailAddress || clerkUser.username || '');
      setToken('clerk-auth');
      fetchBrandProfile();
      setCheckingAuth(false);
    }
  }, [isClerkSignedIn, clerkUser]);

  useEffect(() => {
    const handleSessionExpired = () => {
      localStorage.removeItem('closely_token');
      setIsAuthenticated(false);
      setToken(null);
      setPublicView('login');
    };
    window.addEventListener('closely_session_expired', handleSessionExpired);

    // Check if url path is public catalog route: /catalog/:tenant_slug
    const path = window.location.pathname;
    if (path.startsWith('/catalog/')) {
      const slug = path.split('/')[2];
      setTenantSlug(slug || '');
      setIsPublicCatalog(true);
      setCheckingAuth(false);
    } else {
      checkAuth();
    }

    return () => {
      window.removeEventListener('closely_session_expired', handleSessionExpired);
    };
  }, []);

  const checkAuth = async () => {
    try {
      const res = await apiFetch('/api/auth/me');
      if (res.ok) {
        const userData = await res.json();
        setCurrentUserEmail(userData.email || '');
        setIsAuthenticated(true);
        setToken(localStorage.getItem('closely_token') || 'cookie-auth');
        await fetchBrandProfile();
      } else {
        if (!isClerkSignedIn) {
          localStorage.removeItem('closely_token');
          setIsAuthenticated(false);
          setToken(null);
          setBrandPhone(null);
        }
      }
    } catch (err) {
      console.error("Auth check failed:", err);
      if (!isClerkSignedIn) {
        localStorage.removeItem('closely_token');
        setIsAuthenticated(false);
        setToken(null);
        setBrandPhone(null);
      }
    } finally {
      setCheckingAuth(false);
    }
  };

  const fetchBrandProfile = async () => {
    try {
      const res = await apiFetch('/api/brand/profile');
      if (res.ok) {
        const data = await res.json();
        setBrandName(data.name || 'Closely Boutique');
        setBrandPhone(
          data.whatsapp_number ||
          data.whatsapp_phone_number_id ||
          (data.is_whatsapp_connected ? 'connected' : null)
        );
      }
    } catch (err) {
      console.error("Error fetching brand profile:", err);
    }
  };

  const handleLogout = async () => {
    try {
      if (clerk?.signOut) {
        await clerk.signOut();
      }
      await apiFetch('/api/auth/logout', { method: 'POST' });
    } catch (err) {
      console.error("Logout request failed:", err);
    }
    localStorage.removeItem('closely_token');
    setToken(null);
    setIsAuthenticated(false);
    setBrandPhone(null);
    setSkipOnboarding(false);
    setPublicView('landing');
  };

  if (isPublicCatalog) {
    return (
      <Suspense fallback={<div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh', backgroundColor: 'var(--bg-primary)' }}><div className="spinner"></div></div>}>
        <PublicCatalog tenantSlug={tenantSlug} />
      </Suspense>
    );
  }

  if (checkingAuth) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem', justifyContent: 'center', alignItems: 'center', height: '100vh', backgroundColor: 'var(--bg-primary)', color: 'var(--text-primary)' }}>
        <div className="spinner"></div>
        <div style={{ fontWeight: '500', fontSize: '0.9rem', color: 'var(--text-secondary)' }}>Loading Closely AI...</div>
      </div>
    );
  }

  if (!isAuthenticated) {
    if (publicView === 'landing') {
      return (
        <Suspense fallback={<div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh', backgroundColor: 'var(--bg-primary)' }}><div className="spinner"></div></div>}>
          <Landing onNavigate={(view) => setPublicView(view)} />
        </Suspense>
      );
    }
    return (
      <Suspense fallback={<div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh', backgroundColor: 'var(--bg-primary)' }}><div className="spinner"></div></div>}>
        <Auth 
          initialMode={publicView} 
          onLoginSuccess={checkAuth}
          onBackToLanding={() => setPublicView('landing')}
        />
      </Suspense>
    );
  }

  // Authenticated but not onboarded yet
  if (!brandPhone && !skipOnboarding) {
    return (
      <Suspense fallback={<div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh', backgroundColor: 'var(--bg-primary)' }}><div className="spinner"></div></div>}>
        <Onboarding 
          initialBrandName={brandName}
          onOnboardingComplete={(whatsappNum) => {
            setBrandPhone(whatsappNum);
          }}
          onSkipToDashboard={() => setSkipOnboarding(true)}
          onLogout={handleLogout}
        />
      </Suspense>
    );
  }

  return (
    <div style={styles.appContainer}>
      {/* Dashboard Top Header Navigation Bar */}
      <header className="glass-panel dashboard-header-container" style={styles.header}>
        <div style={styles.headerBrand}>
          <span style={styles.logo}>⚡</span>
          <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '0.35rem' }}>
            <h1 style={styles.brandTitle}>{brandName}</h1>
            <span className="badge badge-ai" style={{ fontSize: '0.65rem' }}>Active</span>
          </div>
        </div>

        <nav className="dashboard-nav-bar" style={styles.nav}>
          <button
            className={`btn ${activeTab === 'inbox' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => setActiveTab('inbox')}
          >
            💬 Chats
          </button>
          <button
            className={`btn ${activeTab === 'catalog' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => setActiveTab('catalog')}
          >
            👗 Catalog
          </button>
          <button
            className={`btn ${activeTab === 'settings' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => setActiveTab('settings')}
          >
            ⚙️ Settings
          </button>
          <button
            className={`btn ${activeTab === 'analytics' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => setActiveTab('analytics')}
          >
            📊 Analytics
          </button>
          <button
            className={`btn ${activeTab === 'integrations' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => setActiveTab('integrations')}
          >
            🔌 Integrations
          </button>
          <button
            className={`btn ${activeTab === 'reconciliation' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => setActiveTab('reconciliation')}
          >
            ⚖️ Outbox Queue
          </button>
        </nav>

        <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem' }}>
          {isClerkSignedIn && <UserButton showName />}
          <button className="btn btn-secondary" style={styles.logoutBtn} onClick={handleLogout}>
            Sign Out
          </button>
        </div>
      </header>

      {/* Dynamic Tab Body Render with Lazy Loading & Suspense Shimmer Fallback */}
      <main style={styles.mainContent}>
        <Suspense fallback={<LazyShimmer />}>
          {activeTab === 'inbox' && <Conversations token={token} brandPhone={brandPhone} userEmail={currentUserEmail} />}
          {activeTab === 'catalog' && <Catalog token={token} />}
          {activeTab === 'reconciliation' && <ReconciliationQueue token={token} />}
          {activeTab === 'settings' && <Settings token={token} />}
          {activeTab === 'analytics' && <Analytics token={token} />}
          {activeTab === 'integrations' && <Integrations />}
        </Suspense>
      </main>
    </div>
  );
}

const styles = {
  appContainer: {
    display: 'flex',
    flexDirection: 'column',
    height: '100vh',
    width: '100vw',
    backgroundColor: 'var(--bg-primary)',
  },
  header: {
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    padding: '0.75rem 2rem',
    borderBottom: '1px solid var(--glass-border)',
    borderRadius: 0,
    backgroundColor: 'var(--bg-secondary)',
    marginBottom: '1rem',
  },
  headerBrand: {
    display: 'flex',
    alignItems: 'center',
    gap: '0.75rem',
  },
  logo: {
    fontSize: '1.25rem',
    fontWeight: '800',
    color: 'var(--accent-primary)',
  },
  brandTitle: {
    fontSize: '1.15rem',
    fontWeight: '600',
    fontFamily: 'var(--font-title)',
    display: 'inline-block',
  },
  nav: {
    display: 'flex',
    gap: '0.5rem',
  },
  navBtn: {
    padding: '0.45rem 1rem',
    fontSize: '0.8rem',
    borderRadius: 'var(--border-radius-sm)',
  },
  logoutBtn: {
    padding: '0.45rem 0.85rem',
    fontSize: '0.8rem',
    color: 'var(--text-secondary)',
  },
  mainContent: {
    flex: 1,
    overflow: 'auto',
    padding: '0 2rem 2rem 2rem',
  },
};
