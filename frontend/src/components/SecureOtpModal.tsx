import { useState } from "react";
import { startAuth, verifyOtp } from "../api";

interface Props {
  sessionId: string;
  open: boolean;
  onClose: () => void;
  onOtpIssued: (maskedMobile: string, otp: string) => void;
  onVerified: () => void;
}

export function SecureOtpModal({
  sessionId,
  open,
  onClose,
  onOtpIssued,
  onVerified,
}: Props) {
  const [mobile, setMobile] = useState("");
  const [otp, setOtp] = useState("");
  const [issuedOtp, setIssuedOtp] = useState<{ maskedMobile: string; code: string } | null>(null);
  const [step, setStep] = useState<"mobile" | "otp">("mobile");
  const [statusMsg, setStatusMsg] = useState("");
  const [busy, setBusy] = useState(false);

  if (!open) return null;

  async function handleStartAuth(e?: React.FormEvent) {
    e?.preventDefault();
    if (!mobile.trim()) return;
    setBusy(true);
    setStatusMsg("");
    try {
      const res = await startAuth(sessionId, mobile.trim());
      if (res.error) {
        setStatusMsg(res.error.message);
      } else if (res.data) {
        onOtpIssued(res.data.masked_mobile, res.data.simulated_sms_otp);
        setIssuedOtp({
          maskedMobile: res.data.masked_mobile,
          code: res.data.simulated_sms_otp,
        });
        setStep("otp");
        setStatusMsg(`OTP issued for ${res.data.masked_mobile}.`);
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleVerify() {
    if (otp.length < 4) return;
    setBusy(true);
    setStatusMsg("");
    try {
      const res = await verifyOtp(sessionId, otp);
      if (res.error) {
        setStatusMsg(res.error.message);
        setOtp("");
      } else if (res.data?.auth_state === "AUTHENTICATED") {
        onVerified();
        setOtp("");
        setIssuedOtp(null);
        setStep("mobile");
        onClose();
      }
    } finally {
      setBusy(false);
    }
  }

  function pressDigit(d: string) {
    if (otp.length < 6) {
      setOtp((prev) => prev + d);
    }
  }

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Secure Verification">
      <div className="modal-card">
        <div className="modal-header">
          <h3>Secure Verification</h3>
          <button
            type="button"
            className="btn-secondary"
            aria-label="Close verification"
            onClick={onClose}
          >
            Close
          </button>
        </div>

        <p className="muted">
          Your code is posted directly to the REST API and is never shared with voice, STT, or the AI assistant.
        </p>

        {issuedOtp && step === "otp" && (
          <div className="sms-box" style={{ marginBottom: 12 }}>
            <strong>Simulated SMS ({issuedOtp.maskedMobile})</strong>
            <div>
              OTP: <code>{issuedOtp.code}</code>
            </div>
          </div>
        )}

        {step === "mobile" ? (
          <form className="stack" onSubmit={handleStartAuth}>
            <label htmlFor="mobile-input">Registered Mobile Number</label>
            <input
              id="mobile-input"
              type="tel"
              autoFocus
              value={mobile}
              onChange={(e) => setMobile(e.target.value)}
              placeholder="e.g. 9820112233"
            />
            <button type="submit" className="btn-primary" disabled={busy || !mobile.trim()}>
              {busy ? "Sending..." : "Send OTP"}
            </button>
          </form>
        ) : (
          <div className="stack">
            <div className="otp-display tabular" aria-live="polite">
              {otp ? otp.replace(/./g, "•") : "Enter 6-digit OTP"}
            </div>
            <div className="keypad-grid">
              {["1", "2", "3", "4", "5", "6", "7", "8", "9", "Clear", "0", "Back"].map((key) => (
                <button
                  key={key}
                  type="button"
                  className="btn-secondary tabular"
                  onClick={() => {
                    if (key === "Clear") setOtp("");
                    else if (key === "Back") setOtp((p) => p.slice(0, -1));
                    else pressDigit(key);
                  }}
                >
                  {key}
                </button>
              ))}
            </div>
            <button
              type="button"
              className="btn-primary"
              disabled={busy || otp.length < 4}
              onClick={handleVerify}
            >
              {busy ? "Verifying..." : "Verify OTP"}
            </button>
          </div>
        )}

        {statusMsg && <p className="status-note">{statusMsg}</p>}
      </div>
    </div>
  );
}
