import { HandoffItem } from "../api";

interface Props {
  handoffs: HandoffItem[];
  onRefresh: () => void;
}

export function AgentDesk({ handoffs, onRefresh }: Props) {
  return (
    <section className="panel">
      <div className="panel-header">
        <h2>Agent Desk (Handoff Queue)</h2>
        <button type="button" className="btn-secondary" onClick={onRefresh}>
          Refresh Queue
        </button>
      </div>

      {handoffs.length === 0 ? (
        <p className="muted">No escalations in queue.</p>
      ) : (
        <table className="data-table">
          <thead>
            <tr>
              <th>Ref</th>
              <th>Department</th>
              <th>Auth</th>
              <th>Reason</th>
              <th>Summary</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {handoffs.map((h) => (
              <tr key={h.handoff_id}>
                <td><code>{h.handoff_id}</code></td>
                <td>{h.department}</td>
                <td>{h.auth_state}</td>
                <td>{h.reason}</td>
                <td>{h.summary}</td>
                <td>{h.status}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
