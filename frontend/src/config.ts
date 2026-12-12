export const appConfig = {
  apiBaseUrl: (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "",
  wsBaseUrl: (import.meta.env.VITE_WS_BASE_URL as string | undefined) ?? "",
  audioSampleRate: Number(import.meta.env.VITE_AUDIO_SAMPLE_RATE ?? 16000),
  bargeInThreshold: Number(import.meta.env.VITE_BARGE_IN_THRESHOLD ?? 0.06),
};

export function buildWsUrl(relativeWsPath: string): string {
  if (appConfig.wsBaseUrl) {
    return `${appConfig.wsBaseUrl.replace(/\/$/, "")}${relativeWsPath}`;
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}${relativeWsPath}`;
}
