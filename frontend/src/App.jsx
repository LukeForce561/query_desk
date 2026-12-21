import { useCallback, useEffect, useMemo, useState } from "react";
import "./styles.css";

// QueryDesk canvas workspace (UI slice 2). Sample schema/result render even
// with no backend (preview mode); provider settings talk to the FastAPI
// backend through the /api proxy when it is running. Query execution
// (ask -> SQL -> guard -> chart) lands in slice 3.

const SAMPLE_SCHEMA = [
  { table: "sales_orders", rows: "1,436 rows", columns: [["order_id", "int"], ["customer_id", "int"], ["region", "text"], ["amount", "decimal"], ["ordered_at", "timestamp"]] },
  { table: "customers", rows: "150 rows", columns: [["customer_id", "int"], ["name", "text", "PII"], ["email", "text", "PII"], ["segment", "text"]] },
  { table: "web_events", rows: "315 rows", columns: [["event_id", "int"], ["customer_id", "int"], ["event_type", "text"], ["occurred_at", "timestamp"]] },
];

const SAMPLE_RESULT = [
  { region: "North", orders: 412, revenue: 184230 },
  { region: "South", orders: 356, revenue: 149870 },
  { region: "East", orders: 389, revenue: 171540 },
  { region: "West", orders: 279, revenue: 118960 },
];

// Fallback so the shell is testable as a static preview; the backend
// /providers/presets response replaces this when reachable.
const FALLBACK_PRESETS = [
  { id: "zai", name: "ZAI — GLM Coding Plan", provider_type: "openai_compatible", base_url: "https://api.z.ai/api/coding/paas/v4", default_model: "glm-5.3", suggested_models: ["glm-5.3", "glm-5.3-flash", "glm-4.7"], requires_api_key: true, key_label: "Z.AI Coding Plan API key", notes: "Coding-plan keys only work on this coding endpoint.", docs_url: "https://docs.z.ai/devpack/tool/others" },
  { id: "minimax", name: "MiniMax — M Plan", provider_type: "openai_compatible", base_url: "https://api.minimax.io/v1", default_model: "MiniMax-M4", suggested_models: ["MiniMax-M4", "MiniMax-M4-Highspeed"], requires_api_key: true, key_label: "MiniMax M Plan subscription key", notes: "OpenAI-compatible endpoint.", docs_url: "https://platform.minimax.io/docs/m-plan/other-tools" },
  { id: "custom", name: "Custom OpenAI-compatible", provider_type: "openai_compatible", base_url: "", default_model: "", suggested_models: [], requires_api_key: false, key_label: "API key (if required)", notes: "Any OpenAI-compatible coding plan or gateway.", docs_url: null },
  { id: "ollama", name: "Ollama — local models", provider_type: "ollama", base_url: "http://localhost:11434", default_model: "llama3.2", suggested_models: [], requires_api_key: false, key_label: null, notes: "Runs on your machine; model list is read live when Ollama is up.", docs_url: "https://ollama.com" },
  { id: "anthropic", name: "Anthropic", provider_type: "anthropic", base_url: "https://api.anthropic.com/v1", default_model: "claude-sonnet-4-5", suggested_models: ["claude-sonnet-4-5", "claude-opus-4-5", "claude-haiku-4-5"], requires_api_key: true, key_label: "Anthropic API key", notes: "Native Anthropic Messages provider.", docs_url: "https://docs.anthropic.com" },
];

async function api(path, options) {
  const resp = await fetch(`/api${path}`, { headers: { "Content-Type": "application/json" }, ...options });
  const body = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(body.detail ?? `Request failed (${resp.status})`);
  return body;
}

export default function App() {
  const [health, setHealth] = useState(null);
  const [presets, setPresets] = useState(FALLBACK_PRESETS);
  const [saved, setSaved] = useState([]);
  const [presetId, setPresetId] = useState("zai");
  const [form, setForm] = useState({ name: "", base_url: "", model: "", api_key: "" });
  const [ollama, setOllama] = useState(null);
  const [msg, setMsg] = useState(null);
  const [ask, setAsk] = useState("");

  const preset = useMemo(() => presets.find((p) => p.id === presetId) ?? presets[0], [presets, presetId]);
  const maxRevenue = Math.max(...SAMPLE_RESULT.map((r) => r.revenue));

  const refreshSaved = useCallback(() => {
    api("/providers/models").then((d) => setSaved(d.models ?? [])).catch(() => setSaved([]));
  }, []);

  useEffect(() => {
    api("/health").then(setHealth).catch(() => setHealth(false));
    api("/providers/presets").then((d) => d.presets?.length && setPresets(d.presets)).catch(() => {});
    refreshSaved();
  }, [refreshSaved]);

  useEffect(() => {
    if (!preset) return;
    setForm((f) => ({ ...f, base_url: preset.base_url, model: preset.default_model, api_key: "" }));
    setOllama(null);
  }, [presetId]); // eslint-disable-line react-hooks/exhaustive-deps

  async function checkOllama() {
    setMsg(null);
    try {
      const d = await api(`/providers/ollama/models?base_url=${encodeURIComponent(form.base_url || "http://localhost:11434")}`);
      setOllama(d);
      if (d.online && d.models.length) setForm((f) => ({ ...f, model: d.models[0] }));
    } catch (e) {
      setOllama({ online: false, models: [], error: e.message });
    }
  }

  async function saveModel(makeActive) {
    setMsg(null);
    try {
      await api("/providers/models", {
        method: "POST",
        body: JSON.stringify({ name: form.name || preset.name, preset_id: preset.id, base_url: form.base_url, model: form.model, api_key: form.api_key || null, is_active: makeActive }),
      });
      setForm((f) => ({ ...f, api_key: "" }));
      setMsg({ ok: true, text: "Saved. Key stored in your OS keyring — it is never shown again." });
      refreshSaved();
    } catch (e) {
      setMsg({ ok: false, text: health === false ? "Backend offline — start uvicorn on :8000 to save. Preview only right now." : e.message });
    }
  }

  async function act(path, method) {
    try { await api(path, { method }); refreshSaved(); }
    catch (e) { setMsg({ ok: false, text: e.message }); }
  }

  return (
    <div className="shell">
      <aside className="drawer">
        <div className="brand"><span className="mark">◈</span> QueryDesk</div>
        <p className="tagline">Local-first agentic BI. Chat with your databases, layered SQL safety.</p>
        <div className="status">
          <span className={`dot ${health ? "on" : health === false ? "off" : ""}`} />
          {health ? `Backend connected (${health.service})` : health === false ? "Backend offline — preview with sample data" : "Checking backend…"}
        </div>
        <h2>Schema · sample data</h2>
        {SAMPLE_SCHEMA.map((t) => (
          <div className="table-card" key={t.table}>
            <b>{t.table}</b><span>{t.rows}</span>
            <ul className="cols">
              {t.columns.map(([name, type, pii]) => (
                <li key={name}><span>{name}{pii && <span className="pii">PII</span>}</span><em>{type}</em></li>
              ))}
            </ul>
          </div>
        ))}
        <h2>Saved models</h2>
        {saved.length === 0 && <p className="note">None yet — add your coding plan or a local model.</p>}
        {saved.map((m) => (
          <div className="saved-row" key={m.id}>
            <div className="grow"><b>{m.name}</b><small>{m.model} · {m.has_api_key ? "key in keyring" : "no key"}</small></div>
            {m.is_active && <span className="active-badge">active</span>}
          </div>
        ))}
      </aside>

      <main className="canvas">
        <h1>Ask your data</h1>
        <p className="sub">Canvas workspace preview — sample result below. Live ask → SQL → guard → chart lands next slice.</p>

        <section className="card">
          <h3>Revenue by region</h3>
          <p className="hint">Sample result · sales_orders</p>
          <div className="sql">{"SELECT region, COUNT(*) AS orders, SUM(amount) AS revenue\nFROM sales_orders GROUP BY region ORDER BY revenue DESC"}</div>
          <span className="guard">✓ SQL guard: read-only, row limit enforced</span>
          <div className="bars">
            {SAMPLE_RESULT.map((r) => (
              <div className="bar-wrap" key={r.region}>
                <b>${(r.revenue / 1000).toFixed(0)}k</b>
                <div className="bar" style={{ height: `${(r.revenue / maxRevenue) * 72}%` }} />
                <label>{r.region}</label>
              </div>
            ))}
          </div>
          <table>
            <thead><tr><th>Region</th><th className="num">Orders</th><th className="num">Revenue</th></tr></thead>
            <tbody>
              {SAMPLE_RESULT.map((r) => (
                <tr key={r.region}><td>{r.region}</td><td className="num">{r.orders}</td><td className="num">${r.revenue.toLocaleString()}</td></tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="card" id="providers">
          <h3>Model provider</h3>
          <p className="hint">Bring any coding plan — ZAI, MiniMax, a custom OpenAI-compatible endpoint, Anthropic, or local Ollama models. Keys go to your OS keyring via the backend and are never displayed.</p>
          <div className="presets">
            {presets.map((p) => (
              <button key={p.id} className={`preset ${p.id === presetId ? "selected" : ""}`} onClick={() => setPresetId(p.id)}>
                <b>{p.name}</b><span>{p.base_url || "your base URL"}</span>
              </button>
            ))}
          </div>
          <div className="form">
            <div className="field">
              <label>Display name</label>
              <input value={form.name} placeholder={preset?.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </div>
            <div className="field">
              <label>Model</label>
              {preset?.id === "ollama" && ollama?.models?.length ? (
                <select value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })}>
                  {ollama.models.map((m) => <option key={m}>{m}</option>)}
                </select>
              ) : (
                <>
                  <input value={form.model} list="suggested-models" placeholder="model id" onChange={(e) => setForm({ ...form, model: e.target.value })} />
                  <datalist id="suggested-models">{(preset?.suggested_models ?? []).map((m) => <option key={m} value={m} />)}</datalist>
                </>
              )}
            </div>
            <div className="field wide">
              <label>Base URL</label>
              <input value={form.base_url} placeholder="https://your-plan.example/v1" onChange={(e) => setForm({ ...form, base_url: e.target.value })} />
            </div>
            {preset?.id !== "ollama" && (
              <div className="field wide">
                <label>{preset?.key_label ?? "API key"}</label>
                <input type="password" autoComplete="off" value={form.api_key} placeholder="Paste key — stored in OS keyring, never shown" onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
              </div>
            )}
          </div>
          <p className="note">{preset?.notes} {preset?.docs_url && <a href={preset.docs_url} target="_blank" rel="noreferrer">Official docs</a>}</p>
          {preset?.id === "ollama" && (
            <p className="note">
              <button className="btn ghost small" onClick={checkOllama}>Check local Ollama</button>{" "}
              {ollama && (ollama.online ? `Online — ${ollama.models.length} model(s) installed.` : "Not reachable yet. Start Ollama locally, then check again.")}
            </p>
          )}
          <div style={{ display: "flex", gap: 10, marginTop: 14, flexWrap: "wrap" }}>
            <button className="btn" onClick={() => saveModel(true)}>Save &amp; make active</button>
            <button className="btn ghost" onClick={() => saveModel(false)}>Save</button>
          </div>
          {msg && <p className={`msg ${msg.ok ? "ok" : "err"}`}>{msg.text}</p>}
          {saved.length > 0 && (
            <div className="saved">
              {saved.map((m) => (
                <div className="saved-row" key={m.id}>
                  <div className="grow"><b>{m.name}</b><small>{m.model} · {m.base_url || m.provider_type} · {m.has_api_key ? "key in keyring" : "no key"}</small></div>
                  {m.is_active ? <span className="active-badge">active</span>
                    : <button className="btn ghost small" onClick={() => act(`/providers/models/${m.id}/activate`, "POST")}>Activate</button>}
                  <button className="btn danger small" onClick={() => act(`/providers/models/${m.id}`, "DELETE")}>Delete</button>
                </div>
              ))}
            </div>
          )}
        </section>
      </main>

      <div className="command-bar">
        <span aria-hidden="true" style={{ color: "var(--accent)", fontWeight: 700 }}>◈</span>
        <input value={ask} onChange={(e) => setAsk(e.target.value)} placeholder="Ask about your data… (live querying lands in slice 3)" aria-label="Ask about your data" />
        <button className="btn" onClick={() => setMsg({ ok: true, text: "Preview shell — save a provider above; live ask → SQL arrives next slice." })}>Ask</button>
      </div>
    </div>
  );
}
