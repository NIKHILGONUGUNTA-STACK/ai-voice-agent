import { AuditEventItem } from "../api";

export interface ToolEventItem {
  id: number;
  name: string;
  status: string;
  ts: string;
}

interface Props {
  sessionId: string | null;
  workflowState: string;
  authState: string;
  simulatedSms: { maskedMobile: string; otp: string } | null;
  toolEvents: ToolEventItem[];
  auditEvents: AuditEventItem[];
  onRefreshAudit: () => void;
}

export function BackOfficePanel({
  sessionId,
  workflowState,
  authState,
  simulatedSms,
  toolEvents,
  auditEvents,
  onRefreshAudit,
}: Props) {
  return (
    <section className="panel">
      <div className="panel-header">
        <h2>Back-Office &amp; Audit Panel</h2>
        {sessionId && (
          <button type="button" className="btn-secondary" onClick={onRefreshAudit}>
            Refresh Audit
          </button>
        )}
      </div>

      <div className="meta-row">
        <div>
          <span className="label">Auth:</span> <strong>{authState}</strong>
        </div>
        <div>
          <span className="label">Workflow:</span> <strong>{workflowState}</strong>
        </div>
      </div>

      {simulatedSms && (
        <div className="sms-box">
          <strong>SIMULATED SMS ({simulatedSms.maskedMobile})</strong>
          <div>One-Time Passcode: <code>{simulatedSms.otp}</code></div>
        </div>
      )}

      <div className="subpanel">
        <h3>Live Tool Calls</h3>
        {toolEvents.length === 0 ? (
          <p className="muted">No tool calls recorded in this session yet.</p>
        ) : (
          <ul className="plain-list">
            {toolEvents.map((te) => (
              <li key={te.id}>
                <code>{te.name}</code> — <span>{te.status}</span> <span className="muted">({te.ts})</span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="subpanel">
        <h3>Audit Trail</h3>
        {auditEvents.length === 0 ? (
          <p className="muted">Start a call and refresh to view audit events.</p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>Event</th>
                <th>Actor</th>
                <th>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {auditEvents.map((ev) => (
                <tr key={ev.event_id}>
                  <td><code>{ev.event_type}</code></td>
                  <td>{ev.actor}</td>
                  <td>{ev.outcome}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}
