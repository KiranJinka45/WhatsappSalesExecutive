import React, { useState, useEffect, lazy, Suspense } from 'react';
import { apiFetch } from './api';
import { UserButton, useClerk, useUser } from '@clerk/react';
import { trackEvent, trackPageView } from './utils/analytics';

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
const LegalPages = lazy(() => import('./components/LegalPages').then((m) => ({ default: m.LegalPages })));
const NotFound = lazy(() => import('./components/NotFound').then((m) => ({ default: m.NotFound })));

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
  const [publicView, setPublicView] = useState('landing'); // 'landing', 'login', 'signup', 'privacy', 'terms', 'notfound'
  const [currentPath, setCurrentPath] = useState(() => (typeof window !== 'undefined' ? window.location.pathname : '/'));
  const [isPublicCatalog, setIsPublicCatalog] = useState(false);
  const [tenantSlug, setTenantSlug] = useState('');
  const [currentUserEmail, setCurrentUserEmail] = useState('');
  const [emailVerified, setEmailVerified] = useState(true);
  const [bannerOtp, setBannerOtp] = useState('');
  const [bannerStatus, setBannerStatus] = useState('');
  const [bannerBusy, setBannerBusy] = useState(false);

  const syncRouteFromPath = (pathname) => {
    const cleanPath = (pathname || '/').replace(/\/+$/, '') || '/';
    setCurrentPath(cleanPath);
    if (cleanPath.startsWith('/catalog/')) {
      const slug = cleanPath.split('/')[2];
      setTenantSlug(slug || '');
      setIsPublicCatalog(true);
      return 'catalog';
    }
    setIsPublicCatalog(false);
    if (cleanPath === '/privacy') {
      setPublicView('privacy');
      return 'privacy';
    }
    if (cleanPath === '/terms') {
      setPublicView('terms');
      return 'terms';
    }
    if (cleanPath === '/login') {
      setPublicView('login');
      return 'login';
    }
    if (cleanPath === '/signup') {
      setPublicView('signup');
      return 'signup';
    }
    if (cleanPath === '/' || cleanPath === '/dashboard') {
      setPublicView('landing');
      return 'landing';
    }
    setPublicView('notfound');
    return 'notfound';
  };

  const navigatePublic = (view) => {
    const pathMap = {
      landing: '/',
      login: '/login',
      signup: '/signup',
      privacy: '/privacy',
      terms: '/terms',
    };
    const nextPath = pathMap[view] || '/';
    if (typeof window !== 'undefined' && window.location.pathname !== nextPath) {
      window.history.pushState({}, '', nextPath);
    }
    setCurrentPath(nextPath);
    setPublicView(view);
    trackPageView(nextPath);
  };

  useEffect(() => {
    if (isClerkSignedIn && clerkUser) {
      setIsAuthenticated(true);
      setEmailVerified(true);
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
      navigatePublic('login');
    };
    const handlePopState = () => {
      syncRouteFromPath(window.location.pathname);
    };
    window.addEventListener('closely_session_expired', handleSessionExpired);
    window.addEventListener('popstate', handlePopState);

    const routeType = syncRouteFromPath(window.location.pathname);
    trackPageView(window.location.pathname);
    if (routeType === 'catalog') {
      setCheckingAuth(false);
    } else {
      checkAuth();
    }

    return () => {
      window.removeEventListener('closely_session_expired', handleSessionExpired);
      window.removeEventListener('popstate', handlePopState);
    };
  }, []);

  const checkAuth = async () => {
    try {
      const res = await apiFetch('/api/auth/me');
      if (res.ok) {
        const userData = await res.json();
        setCurrentUserEmail(userData.email || '');
        setEmailVerified(userData.email_verified !== false);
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
    setEmailVerified(true);
    navigatePublic('landing');
  };

  const handleTabSelect = (tab) => {
    setActiveTab(tab);
    trackEvent('tab_switched', { tab });
  };

  const handleBannerVerify = async (e) => {
    e.preventDefault();
    setBannerStatus('');
    if (!/^\d{6}$/.test(bannerOtp.trim())) {
      setBannerStatus('Enter 6-digit code.');
      return;
    }
    setBannerBusy(true);
    try {
      const res = await apiFetch('/api/auth/verify-email', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: bannerOtp.trim() }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'Invalid code.');
      setEmailVerified(true);
      setBannerOtp('');
      setBannerStatus('');
      trackEvent('email_verified');
    } catch (err) {
      setBannerStatus(err.message);
    } finally {
      setBannerBusy(false);
    }
  };

  const handleBannerResend = async () => {
    setBannerBusy(true);
    setBannerStatus('');
    try {
      const res = await apiFetch('/api/auth/resend-verification', { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'Could not send code.');
      setBannerStatus('Code sent!');
    } catch (err) {
      setBannerStatus(err.message);
    } finally {
      setBannerBusy(false);
    }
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

  if (publicView === 'privacy' || publicView === 'terms') {
    return (
      <Suspense fallback={<LazyShimmer />}>
        <LegalPages
          type={publicView}
          onBack={() => navigatePublic('landing')}
          onNavigate={(view) => navigatePublic(view)}
        />
      </Suspense>
    );
  }

  if (publicView === 'notfound') {
    return (
      <Suspense fallback={<LazyShimmer />}>
        <NotFound
          requestedPath={currentPath}
          isAuthenticated={isAuthenticated}
          onGoHome={() => navigatePublic('landing')}
          onNavigate={(view) => navigatePublic(view)}
        />
      </Suspense>
    );
  }

  if (!isAuthenticated) {
    if (publicView === 'landing') {
      return (
        <Suspense fallback={<div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh', backgroundColor: 'var(--bg-primary)' }}><div className="spinner"></div></div>}>
          <Landing onNavigate={(view) => navigatePublic(view)} />
        </Suspense>
      );
    }
    return (
      <Suspense fallback={<div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100vh', backgroundColor: 'var(--bg-primary)' }}><div className="spinner"></div></div>}>
        <Auth 
          initialMode={publicView} 
          onLoginSuccess={() => {
            navigatePublic('landing');
            checkAuth();
          }}
          onBackToLanding={() => navigatePublic('landing')}
          onNavigateLegal={(view) => navigatePublic(view)}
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
            onClick={() => handleTabSelect('inbox')}
          >
            💬 Chats
          </button>
          <button
            className={`btn ${activeTab === 'catalog' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => handleTabSelect('catalog')}
          >
            👗 Catalog
          </button>
          <button
            className={`btn ${activeTab === 'settings' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => handleTabSelect('settings')}
          >
            ⚙️ Settings
          </button>
          <button
            className={`btn ${activeTab === 'analytics' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => handleTabSelect('analytics')}
          >
            📊 Analytics
          </button>
          <button
            className={`btn ${activeTab === 'integrations' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => handleTabSelect('integrations')}
          >
            🔌 Integrations
          </button>
          <button
            className={`btn ${activeTab === 'reconciliation' ? 'btn-primary' : 'btn-secondary'}`}
            style={styles.navBtn}
            onClick={() => handleTabSelect('reconciliation')}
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

      {!emailVerified && (
        <div style={{ margin: '0 1rem 0.75rem', padding: '0.65rem 1rem', borderRadius: '8px', background: 'rgba(245, 158, 11, 0.12)', border: '1px solid rgba(245, 158, 11, 0.35)', display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.75rem', flexWrap: 'wrap', fontSize: '0.82rem' }}>
          <span>📧 Verify your email address (<strong>{currentUserEmail}</strong>) to secure account recovery.</span>
          <form onSubmit={handleBannerVerify} style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
            <input
              type="text"
              className="form-input"
              placeholder="6-digit code"
              maxLength={6}
              value={bannerOtp}
              onChange={(e) => setBannerOtp(e.target.value)}
              style={{ width: '115px', padding: '0.3rem 0.5rem', fontSize: '0.8rem' }}
            />
            <button type="submit" className="btn btn-primary" disabled={bannerBusy} style={{ padding: '0.3rem 0.7rem', fontSize: '0.78rem' }}>
              Verify
            </button>
            <button type="button" className="btn btn-secondary" onClick={handleBannerResend} disabled={bannerBusy} style={{ padding: '0.3rem 0.7rem', fontSize: '0.78rem' }}>
              Resend
            </button>
            {bannerStatus && <span style={{ color: '#fcd34d' }}>{bannerStatus}</span>}
          </form>
        </div>
      )}

      {/* Dynamic Tab Body Render with Lazy Loading & Suspense Shimmer Fallback */}
      <main className="dashboard-main" style={styles.mainContent}>
        <Suspense fallback={<LazyShimmer />}>
          {activeTab === 'inbox' && <Conversations token={token} brandPhone={brandPhone} userEmail={currentUserEmail} />}
          {activeTab === 'catalog' && <Catalog token={token} />}
          {activeTab === 'reconciliation' && <ReconciliationQueue token={token} />}
          {activeTab === 'settings' && <Settings token={token} onAccountDeleted={handleLogout} onNavigateLegal={(view) => navigatePublic(view)} />}
          {activeTab === 'analytics' && <Analytics token={token} onNavigateTab={handleTabSelect} />}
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
