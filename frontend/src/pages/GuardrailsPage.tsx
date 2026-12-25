import { useEffect, useState } from "react";
import { Eraser, Plus, ShieldCheck } from "lucide-react";
import { GatewayConfig, GuardrailPolicy, gatewayApi } from "../api/client";

export function GuardrailsPage({ config }: { config: GatewayConfig }) {
  const [policies, setPolicies] = useState<GuardrailPolicy[]>([]);
  const [name, setName] = useState("");
  const [secretsMode, setSecretsMode] = useState("REDACT");
  const [piiMode, setPiiMode] = useState("REDACT");
  const [injectionMode, setInjectionMode] = useState("BLOCK");
  const [rehydrate, setRehydrate] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = async () => {
    if (!config.apiKey) return;
    try {
      setPolicies(await gatewayApi.listGuardrailPolicies(config));
    } catch {
      // ignore when unconfigured
    }
  };

  useEffect(() => {
    void load();
  }, [config.baseUrl, config.apiKey]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    await gatewayApi.createGuardrailPolicy(config, {
      name: name.trim(),
      secrets_mode: secretsMode,
      pii_mode: piiMode,
      injection_mode: injectionMode,
      rehydrate_pii: rehydrate,
    });
    setName("");
    setNotice("Guardrail policy created.");
    await load();
  };

  const handleFlushCache = async () => {
    const res = await gatewayApi.invalidateCache(config);
    setNotice(
      `Cache invalidated: ${res.exact_deleted} Redis exact entries, ${res.semantic_deleted} semantic entries deleted.`
    );
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-white">Guardrails & Cache Controls</h1>
          <p className="text-sm text-slate-400">
            Configure secrets scanning, Presidio/Regex PII vaulting, prompt-injection policies, and
            org cache flushes
          </p>
        </div>
        <button
          onClick={() => void handleFlushCache()}
          className="flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3.5 py-2 text-xs font-medium text-amber-200 hover:bg-amber-500/20"
        >
          <Eraser className="h-4 w-4" />
          Invalidate Org Cache
        </button>
      </div>

      {notice && (
        <div className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-3 text-sm text-emerald-200">
          {notice}
        </div>
      )}

      <form
        onSubmit={(e) => void handleCreate(e)}
        className="grid grid-cols-1 gap-3 rounded-xl border border-slate-800 bg-surface-900 p-5 md:grid-cols-6"
      >
        <input
          placeholder="Policy Name (e.g. strict-pci)"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white md:col-span-2"
          required
        />
        <select
          value={secretsMode}
          onChange={(e) => setSecretsMode(e.target.value)}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-xs text-white"
        >
          <option value="REDACT">Secrets: REDACT</option>
          <option value="BLOCK">Secrets: BLOCK</option>
          <option value="LOG_ONLY">Secrets: LOG_ONLY</option>
          <option value="OFF">Secrets: OFF</option>
        </select>
        <select
          value={piiMode}
          onChange={(e) => setPiiMode(e.target.value)}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-xs text-white"
        >
          <option value="REDACT">PII: REDACT</option>
          <option value="BLOCK">PII: BLOCK</option>
          <option value="LOG_ONLY">PII: LOG_ONLY</option>
          <option value="OFF">PII: OFF</option>
        </select>
        <select
          value={injectionMode}
          onChange={(e) => setInjectionMode(e.target.value)}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-xs text-white"
        >
          <option value="BLOCK">Injection: BLOCK</option>
          <option value="LOG_ONLY">Injection: LOG_ONLY</option>
          <option value="OFF">Injection: OFF</option>
        </select>
        <button
          type="submit"
          className="flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500"
        >
          <Plus className="h-4 w-4" />
          Save Policy
        </button>
        <label className="flex items-center gap-2 text-xs text-slate-300 md:col-span-6">
          <input
            type="checkbox"
            checked={rehydrate}
            onChange={(e) => setRehydrate(e.target.checked)}
            className="rounded accent-indigo-500"
          />
          Rehydrate PII vault placeholders (&lt;EMAIL_1&gt;) on response egress
        </label>
      </form>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {policies.map((p) => (
          <div key={p.id} className="rounded-xl border border-slate-800 bg-surface-900 p-4">
            <div className="flex items-center gap-2 font-medium text-white">
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
              {p.name}
            </div>
            <div className="mt-3 flex flex-wrap gap-2 text-xs">
              <span className="rounded bg-surface-800 px-2 py-1 font-mono text-slate-200">
                Secrets: {p.secrets_mode}
              </span>
              <span className="rounded bg-surface-800 px-2 py-1 font-mono text-slate-200">
                PII: {p.pii_mode}
              </span>
              <span className="rounded bg-surface-800 px-2 py-1 font-mono text-slate-200">
                Injection: {p.injection_mode}
              </span>
              <span className="rounded bg-surface-800 px-2 py-1 font-mono text-slate-200">
                Rehydrate: {p.rehydrate_pii ? "ON" : "OFF"}
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
