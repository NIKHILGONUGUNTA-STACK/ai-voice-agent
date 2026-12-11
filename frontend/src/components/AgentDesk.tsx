import { useState } from "react";
import { HandoffItem, updateHandoffStatus } from "../api";

interface Props {
  handoffs: HandoffItem[];
  onRefresh: () => void;
}

export function AgentDesk({ handoffs, onRefresh }: Props) {
  const [filter, setFilter] = useState<"OPEN" | "ACCEPTED" | "RESOLVED">("OPEN");

  const sorted = [...handoffs]
    .filter((h) => h.status === filter)
    .sort((a, b) => {
      const aPri = a.department.toLowerCase().includes("fraud") ? 0 : 1;
      const bPri = b.department.toLowerCase().includes("fraud") ? 0 : 1;
      return aPri - bPri;
    });

  async function handleAction(id: string, status: "ACCEPTED" | "RESOLVED") {
    await updateHandoffStatus(id, status);
    onRefresh();
  }

  return (
    <section className="panel">
      <div className="panel-header">
        <h2>Agent Desk (Handoff Queue)</h2>
        <div className="controls-row">
          {(["OPEN", "ACCEPTED", "RESOLVED"] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              className={filter === tab ? "btn-primary" : "btn-secondary"}
              onClick={() => setFilter(tab)}
            >
              {tab}
            </button>
          ))}
          <button type="button" className="btn-secondary" onClick={onRefresh}>
            Refresh
          </button>
        </div>
      </div>

      {sorted.length === 0 ? (
        <p className="muted">No escalations in {filter} queue.</p>
      ) : (
        <table className="data-table">
          <thead>
            <tr>
              <th>Ref</th>
              <th>Department</th>
              <th>Auth</th>
              <th>Reason</th>
              <th>Summary</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((h) => (
              <tr key={h.handoff_id}>
                <td><code>{h.handoff_id}</code></td>
                <td>{h.department}</td>
                <td>{h.auth_state}</td>
                <td>{h.reason}</td>
                <td>{h.summary}</td>
                <td className="controls-row">
                  {h.status === "OPEN" && (
                    <button
                      type="button"
                      className="btn-primary"
                      onClick={() => handleAction(h.handoff_id, "ACCEPTED")}
                    >
                      Accept
                    </button>
                  )}
                  {h.status !== "RESOLVED" && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => handleAction(h.handoff_id, "RESOLVED")}
                    >
                      Resolve
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
