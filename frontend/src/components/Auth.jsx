import React, { useState, useEffect } from 'react';
import { apiFetch } from '../api';
import { useUser } from '@clerk/react';
import { trackEvent } from '../utils/analytics';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export default function Auth({ onLoginSuccess, initialMode = 'login', onBackToLanding, onNavigateLegal }) {
  const { isSignedIn, user } = useUser();
  const [isSignup, setIsSignup] = useState(initialMode === 'signup');
  const [forgotStep, setForgotStep] = useState(null); // null | 'request' | 'reset'
  const [verifyStep, setVerifyStep] = useState(false);
  const [verifyCode, setVerifyCode] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [resetCode, setResetCode] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [name, setName] = useState('');
  const [orgName, setOrgName] = useState('');
  const [error, setError] = useState('');
  const [infoMessage, setInfoMessage] = useState('');
  const [loading, setLoading] = useState(false);
  const [slowLoadNotice, setSlowLoadNotice] = useState(false);

  useEffect(() => {
    if (isSignedIn && user) {
      onLoginSuccess('clerk-auth');
    }
  }, [isSignedIn, user, onLoginSuccess]);

  useEffect(() => {
    setIsSignup(initialMode === 'signup');
    // Eagerly warm up the backend the moment the Auth screen renders
    apiFetch('/health').catch(() => {});
  }, [initialMode]);

  useEffect(() => {
    let timer;
    if (loading) {
      timer = setTimeout(() => {
        setSlowLoadNotice(true);
      }, 3000);
    } else {
      setSlowLoadNotice(false);
    }
    return () => clearTimeout(timer);
  }, [loading]);

  const validateAuthFields = () => {
    const trimmedEmail = email.trim();
    if (!EMAIL_RE.test(trimmedEmail)) {
      return 'Please enter a valid business email address.';
    }
    if (isSignup) {
      if (name.trim().length < 2) {
        return 'Please enter your full name (at least 2 characters).';
      }
      if (orgName.trim().length < 2) {
        return 'Please enter your brand or store name (at least 2 characters).';
      }
      if (password.length < 8 || !/[a-zA-Z]/.test(password) || !/\d/.test(password)) {
        return 'Password must be at least 8 characters and include both letters and numbers.';
      }
    } else if (!password) {
      return 'Please enter your password.';
    }
    return null;
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setInfoMessage('');

    const validationError = validateAuthFields();
    if (validationError) {
      setError(validationError);
      return;
    }

    setLoading(true);

    try {
      if (isSignup) {
        // 1. Single-Roundtrip Signup
        const signupResponse = await apiFetch('/api/auth/signup', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email: email.trim(), name: name.trim(), password, organization_name: orgName.trim() }),
        });

        if (signupResponse.status === 409) {
          // User already exists — seamlessly attempt login with provided credentials
          const formData = new URLSearchParams();
          formData.append('username', email.trim());
          formData.append('password', password);

          const autoLoginRes = await apiFetch('/api/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
            body: formData.toString(),
          });

          if (autoLoginRes.ok) {
            const data = await autoLoginRes.json();
            if (data.access_token) {
              localStorage.setItem('closely_token', data.access_token);
            }
            trackEvent('login_completed', { method: 'signup_fallback' });
            onLoginSuccess();
            return;
          } else {
            setIsSignup(false);
            throw new Error('An account with this email already exists. Please enter your password to sign in.');
          }
        }

        if (!signupResponse.ok) {
          const errData = await signupResponse.json();
          throw new Error(errData.detail || 'Signup failed. Please try again.');
        }

        const data = await signupResponse.json();
        if (data.access_token) {
          localStorage.setItem('closely_token', data.access_token);
        }
        trackEvent('signup_completed', { email_verified: Boolean(data.user?.email_verified) });
        if (data.user && data.user.email_verified === false) {
          setInfoMessage(`We sent a 6-digit verification code to ${email.trim()}. Enter it below or verify later from your dashboard.`);
          setVerifyStep(true);
          return;
        }
        onLoginSuccess();
      } else {
        // 2. Direct Sign In
        const formData = new URLSearchParams();
        formData.append('username', email.trim());
        formData.append('password', password);

        const loginResponse = await apiFetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
          body: formData.toString(),
        });

        if (!loginResponse.ok) {
          const errData = await loginResponse.json();
          throw new Error(errData.detail || 'Invalid email or password.');
        }

        const data = await loginResponse.json();
        if (data.access_token) {
          localStorage.setItem('closely_token', data.access_token);
        }
        trackEvent('login_completed', { method: 'password' });
        onLoginSuccess();
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleVerifyEmailSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setInfoMessage('');
    if (!/^\d{6}$/.test(verifyCode.trim())) {
      setError('Please enter the 6-digit numeric verification code.');
      return;
    }
    setLoading(true);
    try {
      const res = await apiFetch('/api/auth/verify-email', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: verifyCode.trim() }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Verification failed.');
      trackEvent('email_verified');
      onLoginSuccess();
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleResendVerification = async () => {
    setError('');
    setInfoMessage('');
    setLoading(true);
    try {
      const res = await apiFetch('/api/auth/resend-verification', { method: 'POST' });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Could not resend verification code.');
      setInfoMessage(data.message || 'Verification code sent.');
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleForgotSubmit = async (e) => {
    e.preventDefault();
    setError('');
    setInfoMessage('');

    if (!EMAIL_RE.test(email.trim())) {
      setError('Please enter a valid business email address.');
      return;
    }
    if (forgotStep === 'reset') {
      if (!/^\d{6}$/.test(resetCode.trim())) {
        setError('Please enter the 6-digit numeric reset code.');
        return;
      }
      if (newPassword.length < 8 || !/[a-zA-Z]/.test(newPassword) || !/\d/.test(newPassword)) {
        setError('New password must be at least 8 characters and include both letters and numbers.');
        return;
      }
    }

    setLoading(true);
    try {
      if (forgotStep === 'request') {
        const res = await apiFetch('/api/auth/forgot-password', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email: email.trim() }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to request reset code.');
        setInfoMessage(data.message || 'Reset code generated. Check your email or Render backend logs.');
        setForgotStep('reset');
      } else if (forgotStep === 'reset') {
        const res = await apiFetch('/api/auth/reset-password', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            email: email.trim(),
            code: resetCode.trim(),
            new_password: newPassword,
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Failed to reset password.');
        setForgotStep(null);
        setIsSignup(false);
        setResetCode('');
        setNewPassword('');
        setPassword('');
        setInfoMessage(data.message || 'Password updated! Please sign in with your new password.');
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={styles.container}>
      <button 
        style={styles.backBtn}
        onClick={onBackToLanding}
      >
        &larr; Back to Home
      </button>

      <div className="glass-panel" style={styles.card}>
        <div style={styles.header}>
          <div style={styles.logo}>🛒</div>
          <h2 style={styles.title}>
            Closely <span className="gradient-text" style={{ color: 'var(--accent-secondary)' }}>AI</span>
          </h2>
          <p style={styles.subtitle}>Your Autonomous AI Sales Employee</p>
        </div>

        {verifyStep ? (
          <form onSubmit={handleVerifyEmailSubmit} style={styles.form}>
            <div style={styles.inputGroup}>
              <label style={styles.label}>6-Digit Email Verification Code</label>
              <input
                type="text"
                className="form-input"
                placeholder="123456"
                maxLength={6}
                value={verifyCode}
                onChange={(e) => setVerifyCode(e.target.value)}
                required
              />
            </div>

            {error && <div style={styles.error}>{error}</div>}
            {infoMessage && (
              <div style={{ background: 'rgba(16, 185, 129, 0.1)', border: '1px solid rgba(16, 185, 129, 0.3)', color: '#6ee7b7', padding: '0.6rem', borderRadius: '6px', fontSize: '0.82rem' }}>
                {infoMessage}
              </div>
            )}

            <button type="submit" className="btn btn-primary" style={styles.button} disabled={loading}>
              {loading ? 'Verifying...' : 'Verify Email & Continue'}
            </button>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', marginTop: '0.35rem', flexWrap: 'wrap' }}>
              <button
                type="button"
                onClick={handleResendVerification}
                disabled={loading}
                style={{ ...styles.toggleBtn, fontSize: '0.82rem' }}
              >
                Resend Code
              </button>
              <button
                type="button"
                onClick={() => onLoginSuccess()}
                style={{ ...styles.toggleBtn, fontSize: '0.82rem', color: 'var(--text-secondary)' }}
              >
                Skip for now &rarr;
              </button>
            </div>
          </form>
        ) : forgotStep ? (
          <form onSubmit={handleForgotSubmit} style={styles.form}>
            <div style={styles.inputGroup}>
              <label style={styles.label}>Email Address</label>
              <input
                type="email"
                className="form-input"
                placeholder="kiran@brand.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
            </div>

            {forgotStep === 'reset' && (
              <>
                <div style={styles.inputGroup}>
                  <label style={styles.label}>6-Digit Reset Code</label>
                  <input
                    type="text"
                    className="form-input"
                    placeholder="123456"
                    maxLength={6}
                    value={resetCode}
                    onChange={(e) => setResetCode(e.target.value)}
                    required
                  />
                </div>
                <div style={styles.inputGroup}>
                  <label style={styles.label}>New Password (min 8 chars)</label>
                  <input
                    type="password"
                    className="form-input"
                    placeholder="••••••••"
                    minLength={8}
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    required
                  />
                </div>
              </>
            )}

            {error && <div style={styles.error}>{error}</div>}
            {infoMessage && (
              <div style={{ background: 'rgba(16, 185, 129, 0.1)', border: '1px solid rgba(16, 185, 129, 0.3)', color: '#6ee7b7', padding: '0.6rem', borderRadius: '6px', fontSize: '0.82rem' }}>
                {infoMessage}
              </div>
            )}

            <button type="submit" className="btn btn-primary" style={styles.button} disabled={loading}>
              {loading ? 'Processing...' : forgotStep === 'request' ? 'Send Reset Code' : 'Reset Password'}
            </button>

            <button
              type="button"
              onClick={() => {
                setError('');
                setInfoMessage('');
                setForgotStep(null);
              }}
              style={{ ...styles.toggleBtn, marginTop: '0.25rem', alignSelf: 'center' }}
            >
              Back to Sign In
            </button>
          </form>
        ) : (
        <form onSubmit={handleSubmit} style={styles.form}>
          {isSignup && (
            <>
              <div style={styles.inputGroup}>
                <label style={styles.label}>Name</label>
                <input
                  type="text"
                  className="form-input"
                  placeholder="Kiran Kumar"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  required
                />
              </div>
              <div style={styles.inputGroup}>
                <label style={styles.label}>Brand Name</label>
                <input
                  type="text"
                  className="form-input"
                  placeholder="Kiran Sarees"
                  value={orgName}
                  onChange={(e) => setOrgName(e.target.value)}
                  required
                />
              </div>
            </>
          )}

          <div style={styles.inputGroup}>
            <label style={styles.label}>Email Address</label>
            <input
              type="email"
              className="form-input"
              placeholder="kiran@brand.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
          </div>

          <div style={styles.inputGroup}>
            <label style={styles.label}>Password</label>
            <input
              type="password"
              className="form-input"
              placeholder="••••••••"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
            {!isSignup && (
              <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: '0.2rem' }}>
                <button
                  type="button"
                  onClick={() => {
                    setError('');
                    setInfoMessage('');
                    setForgotStep('request');
                  }}
                  style={{ ...styles.toggleBtn, fontSize: '0.8rem' }}
                >
                  Forgot Password?
                </button>
              </div>
            )}
          </div>

          {error && <div style={styles.error}>{error}</div>}
          {infoMessage && (
            <div style={{ background: 'rgba(16, 185, 129, 0.1)', border: '1px solid rgba(16, 185, 129, 0.3)', color: '#6ee7b7', padding: '0.6rem', borderRadius: '6px', fontSize: '0.82rem' }}>
              {infoMessage}
            </div>
          )}

          {slowLoadNotice && !error && (
            <div style={{
              background: 'rgba(24, 119, 242, 0.08)',
              border: '1px solid rgba(24, 119, 242, 0.25)',
              borderRadius: '6px',
              padding: '0.6rem 0.8rem',
              fontSize: '0.8rem',
              color: '#60a5fa',
              display: 'flex',
              alignItems: 'center',
              gap: '0.5rem',
              animation: 'pulse 1.5s infinite ease-in-out'
            }}>
              <span>⚡</span>
              <span>Waking up secure backend server... Almost ready!</span>
            </div>
          )}

          <button type="submit" className="btn btn-primary" style={styles.button} disabled={loading}>
            {loading ? 'Signing in...' : isSignup ? 'Create Account' : 'Sign In'}
          </button>

          {isSignup && onNavigateLegal && (
            <p style={{ margin: '0.35rem 0 0', fontSize: '0.75rem', color: 'var(--text-secondary)', textAlign: 'center', lineHeight: 1.5 }}>
              By creating an account, you agree to our{' '}
              <button type="button" onClick={() => onNavigateLegal('terms')} style={{ ...styles.toggleBtn, fontSize: '0.75rem', padding: 0 }}>
                Terms of Service
              </button>{' '}
              and{' '}
              <button type="button" onClick={() => onNavigateLegal('privacy')} style={{ ...styles.toggleBtn, fontSize: '0.75rem', padding: 0 }}>
                Privacy Policy
              </button>.
            </p>
          )}
        </form>
        )}

        {!forgotStep && !verifyStep && (
        <div style={styles.footer}>
          <span style={styles.footerText}>
            {isSignup ? 'Already have an account?' : "Don't have an account?"}
          </span>
          <button
            onClick={() => {
              setError('');
              setInfoMessage('');
              setIsSignup(!isSignup);
            }}
            style={styles.toggleBtn}
          >
            {isSignup ? 'Sign In' : 'Sign Up'}
          </button>
        </div>
        )}
      </div>
    </div>
  );
}

const styles = {
  container: {
    display: 'flex',
    flexDirection: 'column',
    alignItems: 'center',
    justifyContent: 'center',
    minHeight: '100vh',
    padding: '1.5rem',
    background: 'radial-gradient(circle at top right, rgba(0, 240, 255, 0.03), transparent 40%), radial-gradient(circle at bottom left, rgba(255, 51, 102, 0.03), transparent 40%)',
    backgroundColor: 'var(--bg-primary)',
    position: 'relative',
  },
  backBtn: {
    position: 'absolute',
    top: '2rem',
    left: '2rem',
    background: 'none',
    border: 'none',
    color: 'var(--text-secondary)',
    fontSize: '0.85rem',
    fontWeight: '500',
    cursor: 'pointer',
    display: 'flex',
    alignItems: 'center',
    gap: '0.25rem',
    transition: 'color 0.15s ease',
    outline: 'none',
  },
  card: {
    width: '100%',
    maxWidth: '420px',
    padding: '2.5rem 2rem',
    borderRadius: 'var(--border-radius-lg)',
    animation: 'fadeIn 0.5s ease',
  },
  header: {
    textAlign: 'center',
    marginBottom: '2rem',
  },
  logo: {
    fontSize: '2.5rem',
    marginBottom: '0.5rem',
  },
  title: {
    fontSize: '1.8rem',
    marginBottom: '0.25rem',
  },
  subtitle: {
    fontSize: '0.85rem',
    color: 'var(--text-secondary)',
  },
  form: {
    display: 'flex',
    flexDirection: 'column',
    gap: '1.25rem',
  },
  inputGroup: {
    display: 'flex',
    flexDirection: 'column',
    gap: '0.4rem',
  },
  label: {
    fontSize: '0.8rem',
    fontWeight: '600',
    color: 'var(--text-secondary)',
    textTransform: 'uppercase',
    letterSpacing: '0.05em',
  },
  button: {
    marginTop: '0.5rem',
    width: '100%',
    height: '46px',
  },
  error: {
    color: 'var(--danger)',
    fontSize: '0.85rem',
    background: 'rgba(239, 68, 68, 0.1)',
    border: '1px solid rgba(239, 68, 68, 0.2)',
    padding: '0.75rem',
    borderRadius: 'var(--border-radius-sm)',
    textAlign: 'center',
  },
  footer: {
    marginTop: '1.5rem',
    textAlign: 'center',
    fontSize: '0.85rem',
  },
  footerText: {
    color: 'var(--text-secondary)',
    marginRight: '0.5rem',
  },
  toggleBtn: {
    background: 'none',
    border: 'none',
    color: 'var(--accent-secondary)',
    fontWeight: '600',
    cursor: 'pointer',
    outline: 'none',
  },
};
