import { useEffect, useState } from "react";

// Scaffold shell: proves the React <-> FastAPI wiring (health, connections,
// guarded query). Canvas workspace, schema drawer, and command bar port
// here next — see MIGRATION.md.
export default function App() {
  const [health, setHealth] = useState(null);
  const [connections, setConnections] = useState([]);
  const [sql, setSql] = useState("SELECT 1 AS one");
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetch("/api/health").then((r) => r.json()).then(setHealth).catch(() => setHealth(null));
    fetch("/api/connections")
      .then((r) => r.json())
      .then((d) => setConnections(d.connections ?? []))
      .catch(() => setConnections([]));
  }, []);

  async function runQuery() {
    setError(null);
    const connection = connections[0]?.name;
    if (!connection) {
      setError("No connection registered yet — POST /connections first.");
      return;
    }
    const resp = await fetch("/api/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ connection, sql }),
    });
    const body = await resp.json();
    if (!resp.ok) {
      setError(body.detail ?? "Query failed");
      setResult(null);
    } else {
      setResult(body);
    }
  }

  return (
    <main style={{ fontFamily: "Inter, system-ui, sans-serif", margin: "2rem" }}>
      <h1>QueryDesk ◈</h1>
      <p>API: {health ? `${health.status} (${health.service})` : "unreachable — start uvicorn on :8000"}</p>
      <p>Connections: {connections.map((c) => `${c.name} (${c.dialect})`).join(", ") || "none"}</p>
      <textarea value={sql} onChange={(e) => setSql(e.target.value)} rows={4} cols={60} />
      <br />
      <button onClick={runQuery}>Run (read-only)</button>
      {error && <p role="alert">{error}</p>}
      {result && (
        <>
          <p>
            {result.preview} of {result.row_count} rows shown
          </p>
          <table>
            <thead>
              <tr>{result.columns.map((c) => <th key={c}>{c}</th>)}</tr>
            </thead>
            <tbody>
              {result.rows.map((row, i) => (
                <tr key={i}>{row.map((cell, j) => <td key={j}>{String(cell ?? "")}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </main>
  );
}
