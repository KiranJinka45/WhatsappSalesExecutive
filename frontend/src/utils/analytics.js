import { API_BASE_URL } from '../api';

let initialized = false;

export function initAnalytics() {
  if (initialized || typeof window === 'undefined') return;
  initialized = true;

  const gaId = import.meta.env.VITE_GA_MEASUREMENT_ID;
  if (gaId && /^G-[A-Z0-9]+$/i.test(gaId)) {
    const script = document.createElement('script');
    script.async = true;
    script.src = `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(gaId)}`;
    document.head.appendChild(script);

    window.dataLayer = window.dataLayer || [];
    window.gtag = function gtag() {
      window.dataLayer.push(arguments);
    };
    window.gtag('js', new Date());
    window.gtag('config', gaId, { send_page_view: false });
  }
}

export function trackPageView(path) {
  if (typeof window === 'undefined') return;
  initAnalytics();
  const safePath = String(path || window.location.pathname || '/').slice(0, 300);

  if (typeof window.gtag === 'function') {
    window.gtag('event', 'page_view', { page_path: safePath });
  }
  trackEvent('page_view', { path: safePath });
}

export function trackEvent(eventName, properties = {}) {
  if (typeof window === 'undefined' || !eventName) return;
  initAnalytics();

  const safeName = String(eventName).replace(/[^a-zA-Z0-9_.:-]/g, '_').slice(0, 64);
  const path = String(properties.path || window.location.pathname || '/').slice(0, 300);

  if (typeof window.gtag === 'function' && safeName !== 'page_view') {
    window.gtag('event', safeName, properties);
  }
  if (window.posthog && typeof window.posthog.capture === 'function') {
    window.posthog.capture(safeName, properties);
  }

  try {
    fetch(`${API_BASE_URL}/api/analytics/events`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ event_name: safeName, path, properties }),
      keepalive: true,
    }).catch(() => {});
  } catch {
    // Analytics must never interrupt UX
  }
}
