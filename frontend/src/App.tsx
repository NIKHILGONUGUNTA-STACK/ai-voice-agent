import { useEffect, useRef, useState } from "react";
import {
  AgentItem,
  AnalyticsSummary,
  AuditEventItem,
  createSession,
  fetchAgents,
  fetchAnalytics,
  fetchHandoffs,
  fetchHealth,
  fetchPacks,
  fetchSessionAudit,
  fetchTenants,
  HandoffItem,
  HealthStatus,
  PackItem,
  TenantItem,
} from "./api";
import { AgentDesk } from "./components/AgentDesk";
import { AgentPresencePanel } from "./components/AgentPresencePanel";
import { AnalyticsTab } from "./components/AnalyticsTab";
import { BackOfficePanel, ToolEventItem } from "./components/BackOfficePanel";
import { ConfirmationCard } from "./components/ConfirmationCard";
import { ControlPlanePanel } from "./components/ControlPlanePanel";
import { LevelMeter } from "./components/LevelMeter";
import { SecureOtpModal } from "./components/SecureOtpModal";
import { StatePill, VoiceUiState } from "./components/StatePill";
import { appConfig, buildWsUrl } from "./config";
import { getUiCatalog } from "./i18n";

type TabId = "console" | "backoffice" | "desk" | "analytics" | "controlplane";

interface TranscriptLine {
  id: number;
  role: "caller" | "agent" | "system";
  text: string;
  interrupted?: boolean;
}

interface LatencyInfo {
  turn_id: number;
  stt_ms: number;
  llm_ms: number;
  tts_first_audio_ms: number;
  total_ttfa_ms: number;
}

export function App() {
  const [activeTab, setActiveTab] = useState<TabId>("console");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [detectedLang, setDetectedLang] = useState<string>("auto");
  const [voiceState, setVoiceState] = useState<VoiceUiState>("idle");
  const [callEnded, setCallEnded] = useState(false);
  const [workflowState, setWorkflowState] = useState("IDLE");
  const [authState, setAuthState] = useState("UNAUTHENTICATED");
  const [micActive, setMicActive] = useState(false);
  const [micRms, setMicRms] = useState(0);
  const [micError, setMicError] = useState<string | null>(null);
  const [stillChecking, setStillChecking] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [textInput, setTextInput] = useState("");
  const [transcript, setTranscript] = useState<TranscriptLine[]>([]);
  const [toolEvents, setToolEvents] = useState<ToolEventItem[]>([]);
  const [auditEvents, setAuditEvents] = useState<AuditEventItem[]>([]);
  const [handoffs, setHandoffs] = useState<HandoffItem[]>([]);
  const [analytics, setAnalytics] = useState<AnalyticsSummary | null>(null);
  const [packs, setPacks] = useState<PackItem[]>([]);
  const [tenants, setTenants] = useState<TenantItem[]>([]);
  const [agents, setAgents] = useState<AgentItem[]>([]);
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [otpOpen, setOtpOpen] = useState(false);
  const [simulatedSms, setSimulatedSms] = useState<{ maskedMobile: string; otp: string } | null>(null);
  const [pendingConfirm, setPendingConfirm] = useState<{ text: string; ttl: number } | null>(null);
  const [lastLatency, setLastLatency] = useState<LatencyInfo | null>(null);
  const [autoScroll, setAutoScroll] = useState(true);

  const debugMode = new URLSearchParams(window.location.search).get("debug") === "1";

  const wsRef = useRef<WebSocket | null>(null);
  const micCtxRef = useRef<AudioContext | null>(null);
  const playbackCtxRef = useRef<AudioContext | null>(null);
  const activeSourcesRef = useRef<AudioBufferSourceNode[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const transcriptEndRef = useRef<HTMLDivElement | null>(null);
  const voiceStateRef = useRef<VoiceUiState>("idle");
  const bargeInFramesRef = useRef<number>(0);
  const userEndedRef = useRef<boolean>(false);
  const reconnectAttemptsRef = useRef<number>(0);
  const activeSessionIdRef = useRef<string | null>(null);
  const currentTurnIdRef = useRef<number>(0);
  const playStartMsRef = useRef<number>(0);
  const nextPlayTimeRef = useRef<number>(0);
  const ttsSampleRateRef = useRef<number>(appConfig.audioSampleRate);
  const checkingTimerRef = useRef<number | null>(null);
  const lineSeqRef = useRef<number>(1);
  const toolSeqRef = useRef<number>(1);

  useEffect(() => {
    voiceStateRef.current = voiceState;
  }, [voiceState]);

  const t = getUiCatalog(detectedLang);

  function addLine(role: TranscriptLine["role"], text: string) {
    setTranscript((prev) => [...prev, { id: lineSeqRef.current++, role, text }]);
  }

  useEffect(() => {
    if (autoScroll) {
      transcriptEndRef.current?.scrollIntoView({ behavior: "smooth" });
    }
  }, [transcript, autoScroll]);

  async function refreshAudit(sid = sessionId) {
    if (!sid) return;
    const res = await fetchSessionAudit(sid);
    if (res.data) setAuditEvents(res.data.events);
  }

  async function refreshHandoffs() {
    const res = await fetchHandoffs();
    if (res.data) setHandoffs(res.data);
  }

  async function refreshAnalytics() {
    const res = await fetchAnalytics();
    if (res.data) setAnalytics(res.data);
  }

  async function refreshControlPlane() {
    const [pList, tRes, aRes] = await Promise.all([
      fetchPacks(),
      fetchTenants(),
      fetchAgents(),
    ]);
    setPacks(pList);
    if (tRes.data) setTenants(tRes.data);
    if (aRes.data) setAgents(aRes.data);
  }

  useEffect(() => {
    fetchHealth().then(setHealth);
    refreshHandoffs();
  }, []);

  useEffect(() => {
    if (voiceState === "idle") {
      setElapsedSec(0);
      return;
    }
    const timer = window.setInterval(() => setElapsedSec((s) => s + 1), 1000);
    return () => window.clearInterval(timer);
  }, [voiceState !== "idle"]);

  function formatTimer(sec: number) {
    const m = String(Math.floor(sec / 60)).padStart(2, "0");
    const s = String(sec % 60).padStart(2, "0");
    return `${m}:${s}`;
  }

  function clearCheckingTimer() {
    if (checkingTimerRef.current !== null) {
      window.clearTimeout(checkingTimerRef.current);
      checkingTimerRef.current = null;
    }
    setStillChecking(false);
  }

  function stopPlayback() {
    for (const src of activeSourcesRef.current) {
      try {
        src.stop();
      } catch {
        // already stopped
      }
    }
    activeSourcesRef.current = [];
    if (playbackCtxRef.current) {
      nextPlayTimeRef.current = playbackCtxRef.current.currentTime;
    } else {
      nextPlayTimeRef.current = 0;
    }
  }

  function playPcm16Chunk(buffer: ArrayBuffer) {
    if (!playbackCtxRef.current || playbackCtxRef.current.state === "closed") {
      playbackCtxRef.current = new AudioContext({ sampleRate: ttsSampleRateRef.current });
    }
    const ctx = playbackCtxRef.current;
    if (ctx.state === "suspended") {
      void ctx.resume();
    }
    const int16 = new Int16Array(buffer);
    if (int16.length === 0) return;
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
      float32[i] = int16[i] / 0x8000;
    }
    const audioBuf = ctx.createBuffer(1, float32.length, ttsSampleRateRef.current);
    audioBuf.copyToChannel(float32, 0);
    const src = ctx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(ctx.destination);
    src.onended = () => {
      activeSourcesRef.current = activeSourcesRef.current.filter((s) => s !== src);
    };
    activeSourcesRef.current.push(src);
    const now = ctx.currentTime;
    const startAt = Math.max(now, nextPlayTimeRef.current);
    src.start(startAt);
    nextPlayTimeRef.current = startAt + audioBuf.duration;
  }

  // Placeholder removed — startCall moved below connectWebSocket

  function connectWebSocket(session_id: string, ws_url: string, isReconnect: boolean) {
    const ws = new WebSocket(buildWsUrl(ws_url));
    ws.binaryType = "arraybuffer";
    wsRef.current = ws;

    const pingTimer = window.setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "ping" }));
      }
    }, 20000);

    ws.onopen = () => {
      reconnectAttemptsRef.current = 0;
      setMicError(null);
      ws.send(JSON.stringify({ type: "session.start", lang_pref: "auto" }));
      setVoiceState("listening");
      if (!isReconnect) {
        void startMic();
      }
    };

    ws.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        playPcm16Chunk(ev.data);
        return;
      }
      const msg = JSON.parse(String(ev.data));
      if (msg.type === "session.ready") {
        if (!isReconnect) {
          addLine("system", msg.disclosure);
        }
      } else if (msg.type === "pong") {
        return;
      } else if (msg.type === "transcript.final") {
        if (msg.lang) setDetectedLang(msg.lang);
        addLine("caller", msg.text);
        setVoiceState("thinking");
        clearCheckingTimer();
        checkingTimerRef.current = window.setTimeout(() => setStillChecking(true), 3000);
      } else if (msg.type === "agent.text") {
        clearCheckingTimer();
        currentTurnIdRef.current = msg.turn_id;
        addLine("agent", msg.text);
      } else if (msg.type === "confirmation.request") {
        setPendingConfirm({ text: msg.text, ttl: msg.ttl_s || 120 });
        setVoiceState("awaiting_confirmation");
      } else if (msg.type === "tts.start") {
        ttsSampleRateRef.current = msg.sample_rate || appConfig.audioSampleRate;
        playStartMsRef.current = performance.now();
        bargeInFramesRef.current = 0;
        nextPlayTimeRef.current = 0;
        setVoiceState("speaking");
      } else if (msg.type === "tts.end") {
        setVoiceState((prev) =>
          prev === "awaiting_confirmation" ? "awaiting_confirmation" : "listening"
        );
        refreshAudit(session_id);
      } else if (msg.type === "latency.update") {
        setLastLatency(msg as LatencyInfo);
      } else if (msg.type === "state.update") {
        setWorkflowState(msg.workflow_state);
        setAuthState(msg.auth_state);
        if (msg.workflow_state !== "AWAITING_CONFIRMATION") {
          setPendingConfirm(null);
        }
      } else if (msg.type === "tool.event") {
        setToolEvents((prev) => [
          ...prev,
          {
            id: toolSeqRef.current++,
            name: msg.name,
            toolClass: msg.tool_class || "read",
            status: msg.status,
            latencyMs: msg.latency_ms || 0,
            ts: new Date().toLocaleTimeString(),
          },
        ]);
      } else if (msg.type === "secure_input.request") {
        setOtpOpen(true);
      } else if (msg.type === "handoff.created") {
        setVoiceState("transferring");
        addLine("system", `Transferring to ${msg.department} (Ref: ${msg.ref})`);
        refreshHandoffs();
      } else if (msg.type === "error") {
        clearCheckingTimer();
        setMicError(msg.message || "Voice service error. You can type below.");
        setVoiceState("listening");
      }
    };

    ws.onclose = () => {
      window.clearInterval(pingTimer);
      clearCheckingTimer();
      stopPlayback();
      if (!userEndedRef.current && reconnectAttemptsRef.current < 3 && activeSessionIdRef.current) {
        reconnectAttemptsRef.current += 1;
        setMicError(`Reconnecting (${reconnectAttemptsRef.current}/3)...`);
        window.setTimeout(() => {
          if (!userEndedRef.current && activeSessionIdRef.current) {
            connectWebSocket(activeSessionIdRef.current, ws_url, true);
          }
        }, 800);
        return;
      }
      stopMic();
      setVoiceState("idle");
      if (!userEndedRef.current) {
        setMicError("Call connection lost unexpectedly. Click Start call to reconnect.");
        addLine("system", "Connection lost. Click Start call to start a new session.");
      }
    };
  }

  async function startCall() {
    userEndedRef.current = false;
    reconnectAttemptsRef.current = 0;
    setMicError(null);
    setCallEnded(false);
    // Warm up playback AudioContext on user gesture so browser autoplay never blocks TTS
    if (!playbackCtxRef.current || playbackCtxRef.current.state === "closed") {
      playbackCtxRef.current = new AudioContext({ sampleRate: ttsSampleRateRef.current });
    }
    if (playbackCtxRef.current.state === "suspended") {
      await playbackCtxRef.current.resume().catch(() => {});
    }
    const res = await createSession("auto");
    if (!res.data) return;
    const { session_id, ws_url } = res.data;
    activeSessionIdRef.current = session_id;
    setSessionId(session_id);
    setDetectedLang("auto");
    setTranscript([]);
    setToolEvents([]);
    setAuditEvents([]);
    setWorkflowState("IDLE");
    setAuthState("UNAUTHENTICATED");
    setSimulatedSms(null);
    setPendingConfirm(null);
    setLastLatency(null);

    connectWebSocket(session_id, ws_url, false);
  }

  function endCall() {
    userEndedRef.current = true;
    clearCheckingTimer();
    stopPlayback();
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "session.end" }));
      wsRef.current.close();
    }
    stopMic();
    setVoiceState("idle");
    setPendingConfirm(null);
    setCallEnded(true);
    refreshAudit();
  }

  async function startMic() {
    if (micActive) return;
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;

    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      setMicError(null);
      streamRef.current = stream;
      const ctx = new AudioContext();
      if (ctx.state === "suspended") {
        await ctx.resume();
      }
      micCtxRef.current = ctx;
      await ctx.audioWorklet.addModule("/pcm-processor.js");

      const source = ctx.createMediaStreamSource(stream);
      const worklet = new AudioWorkletNode(ctx, "pcm-capture-processor", {
        processorOptions: { targetSampleRate: appConfig.audioSampleRate },
      });

      worklet.port.onmessage = (e) => {
        const { pcm16, rms } = e.data as { pcm16: ArrayBuffer; rms: number };
        setMicRms(rms);
        const sinceTtsStart = performance.now() - playStartMsRef.current;
        if (voiceStateRef.current === "speaking" && sinceTtsStart > 400 && rms >= appConfig.bargeInThreshold) {
          bargeInFramesRef.current += 1;
        } else {
          bargeInFramesRef.current = 0;
        }
        if (voiceStateRef.current === "speaking" && bargeInFramesRef.current >= 8) {
          bargeInFramesRef.current = 0;
          stopPlayback();
          const playedMs = Math.round(sinceTtsStart);
          wsRef.current?.send(
            JSON.stringify({
              type: "barge_in",
              turn_id: currentTurnIdRef.current,
              played_ms: playedMs,
            })
          );
          setTranscript((prev) =>
            prev.map((line, i) =>
              i === prev.length - 1 && line.role === "agent"
                ? { ...line, interrupted: true }
                : line
            )
          );
          setVoiceState("listening");
        }
        if (wsRef.current?.readyState === WebSocket.OPEN) {
          wsRef.current.send(pcm16);
        }
      };

      source.connect(worklet);
      setMicActive(true);
    } catch {
      setMicError(t.controls.micDenied);
    }
  }

  async function toggleMic() {
    if (micActive) {
      stopMic();
      return;
    }
    await startMic();
  }

  function stopMic() {
    streamRef.current?.getTracks().forEach((tr) => tr.stop());
    streamRef.current = null;
    if (micCtxRef.current && micCtxRef.current.state !== "closed") {
      void micCtxRef.current.close().catch(() => {});
    }
    micCtxRef.current = null;
    setMicActive(false);
    setMicRms(0);
  }

  function sendText(text: string) {
    if (!text.trim() || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    wsRef.current.send(JSON.stringify({ type: "text.input", text: text.trim() }));
  }

  function handleTextSubmit(e: React.FormEvent) {
    e.preventDefault();
    sendText(textInput);
    setTextInput("");
  }

  const providers = health?.providers ?? {};
  const providerList = ["stt", "tts", "llm", "db"];

  return (
    <div className="app-shell">
      <header className="top-bar">
        <h1>{t.appTitle}</h1>
        <div className="provider-row">
          {providerList.map((p) => {
            const ok = Boolean(health && providers[p]);
            return (
              <span key={p} className="provider-dot">
                <span className={ok ? "dot dot-ok" : "dot dot-down"} />
                {p.toUpperCase()}: {ok ? "OK" : "Down"}
              </span>
            );
          })}
          <span className="state-pill">LANG: {detectedLang.toUpperCase()}</span>
        </div>
      </header>

      <div className="sim-banner" role="banner">
        {t.simulatedBanner}
      </div>

      <nav className="nav-tabs" aria-label="Primary navigation">
        <button
          type="button"
          className={activeTab === "console" ? "tab-btn active" : "tab-btn"}
          onClick={() => setActiveTab("console")}
        >
          Customer: {t.tabs.call}
        </button>
        <span className="nav-divider" aria-hidden="true">|</span>
        <span className="nav-group-label">Operations:</span>
        {(
          [
            ["backoffice", t.tabs.backOffice],
            ["desk", `${t.tabs.agentDesk} (${handoffs.length})`],
            ["analytics", t.tabs.analytics],
            ["controlplane", "Control Plane"],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            className={activeTab === id ? "tab-btn active" : "tab-btn"}
            onClick={() => {
              setActiveTab(id);
              if (id === "desk") refreshHandoffs();
              if (id === "analytics") refreshAnalytics();
              if (id === "backoffice") refreshAudit();
              if (id === "controlplane") refreshControlPlane();
            }}
          >
            {label}
          </button>
        ))}
      </nav>

      {activeTab === "console" && (
        <main className="call-layout">
          <section className="panel stack">
            <div className="panel-header">
              <h2>{t.tabs.call}</h2>
              <span className="muted tabular">{formatTimer(elapsedSec)}</span>
            </div>

            <StatePill state={voiceState} label={t.states[voiceState]} />
            <LevelMeter rms={micRms} active={micActive} />

            <p className="muted">
              Multilingual auto-detect: speak or type in English, Hindi, Hinglish, Telugu, or Tamil.
            </p>

            {voiceState === "idle" ? (
              <button type="button" className="btn-primary" onClick={startCall}>
                {t.controls.startCall}
              </button>
            ) : (
              <>
                <button type="button" className="btn-secondary" onClick={toggleMic}>
                  {micActive ? t.controls.mute : t.controls.unmute}
                </button>
                <button type="button" className="btn-secondary" onClick={() => setOtpOpen(true)}>
                  {t.controls.verifyOtp}
                </button>
                <button type="button" className="btn-secondary" onClick={endCall}>
                  {t.controls.endCall}
                </button>
              </>
            )}

            {micError && <div className="error-note">{micError}</div>}
          </section>

          <section className="panel">
            <div className="panel-header">
              <h2>{t.labels.liveTranscript}</h2>
              <div className="controls-row">
                {stillChecking && <span className="muted">{t.controls.stillChecking}</span>}
                {!autoScroll && (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => {
                      setAutoScroll(true);
                      transcriptEndRef.current?.scrollIntoView({ behavior: "smooth" });
                    }}
                  >
                    Jump to latest
                  </button>
                )}
              </div>
            </div>

            <div
              className="transcript-box"
              aria-live="polite"
              onScroll={(e) => {
                const el = e.currentTarget;
                const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
                setAutoScroll(nearBottom);
              }}
            >
              {transcript.length === 0 ? (
                <p className="muted">{t.labels.emptyTranscript}</p>
              ) : (
                transcript.map((line) => (
                  <div key={line.id} className={`msg msg-${line.role}`}>
                    <strong>{line.role.toUpperCase()}:</strong> {line.text}
                    {line.interrupted && (
                      <span className="tag-interrupted">{t.labels.interruptedTag}</span>
                    )}
                  </div>
                ))
              )}
              <div ref={transcriptEndRef} />
            </div>

            {pendingConfirm && (
              <ConfirmationCard
                text={pendingConfirm.text}
                ttlSeconds={pendingConfirm.ttl}
                yesLabel={t.controls.yesProceed}
                noLabel={t.controls.noCancel}
                onConfirm={() => {
                  sendText("yes");
                  setPendingConfirm(null);
                }}
                onCancel={() => {
                  sendText("no");
                  setPendingConfirm(null);
                }}
              />
            )}

            {callEnded && sessionId && (
              <div className="sms-box" style={{ marginBottom: 12 }}>
                <strong>Call Ended</strong>
                <div>Outcome: <code>{workflowState}</code> | Audit Session: <code>{sessionId.slice(0, 8)}</code></div>
              </div>
            )}

            <form className="text-fallback" onSubmit={handleTextSubmit}>
              <input
                type="text"
                value={textInput}
                onChange={(e) => setTextInput(e.target.value)}
                placeholder={t.controls.textPlaceholder}
                disabled={voiceState === "idle"}
              />
              <button type="submit" className="btn-primary" disabled={voiceState === "idle"}>
                {t.controls.send}
              </button>
            </form>
          </section>

          <div className="stack">
            <AgentPresencePanel
              voiceState={voiceState}
              stateLabel={t.states[voiceState]}
              micActive={micActive}
              micRms={micRms}
              authState={authState}
              detectedLang={detectedLang}
              verifiedLabel={t.labels.verified}
              unverifiedLabel={t.labels.unverified}
              onQuickPrompt={(prompt) => sendText(prompt)}
            />

            {simulatedSms && (
              <div className="sms-box">
                <strong>
                  {t.labels.simulatedSms} ({simulatedSms.maskedMobile})
                </strong>
                <div>
                  OTP: <code>{simulatedSms.otp}</code>
                </div>
              </div>
            )}

            {debugMode && lastLatency && (
              <div className="panel">
                <h3>Latency Debug (?debug=1)</h3>
                <div className="muted tabular">
                  STT: {lastLatency.stt_ms} ms | LLM: {lastLatency.llm_ms} ms | TTS 1st:{" "}
                  {lastLatency.tts_first_audio_ms} ms | Total TTFA: {lastLatency.total_ttfa_ms} ms
                </div>
              </div>
            )}
          </div>
        </main>
      )}

      {activeTab === "backoffice" && (
        <main>
          <BackOfficePanel
            sessionId={sessionId}
            workflowState={workflowState}
            authState={authState}
            simulatedSms={simulatedSms}
            toolEvents={toolEvents}
            auditEvents={auditEvents}
            onRefreshAudit={() => refreshAudit()}
          />
        </main>
      )}

      {activeTab === "desk" && (
        <main>
          <AgentDesk handoffs={handoffs} onRefresh={refreshHandoffs} />
        </main>
      )}

      {activeTab === "analytics" && (
        <main>
          <AnalyticsTab
            data={analytics}
            emptyLabel={t.labels.notEnoughData}
            refreshLabel={t.controls.refresh}
            onRefresh={refreshAnalytics}
          />
        </main>
      )}

      {activeTab === "controlplane" && (
        <main>
          <ControlPlanePanel
            packs={packs}
            tenants={tenants}
            agents={agents}
            onRefresh={refreshControlPlane}
          />
        </main>
      )}

      {sessionId && (
        <SecureOtpModal
          sessionId={sessionId}
          open={otpOpen}
          onClose={() => setOtpOpen(false)}
          onOtpIssued={(maskedMobile, otp) => setSimulatedSms({ maskedMobile, otp })}
          onVerified={() => {
            setAuthState("AUTHENTICATED");
            addLine("system", "Verification complete.");
            refreshAudit();
          }}
        />
      )}
    </div>
  );
}
