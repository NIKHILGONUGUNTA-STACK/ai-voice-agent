import { VoiceUiState } from "./StatePill";

interface AgentPresencePanelProps {
  voiceState: VoiceUiState;
  stateLabel: string;
  micActive: boolean;
  micRms: number;
  authState: string;
  detectedLang: string;
  verifiedLabel: string;
  unverifiedLabel: string;
  onQuickPrompt: (prompt: string) => void;
}

const BAR_WEIGHTS = [0.4, 0.7, 0.95, 0.6, 1.0, 0.75, 0.9, 0.55, 0.45];

const QUICK_PROMPTS = [
  "What services or plans do you offer?",
  "Check my account or service status",
  "Update my notification preferences",
  "I want to speak to a human agent",
];

export function AgentPresencePanel({
  voiceState,
  stateLabel,
  micActive,
  micRms,
  authState,
  detectedLang,
  verifiedLabel,
  unverifiedLabel,
  onQuickPrompt,
}: AgentPresencePanelProps) {
  const isSpeaking = voiceState === "speaking";
  const isThinking = voiceState === "thinking";
  const isListening = voiceState === "listening" && micActive;
  const isActive = voiceState !== "idle";

  return (
    <aside className="panel stack" aria-label="Voice Assistant Status">
      <div className="panel-header">
        <h2>Voice Assistant</h2>
        <span className={authState === "AUTHENTICATED" ? "badge-verified" : "muted"}>
          {authState === "AUTHENTICATED" ? verifiedLabel : unverifiedLabel}
        </span>
      </div>

      <div className={`presence-card presence-${voiceState}`}>
        <div
          className="voice-wave"
          role="img"
          aria-label={`Voice state: ${stateLabel}`}
        >
          {BAR_WEIGHTS.map((w, idx) => {
            const levelScale = isListening
              ? Math.min(1, Math.max(0.18, micRms * 10 * w))
              : isSpeaking
                ? 0.35 + w * 0.65
                : isThinking
                  ? 0.3 + (idx % 2) * 0.25
                  : 0.16;
            return (
              <span
                key={idx}
                className={`wave-bar ${isSpeaking ? "wave-speaking" : ""} ${
                  isThinking ? "wave-thinking" : ""
                } ${isListening ? "wave-listening" : ""}`}
                style={{
                  height: `${Math.round(levelScale * 48)}px`,
                  animationDelay: `${idx * 90}ms`,
                }}
              />
            );
          })}
        </div>

        <div className="presence-meta">
          <strong>{stateLabel}</strong>
          <span className="muted">
            {isListening
              ? "Microphone active — speak naturally"
              : isSpeaking
                ? "Speaking response (interrupt anytime)"
                : isThinking
                  ? "Checking your request..."
                  : voiceState === "awaiting_confirmation"
                    ? "Say Yes or No, or use the buttons"
                    : "Start a call to begin"}
          </span>
        </div>
      </div>

      <div className="subpanel">
        <div className="panel-header">
          <h3>Language</h3>
          <span className="class-chip">{detectedLang.toUpperCase()}</span>
        </div>
        <p className="muted" style={{ marginTop: 6 }}>
          Automatic detection across English, Hindi, Hinglish, Telugu, and Tamil.
        </p>
      </div>

      <div className="subpanel">
        <h3>Try saying</h3>
        <div className="prompt-chips">
          {QUICK_PROMPTS.map((q) => (
            <button
              key={q}
              type="button"
              className="chip-btn"
              disabled={!isActive}
              onClick={() => onQuickPrompt(q)}
            >
              {q}
            </button>
          ))}
        </div>
      </div>
    </aside>
  );
}
