/**
 * EluInstnt — Error Boundary
 * ============================
 * Catches renderer-side exceptions so one screen crashing does not
 * white-screen the whole desktop app. Gives the user a visible message
 * plus a "Reload" button that navigates them home and clears the error.
 */

import { Component } from 'react';
import { AlertTriangle, RotateCcw } from 'lucide-react';

export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    // Surface in devtools. Packaged builds won't have devtools open but
    // local devs will; production-grade apps would ship this to Sentry.
    // eslint-disable-next-line no-console
    console.error('[EluInstnt] Unhandled renderer error:', error, info);
  }

  reset = () => {
    this.setState({ error: null });
    // Bring the user back to a known-good route.
    if (typeof window !== 'undefined') {
      window.location.hash = '';
      window.history.replaceState({}, '', '/');
    }
  };

  render() {
    if (!this.state.error) return this.props.children;

    return (
      <div
        style={{
          height: '100vh',
          width: '100vw',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: 24,
          background: 'var(--color-surface-50)',
          color: 'var(--color-text-primary)',
        }}
      >
        <div
          className="glass-card"
          style={{ maxWidth: 520, width: '100%', textAlign: 'center' }}
        >
          <div
            style={{
              width: 56, height: 56, borderRadius: '50%',
              background: 'rgba(239, 68, 68, 0.12)',
              color: 'var(--color-accent-red)',
              display: 'inline-flex',
              alignItems: 'center', justifyContent: 'center',
              marginBottom: 14,
            }}
          >
            <AlertTriangle size={26} />
          </div>
          <h2 style={{ fontSize: 18, fontWeight: 700, marginBottom: 6 }}>
            Something went wrong
          </h2>
          <p
            style={{
              fontSize: 13,
              color: 'var(--color-text-tertiary)',
              marginBottom: 18,
              lineHeight: 1.6,
            }}
          >
            The app hit an unexpected error. Your data is safe. You can
            reload and continue where you left off.
          </p>
          <pre
            style={{
              textAlign: 'left',
              background: 'var(--color-surface-200)',
              border: '1px solid var(--color-surface-300)',
              borderRadius: 'var(--radius-md)',
              padding: 12,
              fontSize: 11,
              color: 'var(--color-text-secondary)',
              overflow: 'auto',
              maxHeight: 160,
              marginBottom: 16,
            }}
          >
            {String(this.state.error?.message || this.state.error)}
          </pre>
          <button
            className="btn btn-primary"
            onClick={() => {
              this.reset();
              window.location.reload();
            }}
          >
            <RotateCcw size={14} /> Reload App
          </button>
        </div>
      </div>
    );
  }
}
