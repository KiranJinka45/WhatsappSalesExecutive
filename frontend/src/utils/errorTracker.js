import { API_BASE_URL } from '../api';

let installed = false;
let sentCount = 0;
const MAX_ERRORS_PER_SESSION = 10;
const recentMessages = new Map();

export function captureError(error, context = {}) {
  if (typeof window === 'undefined' || sentCount >= MAX_ERRORS_PER_SESSION) return;

  const message = String(
    typeof error === 'string'
      ? error
      : error?.message || 'Unknown frontend error'
  ).slice(0, 1000);

  const now = Date.now();
  const lastSeen = recentMessages.get(message);
  if (lastSeen && now - lastSeen < 10000) {
    return;
  }
  recentMessages.set(message, now);
  sentCount += 1;

  const stack = error?.stack ? String(error.stack).slice(0, 4000) : undefined;
  const componentStack = context?.componentStack
    ? String(context.componentStack).slice(0, 2000)
    : undefined;

  try {
    fetch(`${API_BASE_URL}/api/health/client-error`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message,
        stack,
        component_stack: componentStack,
        url: window.location.pathname.slice(0, 500),
        user_agent: navigator.userAgent.slice(0, 500),
      }),
      keepalive: true,
    }).catch(() => {});
  } catch {
    // Error tracking must never throw recursively
  }
}

export function initErrorTracking() {
  if (installed || typeof window === 'undefined') return;
  installed = true;

  window.addEventListener('error', (event) => {
    captureError(event.error || event.message || 'Window runtime error', {
      componentStack: `${event.filename || ''}:${event.lineno || 0}:${event.colno || 0}`,
    });
  });

  window.addEventListener('unhandledrejection', (event) => {
    captureError(event.reason || 'Unhandled Promise Rejection');
  });
}
