import React, { useState, useEffect } from 'react';
import { apiFetch } from '../api';
import { launchEmbeddedSignup } from '../utils/metaEmbeddedSignup';
import InstagramSettingsCard from './InstagramSettingsCard';

export default function Settings({ token, onAccountDeleted, onNavigateLegal }) {
  const [profileLoading, setProfileLoading] = useState(true);
  const [profileError, setProfileError] = useState('');
  const [name, setName] = useState('');
  const [whatsappNumber, setWhatsappNumber] = useState('');
  const [address, setAddress] = useState('');
  const [shippingPolicy, setShippingPolicy] = useState('');
  const [returnPolicy, setReturnPolicy] = useState('');
  const [faqText, setFaqText] = useState('');
  const [operatingMode, setOperatingMode] = useState('SHADOW');
  const [success, setSuccess] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const [whatsappPhoneNumberId, setWhatsappPhoneNumberId] = useState('');
  const [whatsappWabaId, setWhatsappWabaId] = useState('');
  const [whatsappAccessToken, setWhatsappAccessToken] = useState('');
  const [upiVpa, setUpiVpa] = useState('');
  const [upiPayeeName, setUpiPayeeName] = useState('');
  const [adminPhonesText, setAdminPhonesText] = useState('');
  const [testStatus, setTestStatus] = useState('');
  const [testing, setTesting] = useState(false);

  // Kill Switch State
  const [killSwitchEnabled, setKillSwitchEnabled] = useState(false);
  const [killSwitchReason, setKillSwitchReason] = useState('');
  const [killSwitchActivatedAt, setKillSwitchActivatedAt] = useState(null);
  const [killSwitchLoading, setKillSwitchLoading] = useState(false);

  // WhatsApp Official Number Onboarding State
  const [onboardingStatus, setOnboardingStatus] = useState(null);
  const [verificationMethod, setVerificationMethod] = useState('SMS');

  // Danger Zone — Account Deletion Modal State
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [deleteConfirmText, setDeleteConfirmText] = useState('');
  const [deletePassword, setDeletePassword] = useState('');
  const [deleteLoading, setDeleteLoading] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  const [verificationCode, setVerificationCode] = useState('');
  const [onboardingActionLoading, setOnboardingActionLoading] = useState(false);
  const [onboardingMessage, setOnboardingMessage] = useState('');
  const [onboardingError, setOnboardingError] = useState('');

  useEffect(() => {
    fetchProfile();
    fetchKillSwitchStatus();
    fetchConnectionStatus();
  }, []);

  const fetchConnectionStatus = async () => {
    try {
      const res = await apiFetch('/api/brand/whatsapp/connection-status');
      if (res.ok) {
        const data = await res.json();
        setOnboardingStatus(data);
      }
    } catch (err) {
      console.error("Error fetching connection status:", err);
    }
  };

  const handleRequestVerificationCode = async () => {
    setOnboardingActionLoading(true);
    setOnboardingMessage('');
    setOnboardingError('');
    try {
      const res = await apiFetch('/api/brand/whatsapp/request-verification-code', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ method: verificationMethod })
      });
      const data = await res.json();
      if (res.ok) {
        setOnboardingMessage(data.message || `Verification code requested via ${verificationMethod}`);
        fetchConnectionStatus();
      } else {
        setOnboardingError(data.detail || "Failed to request verification code");
      }
    } catch (err) {
      setOnboardingError(err.message);
    } finally {
      setOnboardingActionLoading(false);
    }
  };

  const handleVerifyRegistrationCode = async () => {
    if (!verificationCode || verificationCode.trim().length !== 6) {
      setOnboardingError("Please enter a valid 6-digit verification code");
      return;
    }
    setOnboardingActionLoading(true);
    setOnboardingMessage('');
    setOnboardingError('');
    try {
      const res = await apiFetch('/api/brand/whatsapp/verify-registration-code', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: verificationCode.trim() })
      });
      const data = await res.json();
      if (res.ok) {
        setOnboardingMessage(data.message || "Phone number successfully verified!");
        setVerificationCode('');
        fetchConnectionStatus();
      } else {
        setOnboardingError(data.detail || "Verification failed");
      }
    } catch (err) {
      setOnboardingError(err.message);
    } finally {
      setOnboardingActionLoading(false);
    }
  };

  const handleActivateLiveNumber = async () => {
    const confirm = window.confirm("Are you sure you want to activate your verified official WhatsApp Business number for live automated sales messaging?");
    if (!confirm) return;

    setOnboardingActionLoading(true);
    setOnboardingMessage('');
    setOnboardingError('');
    try {
      const res = await apiFetch('/api/brand/whatsapp/activate-live-number', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' }
      });
      const data = await res.json();
      if (res.ok) {
        setOnboardingMessage(data.message || "Official WhatsApp Business Number activated successfully!");
        fetchConnectionStatus();
      } else {
        setOnboardingError(data.detail || "Failed to activate number");
      }
    } catch (err) {
      setOnboardingError(err.message);
    } finally {
      setOnboardingActionLoading(false);
    }
  };

  const fetchProfile = async () => {
    setProfileLoading(true);
    setProfileError('');
    try {
      const res = await apiFetch('/api/brand/profile');
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `Unable to load settings (${res.status}).`);
      }
      const data = await res.json();
      setName(data.name);
      setWhatsappNumber(data.whatsapp_number || '');
      setAddress(data.address || '');
      setShippingPolicy(data.policies?.shipping || '');
      setReturnPolicy(data.policies?.returns || '');
      setFaqText(data.policies?.faqs || '');
      setOperatingMode(data.policies?.operating_mode || 'SHADOW');
      setKillSwitchEnabled(Boolean(data.policies?.emergency_kill_switch));
      setKillSwitchReason(data.policies?.kill_switch_reason || '');
      setKillSwitchActivatedAt(data.policies?.kill_switch_updated_at || null);
      setWhatsappPhoneNumberId(data.whatsapp_phone_number_id || data.policies?.whatsapp_phone_number_id || '');
      setWhatsappWabaId(data.whatsapp_business_account_id || data.policies?.whatsapp_business_account_id || '');
      setWhatsappAccessToken(data.policies?.whatsapp_access_token || '');
      setUpiVpa(data.upi_vpa || '');
      setUpiPayeeName(data.upi_payee_name || '');
      setAdminPhonesText((data.admin_whatsapp_phones || []).join(', '));
    } catch (err) {
      console.error("Error fetching brand profile:", err);
      setProfileError(err.message || 'Could not load brand settings.');
    } finally {
      setProfileLoading(false);
    }
  };

  const fetchKillSwitchStatus = async () => {
    try {
      const res = await apiFetch('/api/brand/kill-switch');
      if (res.ok) {
        const data = await res.json();
        const isActive = data.emergency_kill_switch ?? data.kill_switch_enabled ?? false;
        setKillSwitchEnabled(Boolean(isActive));
        if (data.reason) setKillSwitchReason(data.reason);
        setKillSwitchActivatedAt(data.updated_at || data.activated_at || null);
      }
    } catch (err) {
      console.error("Error fetching kill switch status:", err);
    }
  };

  const handleToggleKillSwitch = async () => {
    const nextEnable = !killSwitchEnabled;
    let reason = '';
    if (nextEnable) {
      reason = window.prompt("Enter a reason for engaging the Emergency Outbound Kill Switch (e.g. pricing error, catalog sync):", "Operational safety check");
      if (reason === null) return; // user cancelled prompt
    } else {
      const confirmDisengage = window.confirm("Are you sure you want to disengage the Emergency Kill Switch and restore outbound messaging?");
      if (!confirmDisengage) return;
      reason = "Resuming normal operations";
    }

    setKillSwitchLoading(true);
    try {
      const res = await apiFetch('/api/brand/kill-switch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ active: nextEnable, reason })
      });
      const data = await res.json();
      if (res.ok) {
        const isActive = data.emergency_kill_switch ?? data.kill_switch_enabled ?? nextEnable;
        setKillSwitchEnabled(Boolean(isActive));
        setKillSwitchReason(data.reason || reason || '');
        setKillSwitchActivatedAt(data.updated_at || data.activated_at || new Date().toISOString());
        setSuccess(data.message || (nextEnable ? "🚨 Kill Switch ENGAGED" : "✅ Kill Switch DISENGAGED"));
      } else {
        setError(data.detail || "Failed to update kill switch");
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setKillSwitchLoading(false);
    }
  };

  const handleTestConnection = async () => {
    setTestStatus('');
    setTesting(true);
    try {
      const res = await apiFetch('/api/brand/whatsapp/test-connection', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          test_phone: whatsappNumber,
          whatsapp_access_token: whatsappAccessToken,
          whatsapp_phone_number_id: whatsappPhoneNumberId,
          whatsapp_business_account_id: whatsappWabaId
        })
      });
      const data = await res.json();
      if (res.ok) {
        setTestStatus(`✅ ${data.message}`);
      } else {
        setTestStatus(`❌ Test Failed: ${data.detail}`);
      }
    } catch (err) {
      setTestStatus(`❌ Test Failed: ${err.message}`);
    } finally {
      setTesting(false);
    }
  };

  const handleUpdateProfile = async (e) => {
    e.preventDefault();
    setSuccess('');
    setError('');

    if (!name.trim() || name.trim().length < 2) {
      setError('Brand name must be at least 2 characters.');
      return;
    }
    if (upiVpa.trim() && !/^[a-zA-Z0-9._-]+@[a-zA-Z0-9.-]+$/.test(upiVpa.trim())) {
      setError('Please enter a valid UPI ID (e.g., merchant@ptyes or store@okicici).');
      return;
    }

    const parsedAdminPhones = adminPhonesText
      .split(/[\n,]+/)
      .map((p) => p.trim())
      .filter(Boolean);

    const invalidPhone = parsedAdminPhones.find((p) => !/^\+?[1-9]\d{7,14}$/.test(p));
    if (invalidPhone) {
      setError(`Invalid admin WhatsApp number "${invalidPhone}". Use E.164 format (e.g., +919876543210).`);
      return;
    }

    setLoading(true);

    const payload = {
      name,
      whatsapp_number: whatsappNumber || null,
      whatsapp_phone_number_id: whatsappPhoneNumberId || null,
      whatsapp_business_account_id: whatsappWabaId || null,
      whatsapp_access_token: whatsappAccessToken || null,
      address: address || null,
      upi_vpa: upiVpa.trim() || null,
      upi_payee_name: upiPayeeName.trim() || null,
      admin_whatsapp_phones: parsedAdminPhones,
      policies: {
        shipping: shippingPolicy,
        returns: returnPolicy,
        faqs: faqText,
        operating_mode: operatingMode,
        shadow_mode: operatingMode === 'SHADOW',
        whatsapp_phone_number_id: whatsappPhoneNumberId,
        whatsapp_business_account_id: whatsappWabaId,
        whatsapp_access_token: whatsappAccessToken
      }
    };

    try {
      const res = await apiFetch('/api/brand/profile', {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify(payload)
      });

      if (!res.ok) {
        const data = await res.json();
        throw new Error(data.detail || 'Failed to update settings.');
      }

      setSuccess('Brand profile, Meta Cloud API keys, and policies successfully saved!');
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  const handleDeleteAccount = async (e) => {
    e.preventDefault();
    setDeleteError('');
    if (deleteConfirmText.trim() !== 'DELETE') {
      setDeleteError('Please type DELETE in all caps to confirm account deletion.');
      return;
    }
    setDeleteLoading(true);
    try {
      const res = await apiFetch('/api/auth/account', {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          confirmation: deleteConfirmText.trim(),
          password: deletePassword || null,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(data.detail || 'Could not delete account.');
      }
      setShowDeleteModal(false);
      if (onAccountDeleted) {
        onAccountDeleted();
      } else {
        window.location.href = '/';
      }
    } catch (err) {
      setDeleteError(err.message);
    } finally {
      setDeleteLoading(false);
    }
  };

  return (
    <div style={styles.container}>
      <div className="glass-panel animate-fade-in settings-card" style={styles.card}>
        <div style={styles.header}>
          <h2>WhatsApp Business & Meta API Integration</h2>
          <p style={styles.subtitle}>Connect your official Meta WhatsApp Business Cloud API or Wasender Gateway credentials and train your AI knowledge base.</p>
        </div>

        {profileLoading ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.75rem', padding: '1rem 0', color: 'var(--text-secondary)' }}>
            <div className="spinner" style={{ width: '20px', height: '20px' }} />
            <span>Loading workspace settings...</span>
          </div>
        ) : profileError ? (
          <div style={{ ...styles.error, marginBottom: '1rem', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
            <span>⚠️ {profileError}</span>
            <button type="button" className="btn btn-secondary" onClick={fetchProfile}>Retry</button>
          </div>
        ) : null}

        <form onSubmit={handleUpdateProfile} style={styles.form}>
          <div style={styles.sectionTitle}>1. Meta WhatsApp Cloud API Integration</div>
          
          <div className="responsive-form-row" style={styles.formRow}>
            <div style={styles.inputGroup}>
              <label style={styles.label}>WhatsApp Business Phone Number</label>
              <input 
                type="text" 
                className="form-input" 
                placeholder="e.g. +919876543210" 
                value={whatsappNumber} 
                onChange={e => setWhatsappNumber(e.target.value)} 
              />
            </div>
            
            <div style={styles.inputGroup}>
              <label style={styles.label}>Phone Number ID (Meta Cloud API)</label>
              <input 
                type="text" 
                className="form-input" 
                placeholder="e.g. 104829384729102" 
                value={whatsappPhoneNumberId} 
                onChange={e => setWhatsappPhoneNumberId(e.target.value)} 
              />
            </div>
          </div>

          <div className="responsive-form-row" style={styles.formRow}>
            <div style={styles.inputGroup}>
              <label style={styles.label}>WhatsApp Business Account ID (WABA ID)</label>
              <input 
                type="text" 
                className="form-input" 
                placeholder="e.g. 109283746501928" 
                value={whatsappWabaId} 
                onChange={e => setWhatsappWabaId(e.target.value)} 
              />
              {whatsappWabaId && (whatsappWabaId.includes('@') || (whatsappWabaId.trim() && !/^\d+$/.test(whatsappWabaId.trim()))) && (
                <div style={{ color: '#ff4d4f', fontSize: '0.75rem', marginTop: '0.3rem', fontWeight: '500' }}>
                  ⚠️ WABA ID must be a numeric ID (e.g., 109283746501928), not an email address.
                </div>
              )}
            </div>

            <div style={styles.inputGroup}>
              <label style={styles.label}>Permanent System User Access Token</label>
              <input 
                type="password" 
                className="form-input" 
                placeholder="EAAG..." 
                value={whatsappAccessToken} 
                onChange={e => setWhatsappAccessToken(e.target.value)} 
              />
            </div>
          </div>

          {/* Webhook Instructions Box */}
          <div style={{ background: 'rgba(0, 255, 196, 0.05)', border: '1px solid rgba(0, 255, 196, 0.15)', borderRadius: '8px', padding: '1rem', marginTop: '0.8rem' }}>
            <div style={{ fontWeight: '600', color: '#00ffc4', fontSize: '0.85rem', marginBottom: '0.4rem' }}>
              🔗 Webhook Configuration Details:
            </div>
            <div style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
              <div><strong>Webhook URL:</strong> <code>https://closely-backend.onrender.com/api/webhooks/whatsapp</code></div>
              <div><strong>Verify Token:</strong> <code>closely_verify_token</code></div>
            </div>
          </div>

          {/* Connect Your Official WhatsApp Business Number Section */}
          <div style={{ background: 'rgba(255, 255, 255, 0.03)', border: '1px solid rgba(255, 255, 255, 0.1)', borderRadius: '8px', padding: '1.2rem', marginTop: '1rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.8rem' }}>
              <div style={{ fontWeight: '600', fontSize: '1rem', color: '#fff' }}>
                📱 Connect Your Official WhatsApp Business Number
              </div>
              {onboardingStatus && (
                <span style={{ 
                  fontSize: '0.75rem', 
                  padding: '0.2rem 0.6rem', 
                  borderRadius: '12px', 
                  backgroundColor: onboardingStatus.onboarding_state === 'CONNECTED' ? 'rgba(0, 255, 196, 0.15)' : 'rgba(255, 204, 0, 0.15)',
                  color: onboardingStatus.onboarding_state === 'CONNECTED' ? '#00ffc4' : '#ffcc00',
                  border: `1px solid ${onboardingStatus.onboarding_state === 'CONNECTED' ? '#00ffc4' : '#ffcc00'}`
                }}>
                  {onboardingStatus.onboarding_state}
                </span>
              )}
            </div>

            {onboardingStatus?.is_test_number && (
              <div style={{ background: 'rgba(255, 204, 0, 0.1)', border: '1px solid rgba(255, 204, 0, 0.3)', borderRadius: '6px', padding: '0.6rem', marginBottom: '0.8rem', fontSize: '0.8rem', color: '#ffcc00' }}>
                ⚠️ <strong>Meta Developer Test Number Connected:</strong> You are currently using a sandbox number. Test dispatches are functional for whitelisted test recipients. To connect your live merchant number, complete official registration below.
              </div>
            )}

            {onboardingStatus && (
              <div style={{ fontSize: '0.85rem', color: 'var(--text-secondary)', marginBottom: '0.8rem', display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
                <div><strong>Registered Resource:</strong> {onboardingStatus.masked_display_number || 'None'}</div>
                <div><strong>Guidance:</strong> {onboardingStatus.safe_next_step}</div>
              </div>
            )}

            {/* Migration & Coexistence Notice */}
            {onboardingStatus?.coexistence_flow_available ? (
              <div style={{ background: 'rgba(0, 255, 196, 0.08)', border: '1px solid rgba(0, 255, 196, 0.25)', borderRadius: '6px', padding: '0.8rem', marginBottom: '1rem', fontSize: '0.8rem', color: '#00ffc4' }}>
                🌟 <strong>Coexistence Flow Available:</strong> Your existing WhatsApp Business app number is eligible for the official Embedded Signup coexistence flow. Complete Meta's QR/app-confirmation process to use platform capabilities without losing access. <a href="https://developers.facebook.com/docs/whatsapp/embedded-signup/custom-flows/onboarding-business-app-users/" target="_blank" rel="noreferrer" style={{ color: '#fff', textDecoration: 'underline' }}>Read Meta Guide ↗</a>
              </div>
            ) : onboardingStatus?.onboarding_state?.startsWith('BLOCKED') || onboardingStatus?.manual_action_required ? (
              <div style={{ background: 'rgba(255, 204, 0, 0.08)', border: '1px solid rgba(255, 204, 0, 0.25)', borderRadius: '6px', padding: '0.8rem', marginBottom: '1rem', fontSize: '0.8rem', color: '#ffcc00' }}>
                ℹ️ <strong>Meta Migration Notice:</strong> If this number is active on a mobile app, choose the Meta-supported path shown for your account. Some numbers require official manual migration via Meta Business Manager. Do not disconnect or delete your account unless explicitly instructed by Meta. <a href="https://developers.facebook.com/docs/whatsapp/cloud-api/get-started/migrate-existing-whatsapp-number-to-a-business-account/" target="_blank" rel="noreferrer" style={{ color: '#fff', textDecoration: 'underline' }}>Read Meta Official Migration Guide ↗</a>
              </div>
            ) : null}

            {/* 1-Click Official Meta Embedded Signup Box */}
            <div style={{ background: 'linear-gradient(135deg, rgba(24, 119, 242, 0.1), rgba(0, 255, 196, 0.05))', borderRadius: '6px', padding: '0.9rem', border: '1px solid rgba(24, 119, 242, 0.25)', marginBottom: '1rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.8rem' }}>
                <div>
                  <div style={{ fontWeight: '600', fontSize: '0.9rem', color: '#1877F2', display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
                    <span>📘</span> Official Meta Embedded Signup
                  </div>
                  <div style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', marginTop: '0.2rem' }}>
                    Connect your WhatsApp number or complete Coexistence onboarding via Meta's secure popup.
                  </div>
                </div>
                <button
                  type="button"
                  className="btn"
                  style={{
                    backgroundColor: '#1877F2',
                    color: '#fff',
                    fontWeight: '600',
                    fontSize: '0.85rem',
                    padding: '0.45rem 1rem',
                    borderRadius: '6px',
                    border: 'none',
                    cursor: 'pointer'
                  }}
                  disabled={onboardingActionLoading}
                  onClick={async () => {
                    setOnboardingActionLoading(true);
                    setError('');
                    try {
                      const result = await launchEmbeddedSignup({ apiFetch });
                      if (result && result.status === 'success') {
                        setSuccess("WhatsApp Business Account connected successfully via Meta Embedded Signup!");
                        fetchOnboardingStatus();
                      } else if (result && result.is_test_number) {
                        setSuccess("Meta Developer Sandbox test number attached successfully.");
                        fetchOnboardingStatus();
                      }
                    } catch (err) {
                      console.error("Embedded signup error:", err);
                      setError(err.message || 'Meta Embedded Signup was cancelled or failed.');
                    } finally {
                      setOnboardingActionLoading(false);
                    }
                  }}
                >
                  {onboardingActionLoading ? 'Processing...' : '🚀 Launch Meta Signup'}
                </button>
              </div>
              {error && (
                <div style={{ marginTop: '0.6rem', fontSize: '0.8rem', color: '#ff6b6b' }}>
                  {error}
                </div>
              )}
            </div>

            {/* Verification Code Action Box */}
            <div style={{ background: 'rgba(0, 0, 0, 0.2)', borderRadius: '6px', padding: '0.8rem', border: '1px solid rgba(255, 255, 255, 0.05)' }}>
              <div style={{ fontWeight: '500', fontSize: '0.85rem', color: '#fff', marginBottom: '0.6rem' }}>
                🔑 Programmatic Verification (Fallback):
              </div>
              
              <div style={{ display: 'flex', gap: '0.8rem', alignItems: 'center', flexWrap: 'wrap', marginBottom: '0.8rem' }}>
                <label style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
                  <input 
                    type="radio" 
                    name="verificationMethod" 
                    value="SMS" 
                    checked={verificationMethod === 'SMS'} 
                    onChange={e => setVerificationMethod(e.target.value)} 
                  /> SMS
                </label>
                <label style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
                  <input 
                    type="radio" 
                    name="verificationMethod" 
                    value="VOICE" 
                    checked={verificationMethod === 'VOICE'} 
                    onChange={e => setVerificationMethod(e.target.value)} 
                  /> Voice Call
                </label>

                <button 
                  type="button" 
                  className="btn btn-secondary" 
                  onClick={handleRequestVerificationCode}
                  disabled={onboardingActionLoading || !!onboardingStatus?.cooldown_until}
                  style={{ fontSize: '0.8rem', padding: '0.3rem 0.8rem' }}
                >
                  {onboardingActionLoading ? 'Requesting...' : (onboardingStatus?.cooldown_until ? '⏳ Cooldown Active' : '📩 Request Code')}
                </button>
              </div>

              <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
                <input 
                  type="text" 
                  className="form-input" 
                  placeholder="Enter 6-digit code" 
                  maxLength={6} 
                  autoComplete="off" 
                  value={verificationCode} 
                  onChange={e => setVerificationCode(e.target.value)} 
                  style={{ width: '180px', letterSpacing: '2px', textAlign: 'center', fontSize: '0.9rem' }}
                />
                <button 
                  type="button" 
                  className="btn btn-primary" 
                  onClick={handleVerifyRegistrationCode}
                  disabled={onboardingActionLoading || !verificationCode}
                  style={{ fontSize: '0.8rem', padding: '0.4rem 0.8rem' }}
                >
                  {onboardingActionLoading ? 'Verifying...' : '✅ Verify Code'}
                </button>

                {onboardingStatus?.onboarding_state === 'VERIFICATION_CODE_VERIFIED' && (
                  <button 
                    type="button" 
                    className="btn btn-success" 
                    onClick={handleActivateLiveNumber}
                    disabled={onboardingActionLoading}
                    style={{ fontSize: '0.8rem', padding: '0.4rem 0.8rem', backgroundColor: '#00ffc4', color: '#000', fontWeight: '600' }}
                  >
                    🚀 Activate Live Number
                  </button>
                )}
              </div>

              {onboardingMessage && <div style={{ color: '#00ffc4', fontSize: '0.8rem', marginTop: '0.5rem' }}>{onboardingMessage}</div>}
              {onboardingError && <div style={{ color: '#ff8888', fontSize: '0.8rem', marginTop: '0.5rem' }}>{onboardingError}</div>}
            </div>
          </div>

          <div style={{ marginTop: '1.2rem' }}>
            <div style={{ display: 'flex', gap: '0.8rem', alignItems: 'center' }}>
              <button 
                type="button" 
                className="btn btn-secondary" 
                onClick={handleTestConnection}
                disabled={testing}
                style={{ fontSize: '0.85rem', padding: '0.5rem 1rem' }}
              >
                {testing ? 'Testing Connection...' : '🧪 Test Meta Connection'}
              </button>
            </div>
            {testStatus && (
              <div style={{ 
                marginTop: '0.8rem', 
                padding: '0.8rem 1rem', 
                borderRadius: '8px',
                fontSize: '0.85rem',
                lineHeight: '1.4',
                background: testStatus.startsWith('✅') ? 'rgba(0, 255, 196, 0.08)' : 'rgba(255, 77, 79, 0.08)',
                border: `1px solid ${testStatus.startsWith('✅') ? 'rgba(0, 255, 196, 0.3)' : 'rgba(255, 77, 79, 0.3)'}`,
                color: testStatus.startsWith('✅') ? '#00ffc4' : '#ff7875'
              }}>
                <div style={{ fontWeight: '600', marginBottom: '0.3rem' }}>
                  {testStatus.startsWith('✅') ? 'Connection Successful' : 'Connection Error'}
                </div>
                <div>{testStatus.replace(/^[✅❌]\s*(Test Failed:\s*)?/, '')}</div>
                {testStatus.includes('OAuth Error 190') && (
                  <div style={{ marginTop: '0.5rem', paddingTop: '0.5rem', borderTop: '1px solid rgba(255, 77, 79, 0.2)', color: '#ffccc7', fontSize: '0.8rem' }}>
                    💡 <strong>How to Fix:</strong> Temporary Meta Graph API tokens expire after 24 hours. To enable permanent, uninterrupted messaging:
                    <ol style={{ paddingLeft: '1.2rem', marginTop: '0.3rem', marginBottom: 0 }}>
                      <li>Go to <strong>Meta Business Suite</strong> → <strong>Business Settings</strong> → <strong>System Users</strong>.</li>
                      <li>Create or select a System User (Admin role) and click <strong>Generate Token</strong> selecting <code>whatsapp_business_messaging</code> and <code>whatsapp_business_management</code>.</li>
                      <li>Select <strong>Never / Permanent</strong> expiration for the token.</li>
                      <li>Paste the Permanent Access Token into the field above and click <strong>Save Settings</strong>.</li>
                    </ol>
                  </div>
                )}
              </div>
            )}
          </div>

          <InstagramSettingsCard />

          <div style={styles.sectionTitle}>2. Brand Profile Details</div>
          
          <div className="responsive-form-row" style={styles.formRow}>
            <div style={styles.inputGroup}>
              <label style={styles.label}>Brand Name</label>
              <input 
                type="text" 
                className="form-input" 
                value={name} 
                onChange={e => setName(e.target.value)} 
                required 
              />
            </div>
            
            <div style={styles.inputGroup}>
              <label style={styles.label}>Physical Store Location / Address</label>
              <input 
                type="text" 
                className="form-input" 
                placeholder="Store address if customers ask..." 
                value={address} 
                onChange={e => setAddress(e.target.value)} 
              />
            </div>
          </div>

          <div className="responsive-form-row" style={styles.formRow}>
            <div style={styles.inputGroup}>
              <label style={styles.label}>Zero-Fee UPI ID (VPA)</label>
              <input
                type="text"
                className="form-input"
                placeholder="e.g., storename@okicici"
                value={upiVpa}
                onChange={e => setUpiVpa(e.target.value)}
              />
              <small style={styles.helperText}>Used to auto-generate dynamic UPI payment links &amp; QR codes on checkout.</small>
            </div>

            <div style={styles.inputGroup}>
              <label style={styles.label}>UPI Payee / Business Display Name</label>
              <input
                type="text"
                className="form-input"
                placeholder="e.g., Silk Boutique Official"
                value={upiPayeeName}
                onChange={e => setUpiPayeeName(e.target.value)}
              />
              <small style={styles.helperText}>Shown in customers&apos; UPI app when paying (falls back to Brand Name).</small>
            </div>
          </div>

          <div style={styles.inputGroup}>
            <label style={styles.label}>WhatsApp Snap-to-Catalog Admin Numbers (E.164)</label>
            <input
              type="text"
              className="form-input"
              placeholder="e.g., +919876543210, +919123456789"
              value={adminPhonesText}
              onChange={e => setAdminPhonesText(e.target.value)}
            />
            <small style={styles.helperText}>
              Authorized owner/staff WhatsApp numbers that can forward product photos with a caption to instantly add SKUs to your catalog.
            </small>
          </div>

          <div style={styles.sectionTitle}>3. AI Grounding Policies & Knowledge Base</div>

          <div style={styles.inputGroup}>
            <label style={styles.label}>Shipping & Delivery Policy</label>
            <textarea 
              className="form-input" 
              style={styles.textarea} 
              placeholder="e.g. Free shipping on orders above 2000. Under 2000 we charge 100 shipping fee. Standard delivery takes 3 days to metro cities..." 
              value={shippingPolicy} 
              onChange={e => setShippingPolicy(e.target.value)}
            />
          </div>

          <div style={styles.inputGroup}>
            <label style={styles.label}>Return & Exchange Policy</label>
            <textarea 
              className="form-input" 
              style={styles.textarea} 
              placeholder="e.g. Easy exchanges within 7 days. Returns are only allowed in case of damaged products with opening video proof..." 
              value={returnPolicy} 
              onChange={e => setReturnPolicy(e.target.value)}
            />
          </div>

          <div style={styles.sectionTitle}>4. Operating Mode & Safety Guardrails (Milestone 4 Pilot)</div>

          {killSwitchEnabled && (
            <div style={styles.emergencyKillBanner}>
              <div style={{ fontWeight: '800', fontSize: '1rem', display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                🚨 EMERGENCY OUTBOUND KILL SWITCH ACTIVE
              </div>
              <div style={{ fontSize: '0.85rem', marginTop: '0.25rem' }}>
                All outbound WhatsApp messages are unconditionally <strong>BLOCKED</strong> at the gateway. Reason: <em>"{killSwitchReason || 'Manual intervention'}"</em>
              </div>
            </div>
          )}

          <div style={styles.inputGroup}>
            <label style={styles.label}>AI Operating Mode</label>
            <div style={{ display: 'flex', gap: '1rem', marginTop: '0.25rem', flexWrap: 'wrap' }}>
              <label style={{ ...styles.radioLabel, borderColor: operatingMode === 'SHADOW' ? '#00ffc4' : 'rgba(255,255,255,0.1)', background: operatingMode === 'SHADOW' ? 'rgba(0,255,196,0.08)' : 'transparent' }}>
                <input 
                  type="radio" 
                  name="operatingMode" 
                  value="SHADOW" 
                  checked={operatingMode === 'SHADOW'} 
                  onChange={() => setOperatingMode('SHADOW')} 
                />
                <div>
                  <div style={{ fontWeight: '700', color: operatingMode === 'SHADOW' ? '#00ffc4' : '#fff' }}>🛡️ Shadow Mode (Default)</div>
                  <div style={{ fontSize: '0.75rem', color: 'var(--text-secondary)' }}>AI responses generated & logged internally. 0 outbound customer messages.</div>
                </div>
              </label>

              <label style={{ ...styles.radioLabel, borderColor: operatingMode === 'HUMAN_APPROVAL' ? '#6366f1' : 'rgba(255,255,255,0.1)', background: operatingMode === 'HUMAN_APPROVAL' ? 'rgba(99,102,241,0.08)' : 'transparent' }}>
                <input 
                  type="radio" 
                  name="operatingMode" 
                  value="HUMAN_APPROVAL" 
                  checked={operatingMode === 'HUMAN_APPROVAL'} 
                  onChange={() => setOperatingMode('HUMAN_APPROVAL')} 
                />
                <div>
                  <div style={{ fontWeight: '700', color: operatingMode === 'HUMAN_APPROVAL' ? '#818cf8' : '#fff' }}>👤 Human Approval Pilot Mode</div>
                  <div style={{ fontSize: '0.75rem', color: 'var(--text-secondary)' }}>AI drafts responses to Inbox. Merchant must approve or edit before sending.</div>
                </div>
              </label>

              <label style={{ ...styles.radioLabel, borderColor: operatingMode === 'AUTONOMOUS' ? '#10b981' : 'rgba(255,255,255,0.1)', background: operatingMode === 'AUTONOMOUS' ? 'rgba(16,185,129,0.08)' : 'transparent' }}>
                <input 
                  type="radio" 
                  name="operatingMode" 
                  value="AUTONOMOUS" 
                  checked={operatingMode === 'AUTONOMOUS'} 
                  onChange={() => setOperatingMode('AUTONOMOUS')} 
                />
                <div>
                  <div style={{ fontWeight: '700', color: operatingMode === 'AUTONOMOUS' ? '#34d399' : '#fff' }}>⚡ Autonomous AI Mode (Live)</div>
                  <div style={{ fontSize: '0.75rem', color: 'var(--text-secondary)' }}>AI automatically replies directly to customers on WhatsApp using your catalog.</div>
                </div>
              </label>
            </div>
          </div>

          {/* Emergency Kill Switch Control Card */}
          <div style={{ background: killSwitchEnabled ? 'rgba(239, 68, 68, 0.12)' : 'rgba(255, 255, 255, 0.03)', border: killSwitchEnabled ? '1px solid #ef4444' : '1px solid rgba(255, 255, 255, 0.1)', borderRadius: '8px', padding: '1.25rem', marginTop: '0.5rem' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <div style={{ fontWeight: '700', fontSize: '0.95rem', color: killSwitchEnabled ? '#f87171' : '#fff', display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  {killSwitchEnabled ? '🚨 Kill Switch Status: ENGAGED' : '⚡ Emergency Outbound Kill Switch'}
                </div>
                <div style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', marginTop: '0.2rem' }}>
                  {killSwitchEnabled 
                    ? `Activated on ${killSwitchActivatedAt ? new Date(killSwitchActivatedAt).toLocaleString() : 'recently'}. Outbound messages are frozen.` 
                    : 'Immediately suspend all outbound WhatsApp customer messaging in case of emergency.'}
                </div>
              </div>
              <button
                type="button"
                className={`btn ${killSwitchEnabled ? 'btn-success' : 'btn-danger'}`}
                onClick={handleToggleKillSwitch}
                disabled={killSwitchLoading}
                style={{ fontSize: '0.85rem', padding: '0.5rem 1rem', whiteSpace: 'nowrap' }}
              >
                {killSwitchLoading ? 'Updating...' : killSwitchEnabled ? '✅ Disengage Kill Switch' : '🛑 ENGAGE KILL SWITCH'}
              </button>
            </div>
          </div>

          {success && <div style={styles.success}>{success}</div>}
          {error && <div style={styles.error}>{error}</div>}

          <button type="submit" className="btn btn-primary" style={styles.saveBtn} disabled={loading}>
            {loading ? 'Saving...' : '💾 Save & Apply Operating Mode & Policies'}
          </button>
        </form>

        {/* Danger Zone: Self-Serve Account Deletion */}
        <div style={{ marginTop: '2.25rem', padding: '1.25rem', borderRadius: '10px', border: '1px solid rgba(239, 68, 68, 0.35)', background: 'rgba(239, 68, 68, 0.06)' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '1rem', flexWrap: 'wrap' }}>
            <div>
              <div style={{ fontWeight: '700', fontSize: '0.95rem', color: '#f87171' }}>
                ⚠️ Danger Zone — Delete Account
              </div>
              <div style={{ fontSize: '0.82rem', color: 'var(--text-secondary)', marginTop: '0.25rem', maxWidth: '560px' }}>
                Permanently remove your user login, disconnect WhatsApp/Instagram API tokens, and deactivate your workspace data. This cannot be undone.
              </div>
            </div>
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => {
                setDeleteConfirmText('');
                setDeletePassword('');
                setDeleteError('');
                setShowDeleteModal(true);
              }}
              style={{ whiteSpace: 'nowrap' }}
            >
              🗑️ Delete Account
            </button>
          </div>
        </div>

        {onNavigateLegal && (
          <div style={{ marginTop: '1.25rem', display: 'flex', gap: '1rem', justifyContent: 'flex-end', fontSize: '0.8rem', color: 'var(--text-secondary)', flexWrap: 'wrap' }}>
            <button type="button" onClick={() => onNavigateLegal('privacy')} style={{ background: 'none', border: 'none', color: 'var(--text-secondary)', cursor: 'pointer', textDecoration: 'underline', padding: 0 }}>
              Privacy Policy
            </button>
            <button type="button" onClick={() => onNavigateLegal('terms')} style={{ background: 'none', border: 'none', color: 'var(--text-secondary)', cursor: 'pointer', textDecoration: 'underline', padding: 0 }}>
              Terms of Service
            </button>
          </div>
        )}
      </div>

      {showDeleteModal && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(2, 6, 23, 0.78)', backdropFilter: 'blur(4px)', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: '1rem', zIndex: 1000 }}>
          <div className="glass-panel" style={{ maxWidth: '440px', width: '100%', padding: '1.75rem', borderRadius: '14px', border: '1px solid rgba(239, 68, 68, 0.45)', background: '#0f172a' }}>
            <h3 style={{ margin: '0 0 0.5rem', color: '#f87171' }}>Confirm Account Deletion</h3>
            <p style={{ margin: '0 0 1.25rem', fontSize: '0.85rem', color: 'var(--text-secondary)', lineHeight: 1.55 }}>
              This will permanently delete your account and disconnect active Meta channels. Type <strong>DELETE</strong> below to confirm.
            </p>
            <form onSubmit={handleDeleteAccount} style={{ display: 'flex', flexDirection: 'column', gap: '0.9rem' }}>
              <div style={styles.inputGroup}>
                <label style={styles.label}>Type DELETE to confirm</label>
                <input
                  type="text"
                  className="form-input"
                  placeholder="DELETE"
                  value={deleteConfirmText}
                  onChange={(e) => setDeleteConfirmText(e.target.value)}
                  required
                />
              </div>
              <div style={styles.inputGroup}>
                <label style={styles.label}>Current Password (required for email/password accounts)</label>
                <input
                  type="password"
                  className="form-input"
                  placeholder="Enter your password"
                  value={deletePassword}
                  onChange={(e) => setDeletePassword(e.target.value)}
                />
              </div>
              {deleteError && <div style={styles.error}>{deleteError}</div>}
              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '0.75rem', marginTop: '0.25rem' }}>
                <button type="button" className="btn btn-secondary" onClick={() => setShowDeleteModal(false)} disabled={deleteLoading}>
                  Cancel
                </button>
                <button type="submit" className="btn btn-danger" disabled={deleteLoading || deleteConfirmText.trim() !== 'DELETE'}>
                  {deleteLoading ? 'Deleting...' : 'Permanently Delete'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}

const styles = {
  container: {
    display: 'flex',
    justifyContent: 'center',
    padding: '1.5rem 1rem 4rem 1rem',
    width: '100%',
    boxSizing: 'border-box',
  },
  card: {
    width: '100%',
    maxWidth: '760px',
    padding: '2rem',
    borderRadius: 'var(--border-radius-md)',
    boxSizing: 'border-box',
    display: 'flex',
    flexDirection: 'column',
    gap: '1rem',
  },
  header: {
    borderBottom: '1px solid var(--glass-border)',
    paddingBottom: '1rem',
    marginBottom: '1rem',
  },
  subtitle: {
    fontSize: '0.85rem',
    color: 'var(--text-secondary)',
    marginTop: '0.25rem',
  },
  sectionTitle: {
    fontSize: '0.85rem',
    fontWeight: '700',
    color: 'var(--accent-secondary)',
    textTransform: 'uppercase',
    letterSpacing: '0.05em',
    marginTop: '1.25rem',
    marginBottom: '0.5rem',
    borderBottom: '1px dashed rgba(255, 255, 255, 0.08)',
    paddingBottom: '0.25rem',
  },
  form: {
    display: 'flex',
    flexDirection: 'column',
    gap: '1.25rem',
    width: '100%',
    boxSizing: 'border-box',
  },
  formRow: {
    display: 'flex',
    gap: '1rem',
    width: '100%',
    boxSizing: 'border-box',
  },
  inputGroup: {
    flex: 1,
    display: 'flex',
    flexDirection: 'column',
    gap: '0.4rem',
    width: '100%',
    boxSizing: 'border-box',
  },
  label: {
    fontSize: '0.75rem',
    fontWeight: '700',
    color: 'var(--text-secondary)',
  },
  textarea: {
    minHeight: '85px',
    resize: 'vertical',
    lineHeight: '1.4',
    width: '100%',
    boxSizing: 'border-box',
  },
  textareaLarge: {
    minHeight: '110px',
    resize: 'vertical',
    lineHeight: '1.4',
    width: '100%',
    boxSizing: 'border-box',
  },
  success: {
    color: 'var(--success)',
    background: 'rgba(16, 185, 129, 0.1)',
    border: '1px solid rgba(16, 185, 129, 0.2)',
    padding: '0.75rem',
    borderRadius: 'var(--border-radius-sm)',
    fontSize: '0.85rem',
    textAlign: 'center',
  },
  error: {
    color: 'var(--danger)',
    background: 'rgba(239, 68, 68, 0.1)',
    border: '1px solid rgba(239, 68, 68, 0.2)',
    padding: '0.75rem',
    borderRadius: 'var(--border-radius-sm)',
    fontSize: '0.85rem',
    textAlign: 'center',
    wordBreak: 'break-word',
  },
  saveBtn: {
    marginTop: '1rem',
    height: '46px',
    width: '100%',
  },
  emergencyKillBanner: {
    background: 'rgba(239, 68, 68, 0.15)',
    border: '2px solid #ef4444',
    borderRadius: '8px',
    padding: '1rem',
    color: '#fee2e2',
    animation: 'pulse 2s infinite',
  },
  radioLabel: {
    flex: 1,
    display: 'flex',
    alignItems: 'flex-start',
    gap: '0.6rem',
    padding: '0.85rem',
    borderRadius: '8px',
    border: '1px solid rgba(255, 255, 255, 0.1)',
    cursor: 'pointer',
    transition: 'all 0.2s ease',
  },
};
