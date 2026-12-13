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
  const text = await resp.text();
  try {
    return JSON.parse(text) as ApiEnvelope<T>;
  } catch {
    return {
      data: null,
      error: { code: `HTTP_${resp.status}`, message: text || resp.statusText },
      correlation_id: "",
    };
  }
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

export function updateHandoffStatus(handoffId: string, status: "ACCEPTED" | "RESOLVED") {
  return request<{ handoff_id: string; status: string }>(`/api/v1/handoffs/${handoffId}`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
}

export interface AnalyticsSummary {
  total_sessions: number;
  total_handoffs: number;
  interrupted_turns: number;
  auth_failures: number;
  guard_blocks: number;
  handoffs_by_department: Record<string, number>;
  sessions_by_language: Record<string, number>;
}

export function fetchAnalytics() {
  return request<AnalyticsSummary>("/api/v1/analytics/summary");
}

export interface HealthStatus {
  status: string;
  env: string;
  providers?: Record<string, string>;
}

export async function fetchHealth(): Promise<HealthStatus | null> {
  try {
    const resp = await fetch(`${appConfig.apiBaseUrl}/health`);
    if (!resp.ok) return null;
    return (await resp.json()) as HealthStatus;
  } catch {
    return null;
  }
}
