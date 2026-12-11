import { useEffect, useRef, useState } from "react";

interface Props {
  text: string;
  ttlSeconds: number;
  yesLabel: string;
  noLabel: string;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmationCard({
  text,
  ttlSeconds,
  yesLabel,
  noLabel,
  onConfirm,
  onCancel,
}: Props) {
  const [remaining, setRemaining] = useState(ttlSeconds);
  const yesRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    setRemaining(ttlSeconds);
    yesRef.current?.focus();
    const timer = window.setInterval(() => {
      setRemaining((prev) => (prev > 0 ? prev - 1 : 0));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [text, ttlSeconds]);

  return (
    <div className="confirmation-card" role="alertdialog" aria-label="Action Confirmation">
      <p className="confirmation-text">{text}</p>
      <div className="confirmation-footer">
        <div className="controls-row">
          <button
            ref={yesRef}
            type="button"
            className="btn-primary"
            disabled={remaining === 0}
            onClick={onConfirm}
          >
            {yesLabel}
          </button>
          <button type="button" className="btn-secondary" onClick={onCancel}>
            {noLabel}
          </button>
        </div>
        <span className="muted tabular">{remaining}s</span>
      </div>
    </div>
  );
}
