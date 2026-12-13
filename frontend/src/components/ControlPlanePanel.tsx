import { useState } from "react";
import {
  AgentItem,
  createAgent,
  createTenant,
  PackItem,
  TenantItem,
} from "../api";

interface Props {
  packs: PackItem[];
  tenants: TenantItem[];
  agents: AgentItem[];
  onRefresh: () => void;
}

export function ControlPlanePanel({ packs, tenants, agents, onRefresh }: Props) {
  const [orgName, setOrgName] = useState("");
  const [orgSlug, setOrgSlug] = useState("");
  const [agentName, setAgentName] = useState("");
  const [selectedWs, setSelectedWs] = useState("");
  const [selectedPack, setSelectedPack] = useState("banking");
  const [statusMsg, setStatusMsg] = useState("");

  const allWorkspaces = tenants.flatMap((t) =>
    t.workspaces.map((w) => ({ ...w, orgName: t.name }))
  );

  async function handleCreateTenant(e: React.FormEvent) {
    e.preventDefault();
    if (!orgName.trim() || !orgSlug.trim()) return;
    const res = await createTenant(orgName.trim(), orgSlug.trim());
    if (res.error) {
      setStatusMsg(res.error.message);
      return;
    }
    setOrgName("");
    setOrgSlug("");
    setStatusMsg("Tenant and workspace created.");
    onRefresh();
  }

  async function handleCreateAgent(e: React.FormEvent) {
    e.preventDefault();
    const wsId = selectedWs || allWorkspaces[0]?.workspace_id;
    if (!wsId || !agentName.trim()) return;
    const res = await createAgent(wsId, agentName.trim(), selectedPack);
    if (res.error) {
      setStatusMsg(res.error.message);
      return;
    }
    setAgentName("");
    setStatusMsg("Agent created and published (v1).");
    onRefresh();
  }

  return (
    <div className="stack">
      <section className="panel">
        <div className="panel-header">
          <h2>Installed Vertical Packs ({packs.length})</h2>
          <button type="button" className="btn-secondary" onClick={onRefresh}>
            Refresh
          </button>
        </div>
        {packs.length === 0 ? (
          <p className="muted">No packs registered.</p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>Pack ID</th>
                <th>Name</th>
                <th>Vertical</th>
                <th>Version</th>
                <th>Tools</th>
              </tr>
            </thead>
            <tbody>
              {packs.map((p) => (
                <tr key={p.pack_id}>
                  <td><code>{p.pack_id}</code></td>
                  <td>{p.display_name}</td>
                  <td><span className="class-chip">{p.vertical}</span></td>
                  <td>{p.version}</td>
                  <td>{p.tools.length}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="panel">
        <h2>Tenants & Workspaces ({tenants.length})</h2>
        <form className="controls-row" onSubmit={handleCreateTenant} style={{ marginBottom: 12 }}>
          <input
            type="text"
            placeholder="Organization name"
            value={orgName}
            onChange={(e) => setOrgName(e.target.value)}
          />
          <input
            type="text"
            placeholder="slug (e.g. acme-corp)"
            value={orgSlug}
            onChange={(e) => setOrgSlug(e.target.value)}
          />
          <button type="submit" className="btn-primary">Create Tenant</button>
        </form>
        {tenants.length === 0 ? (
          <p className="muted">No custom tenants yet (using default workspace).</p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>Organization</th>
                <th>Slug</th>
                <th>Region</th>
                <th>Workspaces</th>
              </tr>
            </thead>
            <tbody>
              {tenants.map((t) => (
                <tr key={t.org_id}>
                  <td>{t.name}</td>
                  <td><code>{t.slug}</code></td>
                  <td>{t.region}</td>
                  <td>{t.workspaces.map((w) => w.workspace_id).join(", ")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="panel">
        <h2>Agents ({agents.length})</h2>
        <form className="controls-row" onSubmit={handleCreateAgent} style={{ marginBottom: 12 }}>
          <select
            value={selectedWs || allWorkspaces[0]?.workspace_id || ""}
            onChange={(e) => setSelectedWs(e.target.value)}
          >
            {allWorkspaces.length === 0 ? (
              <option value="">Create a tenant first</option>
            ) : (
              allWorkspaces.map((w) => (
                <option key={w.workspace_id} value={w.workspace_id}>
                  {w.orgName} / {w.name}
                </option>
              ))
            )}
          </select>
          <input
            type="text"
            placeholder="Agent name"
            value={agentName}
            onChange={(e) => setAgentName(e.target.value)}
          />
          <select value={selectedPack} onChange={(e) => setSelectedPack(e.target.value)}>
            {packs.map((p) => (
              <option key={p.pack_id} value={p.pack_id}>
                {p.display_name}
              </option>
            ))}
          </select>
          <button type="submit" className="btn-primary" disabled={allWorkspaces.length === 0}>
            Create Agent
          </button>
        </form>
        {agents.length === 0 ? (
          <p className="muted">No agents created yet.</p>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>Agent ID</th>
                <th>Name</th>
                <th>Workspace</th>
                <th>Pack</th>
              </tr>
            </thead>
            <tbody>
              {agents.map((a) => (
                <tr key={a.agent_id}>
                  <td><code>{a.agent_id}</code></td>
                  <td>{a.name}</td>
                  <td><code>{a.workspace_id}</code></td>
                  <td><span className="class-chip">{a.pack_id}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {statusMsg && <p className="muted" style={{ marginTop: 8 }}>{statusMsg}</p>}
      </section>
    </div>
  );
}
