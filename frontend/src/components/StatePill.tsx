export type VoiceUiState =
  | "idle"
  | "listening"
  | "thinking"
  | "speaking"
  | "awaiting_confirmation"
  | "muted"
  | "transferring";

interface Props {
  state: VoiceUiState;
  label: string;
}

export function StatePill({ state, label }: Props) {
  return (
    <span className={`state-pill state-${state}`} role="status" aria-live="polite">
      <span className="state-dot" aria-hidden="true" />
      {label}
    </span>
  );
}
