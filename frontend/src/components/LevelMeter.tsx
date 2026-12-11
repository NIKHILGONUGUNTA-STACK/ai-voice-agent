interface Props {
  rms: number;
  active: boolean;
}

export function LevelMeter({ rms, active }: Props) {
  if (!active) return null;
  const normalized = Math.min(1, rms / 0.12);
  const bars = 7;
  return (
    <div className="level-meter" aria-label="Microphone input level">
      {Array.from({ length: bars }, (_, idx) => {
        const threshold = (idx + 1) / bars;
        const lit = normalized >= threshold * 0.6;
        return <span key={idx} className={lit ? "meter-bar lit" : "meter-bar"} />;
      })}
    </div>
  );
}
