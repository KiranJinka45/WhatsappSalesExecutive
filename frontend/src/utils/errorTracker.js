import { API_BASE_URL } from '../api';

let installed = false;

export function captureError(error, context = {}) {
  if (typeof window === 'undefined') return;

  const message =
    typeof error === 'string'
      ? error
      : error?.message || 'Unknown frontend error';
  const stack = error?.stack ? String(error.stack).slice(0, 4000) : undefined;
  const componentStack = context?.componentStack
    ? String(context.componentStack).slice(0, 2000)
    : undefined;

  try {
    fetch(`${API_BASE_URL}/api/health/client-error`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        message: String(message).slice(0, 1000),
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
