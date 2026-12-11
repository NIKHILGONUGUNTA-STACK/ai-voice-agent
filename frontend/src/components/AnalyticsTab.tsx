import { AnalyticsSummary } from "../api";

interface Props {
  data: AnalyticsSummary | null;
  emptyLabel: string;
  refreshLabel: string;
  onRefresh: () => void;
}

export function AnalyticsTab({ data, emptyLabel, refreshLabel, onRefresh }: Props) {
  return (
    <section className="panel">
      <div className="panel-header">
        <h2>Analytics</h2>
        <button type="button" className="btn-secondary" onClick={onRefresh}>
          {refreshLabel}
        </button>
      </div>

      {!data || data.total_sessions === 0 ? (
        <p className="muted">{emptyLabel}</p>
      ) : (
        <>
          <div className="kpi-grid">
            <div className="kpi-tile">
              <span className="muted">Total Calls</span>
              <strong className="tabular">{data.total_sessions}</strong>
            </div>
            <div className="kpi-tile">
              <span className="muted">Escalations</span>
              <strong className="tabular">{data.total_handoffs}</strong>
            </div>
            <div className="kpi-tile">
              <span className="muted">Interrupted Turns</span>
              <strong className="tabular">{data.interrupted_turns}</strong>
            </div>
            <div className="kpi-tile">
              <span className="muted">Auth Failures</span>
              <strong className="tabular">{data.auth_failures}</strong>
            </div>
            <div className="kpi-tile">
              <span className="muted">Guard Blocks</span>
              <strong className="tabular">{data.guard_blocks}</strong>
            </div>
          </div>

          <div className="grid-two" style={{ marginTop: 16 }}>
            <div>
              <h3>Escalations by Department</h3>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Department</th>
                    <th>Count</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(data.handoffs_by_department).map(([dept, count]) => (
                    <tr key={dept}>
                      <td>{dept}</td>
                      <td className="tabular">{count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <div>
              <h3>Calls by Language</h3>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Language</th>
                    <th>Count</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(data.sessions_by_language).map(([lang, count]) => (
                    <tr key={lang}>
                      <td>{lang}</td>
                      <td className="tabular">{count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
