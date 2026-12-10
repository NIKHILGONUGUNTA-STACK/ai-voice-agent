import { useEffect, useRef, useState } from "react";
import {
  AuditEventItem,
  createSession,
  fetchHandoffs,
  fetchSessionAudit,
  HandoffItem,
} from "./api";
import { AgentDesk } from "./components/AgentDesk";
import { BackOfficePanel, ToolEventItem } from "./components/BackOfficePanel";
import { SecureOtpModal } from "./components/SecureOtpModal";
import { appConfig, buildWsUrl } from "./config";

type AgentState = "idle" | "listening" | "thinking" | "speaking";

interface TranscriptLine {
  id: number;
  role: "caller" | "agent" | "system";
  text: string;
}

export function App() {
  const [activeTab, setActiveTab] = useState<"console" | "desk">("console");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [language, setLanguage] = useState<"en" | "hi" | "hinglish">("hinglish");
  const [agentState, setAgentState] = useState<AgentState>("idle");
  const [workflowState, setWorkflowState] = useState("IDLE");
  const [authState, setAuthState] = useState("UNAUTHENTICATED");
  const [micActive, setMicActive] = useState(false);
  const [textInput, setTextInput] = useState("");
  const [transcript, setTranscript] = useState<TranscriptLine[]>([]);
  const [toolEvents, setToolEvents] = useState<ToolEventItem[]>([]);
  const [auditEvents, setAuditEvents] = useState<AuditEventItem[]>([]);
  const [handoffs, setHandoffs] = useState<HandoffItem[]>([]);
  const [otpOpen, setOtpOpen] = useState(false);
  const [simulatedSms, setSimulatedSms] = useState<{ maskedMobile: string; otp: string } | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const currentTurnIdRef = useRef<number>(0);
  const playStartMsRef = useRef<number>(0);
  const nextPlayTimeRef = useRef<number>(0);
  const ttsSampleRateRef = useRef<number>(appConfig.audioSampleRate);
  const lineSeqRef = useRef<number>(1);
  const toolSeqRef = useRef<number>(1);

  function addLine(role: TranscriptLine["role"], text: string) {
    setTranscript((prev) => [...prev, { id: lineSeqRef.current++, role, text }]);
  }

  async function refreshAudit(sid = sessionId) {
    if (!sid) return;
    const res = await fetchSessionAudit(sid);
    if (res.data) {
      setAuditEvents(res.data.events);
    }
  }

  async function refreshHandoffs() {
    const res = await fetchHandoffs();
    if (res.data) {
      setHandoffs(res.data);
    }
  }

  useEffect(() => {
    refreshHandoffs();
  }, []);

  function playPcm16Chunk(buffer: ArrayBuffer) {
    if (!audioCtxRef.current) {
      audioCtxRef.current = new AudioContext({ sampleRate: ttsSampleRateRef.current });
    }
    const ctx = audioCtxRef.current;
    const int16 = new Int16Array(buffer);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
      float32[i] = int16[i] / 0x8000;
    }
    const audioBuf = ctx.createBuffer(1, float32.length, ttsSampleRateRef.current);
    audioBuf.copyToChannel(float32, 0);
    const src = ctx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(ctx.destination);
    const now = ctx.currentTime;
    const startAt = Math.max(now, nextPlayTimeRef.current);
    src.start(startAt);
    nextPlayTimeRef.current = startAt + audioBuf.duration;
  }

  async function startCall() {
    const res = await createSession(language);
    if (!res.data) return;
    const { session_id, ws_url } = res.data;
    setSessionId(session_id);
    setTranscript([]);
    setToolEvents([]);
    setAuditEvents([]);
    setWorkflowState("IDLE");
    setAuthState("UNAUTHENTICATED");
    setSimulatedSms(null);

    const ws = new WebSocket(buildWsUrl(ws_url));
    ws.binaryType = "arraybuffer";
    wsRef.current = ws;

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "session.start", lang_pref: language }));
      setAgentState("listening");
    };

    ws.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        playPcm16Chunk(ev.data);
        return;
      }
      const msg = JSON.parse(String(ev.data));
      if (msg.type === "session.ready") {
        addLine("system", msg.disclosure);
      } else if (msg.type === "transcript.final") {
        addLine("caller", msg.text);
        setAgentState("thinking");
      } else if (msg.type === "agent.text") {
        currentTurnIdRef.current = msg.turn_id;
        addLine("agent", msg.text);
      } else if (msg.type === "tts.start") {
        ttsSampleRateRef.current = msg.sample_rate || appConfig.audioSampleRate;
        playStartMsRef.current = performance.now();
        nextPlayTimeRef.current = 0;
        setAgentState("speaking");
      } else if (msg.type === "tts.end") {
        setAgentState("listening");
        refreshAudit(session_id);
      } else if (msg.type === "state.update") {
        setWorkflowState(msg.workflow_state);
        setAuthState(msg.auth_state);
      } else if (msg.type === "tool.event") {
        setToolEvents((prev) => [
          ...prev,
          {
            id: toolSeqRef.current++,
            name: msg.name,
            status: msg.status,
            ts: new Date().toLocaleTimeString(),
          },
        ]);
      } else if (msg.type === "secure_input.request") {
        setOtpOpen(true);
      } else if (msg.type === "handoff.created") {
        addLine("system", `Transferred to ${msg.department} (Ref: ${msg.ref})`);
        refreshHandoffs();
      }
    };

    ws.onclose = () => {
      stopMic();
      setAgentState("idle");
    };
  }

  function endCall() {
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "session.end" }));
      wsRef.current.close();
    }
    stopMic();
    setAgentState("idle");
    refreshAudit();
  }

  async function toggleMic() {
    if (micActive) {
      stopMic();
      return;
    }
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;

    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    streamRef.current = stream;
    const ctx = new AudioContext();
    audioCtxRef.current = ctx;
    await ctx.audioWorklet.addModule("/pcm-processor.js");

    const source = ctx.createMediaStreamSource(stream);
    const worklet = new AudioWorkletNode(ctx, "pcm-capture-processor", {
      processorOptions: { targetSampleRate: appConfig.audioSampleRate },
    });

    worklet.port.onmessage = (e) => {
      const { pcm16, rms } = e.data as { pcm16: ArrayBuffer; rms: number };
      if (agentState === "speaking" && rms >= appConfig.bargeInThreshold) {
        const playedMs = Math.round(performance.now() - playStartMsRef.current);
        wsRef.current?.send(
          JSON.stringify({
            type: "barge_in",
            turn_id: currentTurnIdRef.current,
            played_ms: playedMs,
          })
        );
        setAgentState("listening");
      }
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(pcm16);
      }
    };

    source.connect(worklet);
    setMicActive(true);
  }

  function stopMic() {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    setMicActive(false);
  }

  function sendTextFallback(e: React.FormEvent) {
    e.preventDefault();
    if (!textInput.trim() || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    wsRef.current.send(JSON.stringify({ type: "text.input", text: textInput.trim() }));
    setTextInput("");
  }

  return (
    <div className="app-shell">
      <div className="sim-banner" role="banner">
        SIMULATED INTEGRATION — Synthetic data only. No real core banking or live SMS is used.
      </div>

      <header className="top-bar">
        <h1>Voice Agent</h1>
        <nav className="nav-tabs">
          <button
            type="button"
            className={activeTab === "console" ? "btn-primary" : "btn-secondary"}
            onClick={() => setActiveTab("console")}
          >
            Call Console
          </button>
          <button
            type="button"
            className={activeTab === "desk" ? "btn-primary" : "btn-secondary"}
            onClick={() => {
              setActiveTab("desk");
              refreshHandoffs();
            }}
          >
            Agent Desk ({handoffs.length})
          </button>
        </nav>
      </header>

      {activeTab === "console" ? (
        <main className="grid-two">
          <section className="panel">
            <div className="panel-header">
              <h2>Call Console</h2>
              <span className="state-badge">{agentState.toUpperCase()}</span>
            </div>

            <div className="controls-row">
              <select
                aria-label="Language"
                value={language}
                onChange={(e) => setLanguage(e.target.value as "en" | "hi" | "hinglish")}
                disabled={sessionId !== null && agentState !== "idle"}
              >
                <option value="en">English</option>
                <option value="hi">Hindi</option>
                <option value="hinglish">Hinglish</option>
              </select>

              {agentState === "idle" ? (
                <button type="button" className="btn-primary" onClick={startCall}>
                  Start Call
                </button>
              ) : (
                <>
                  <button type="button" className="btn-secondary" onClick={toggleMic}>
                    {micActive ? "Mute Mic" : "Enable Mic"}
                  </button>
                  <button type="button" className="btn-secondary" onClick={() => setOtpOpen(true)}>
                    Verify OTP
                  </button>
                  <button type="button" className="btn-secondary" onClick={endCall}>
                    End Call
                  </button>
                </>
              )}
            </div>

            <div className="transcript-box" aria-live="polite">
              {transcript.length === 0 ? (
                <p className="muted">Click Start Call to begin.</p>
              ) : (
                transcript.map((line) => (
                  <div key={line.id} className={`msg msg-${line.role}`}>
                    <strong>{line.role.toUpperCase()}:</strong> {line.text}
                  </div>
                ))
              )}
            </div>

            <form className="text-fallback" onSubmit={sendTextFallback}>
              <input
                type="text"
                value={textInput}
                onChange={(e) => setTextInput(e.target.value)}
                placeholder="Type a message (text-mode fallback)..."
                disabled={agentState === "idle"}
              />
              <button type="submit" className="btn-primary" disabled={agentState === "idle"}>
                Send
              </button>
            </form>
          </section>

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
      ) : (
        <main>
          <AgentDesk handoffs={handoffs} onRefresh={refreshHandoffs} />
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
            addLine("system", "Verification complete. You may now continue.");
            refreshAudit();
          }}
        />
      )}
    </div>
  );
}
