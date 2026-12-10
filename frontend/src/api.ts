import { appConfig } from "./config";

export interface ApiEnvelope<T> {
  data: T | null;
  error: { code: string; message: string } | null;
  correlation_id: string;
}

export interface SessionCreateData {
  session_id: string;
  ws_url: string;
  ws_token: string;
  disclosure: string;
}

export interface AuthStartData {
  auth_state: string;
  masked_mobile: string;
  simulated_sms_otp: string;
}

export interface AuditEventItem {
  event_id: number;
  ts: string | null;
  event_type: string;
  actor: string;
  outcome: string;
  detail: Record<string, unknown>;
  correlation_id: string;
}

export interface TurnItem {
  turn_id: number;
  role: string;
  text_redacted: string;
  language: string | null;
  intent: string | null;
  interrupted: boolean;
}

export interface HandoffItem {
  handoff_id: string;
  session_id: string;
  department: string;
  reason: string;
  summary: string;
  auth_state: string;
  status: string;
  created_at: string | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<ApiEnvelope<T>> {
  const url = `${appConfig.apiBaseUrl}${path}`;
  const resp = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-Correlation-ID": crypto.randomUUID(),
      ...(init?.headers ?? {}),
    },
  });
  return (await resp.json()) as ApiEnvelope<T>;
}

export function createSession(language: string) {
  return request<SessionCreateData>("/api/v1/sessions", {
    method: "POST",
    body: JSON.stringify({ language }),
  });
}

export function startAuth(sessionId: string, mobile: string) {
  return request<AuthStartData>(`/api/v1/sessions/${sessionId}/auth/start`, {
    method: "POST",
    body: JSON.stringify({ mobile }),
  });
}

export function verifyOtp(sessionId: string, otp: string) {
  return request<{ auth_state: string }>(`/api/v1/sessions/${sessionId}/auth/verify`, {
    method: "POST",
    body: JSON.stringify({ otp }),
  });
}

export function fetchSessionAudit(sessionId: string) {
  return request<{ session_id: string; events: AuditEventItem[]; turns: TurnItem[] }>(
    `/api/v1/audit/sessions/${sessionId}`
  );
}

export function fetchHandoffs() {
  return request<HandoffItem[]>("/api/v1/handoffs");
}
