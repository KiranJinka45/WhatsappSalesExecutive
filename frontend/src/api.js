const resolveApiBaseUrl = () => {
  if (typeof window !== 'undefined') {
    const { hostname, port } = window.location;
    // When served via Docker Nginx (port 3000) or a tunnel (loca.lt, ngrok, cloudflare),
    // use same-origin relative URLs so Nginx proxies /api/ to the backend without CORS or mixed-content issues.
    if (
      port === '3000' ||
      hostname.endsWith('.loca.lt') ||
      hostname.endsWith('.ngrok-free.app') ||
      hostname.endsWith('.ngrok.io') ||
      hostname.endsWith('.trycloudflare.com')
    ) {
      return '';
    }
  }
  return import.meta.env.VITE_API_BASE_URL || 'https://closely-backend.onrender.com';
};

export const API_BASE_URL = resolveApiBaseUrl();

// Eager non-blocking background wake-up ping for Render cold-starts
if (typeof window !== 'undefined') {
  // Fire immediate wake-up ping on page load
  fetch(`${API_BASE_URL}/health`, { method: 'GET', mode: 'cors' }).catch(() => {});
  
  // Keep-alive heartbeat every 4 minutes so backend never spins down while user has tab open
  setInterval(() => {
    fetch(`${API_BASE_URL}/health`, { method: 'GET', mode: 'cors' }).catch(() => {});
  }, 4 * 60 * 1000);
}

export async function apiFetch(path, options = {}) {
  const url = path.startsWith('http') ? path : `${API_BASE_URL}${path}`;
  
  // Ensure credentials are sent (for cookies)
  options.credentials = 'include';
  options.headers = options.headers || {};

  // Automatically attach Content-Type for JSON bodies if not FormData
  if (options.body && !(options.body instanceof FormData)) {
    if (!options.headers['Content-Type'] && !options.headers['content-type']) {
      options.headers['Content-Type'] = 'application/json';
    }
  }

  // Prefer explicit stored JWT token (email/password login), then fall back to Clerk session token
  let bearerToken = null;
  const storedToken = localStorage.getItem('closely_token');
  if (storedToken && storedToken !== 'null' && storedToken !== 'undefined' && storedToken !== 'cookie-auth' && storedToken !== '[object Object]') {
    bearerToken = storedToken;
  }

  if (!bearerToken && typeof window !== 'undefined' && window.Clerk?.session) {
    try {
      bearerToken = await window.Clerk.session.getToken();
    } catch (e) {
      console.warn("Could not retrieve Clerk session token:", e);
    }
  }

  if (bearerToken && !options.headers['Authorization'] && !options.headers['authorization']) {
    options.headers['Authorization'] = `Bearer ${bearerToken}`;
  }
  
  const res = await fetch(url, options);
  
  // Broadcast session expiry if API returns 401 Unauthorized
  if (res.status === 401) {
    if (!path.includes('/api/auth/login') && !path.includes('/api/auth/signup')) {
      localStorage.removeItem('closely_token');
      window.dispatchEvent(new CustomEvent('closely_session_expired'));
    }
  }
  
  return res;
}
