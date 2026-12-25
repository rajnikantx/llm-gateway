import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { AuditLogItem, GatewayConfig, KeySummary, gatewayApi } from "../api/client";

export function LogsPage({ config }: { config: GatewayConfig }) {
  const [logs, setLogs] = useState<AuditLogItem[]>([]);
  const [keys, setKeys] = useState<KeySummary[]>([]);
  const [keyFilter, setKeyFilter] = useState("");
  const [cacheFilter, setCacheFilter] = useState("");
  const [guardFilter, setGuardFilter] = useState("");
  const [providerFilter, setProviderFilter] = useState("");

  useEffect(() => {
    if (!config.apiKey) return;
    gatewayApi
      .listKeys(config)
      .then(setKeys)
      .catch(() => setKeys([]));
  }, [config.baseUrl, config.apiKey]);

  const load = async () => {
    if (!config.apiKey) return;
    try {
      setLogs(
        await gatewayApi.listLogs(config, {
          api_key_id: keyFilter || undefined,
          cache_status: cacheFilter || undefined,
          guardrail_action: guardFilter || undefined,
          provider: providerFilter || undefined,
          limit: 100,
        })
      );
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    void load();
  }, [config.baseUrl, config.apiKey, keyFilter, cacheFilter, guardFilter, providerFilter]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-white">Audit &amp; Cost Logs</h1>
          <p className="text-sm text-slate-400">
            Redacted per-request audit trail attributed by Virtual Key / Developer
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={keyFilter}
            onChange={(e) => setKeyFilter(e.target.value)}
            className="rounded-lg border border-slate-700 bg-surface-900 px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value="">All Virtual Keys</option>
            {keys.map((k) => (
              <option key={k.id} value={k.id}>
                {k.name} ({k.key_prefix}…)
              </option>
            ))}
          </select>
          <select
            value={cacheFilter}
            onChange={(e) => setCacheFilter(e.target.value)}
            className="rounded-lg border border-slate-700 bg-surface-900 px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value="">All Cache</option>
            <option value="HIT_EXACT">HIT_EXACT</option>
            <option value="HIT_SEMANTIC">HIT_SEMANTIC</option>
            <option value="MISS">MISS</option>
            <option value="BYPASS">BYPASS</option>
          </select>
          <select
            value={guardFilter}
            onChange={(e) => setGuardFilter(e.target.value)}
            className="rounded-lg border border-slate-700 bg-surface-900 px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value="">All Guardrails</option>
            <option value="BLOCKED">BLOCKED</option>
            <option value="REDACTED">REDACTED</option>
          </select>
          <select
            value={providerFilter}
            onChange={(e) => setProviderFilter(e.target.value)}
            className="rounded-lg border border-slate-700 bg-surface-900 px-2.5 py-1.5 text-xs text-slate-200"
          >
            <option value="">All Providers</option>
            <option value="openai">openai</option>
            <option value="anthropic">anthropic</option>
            <option value="gemini">gemini</option>
            <option value="groq">groq</option>
            <option value="local">local</option>
          </select>
          <button
            onClick={() => void load()}
            className="flex items-center gap-1 rounded-lg bg-surface-800 px-3 py-1.5 text-xs text-slate-200 hover:bg-surface-700"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </button>
        </div>
      </div>

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-surface-900">
        <table className="w-full text-left text-xs">
          <thead className="border-b border-slate-800 uppercase text-slate-400">
            <tr>
              <th className="px-4 py-3">Time</th>
              <th className="px-4 py-3">Virtual Key / Dev</th>
              <th className="px-4 py-3">Provider / Model</th>
              <th className="px-4 py-3">Status</th>
              <th className="px-4 py-3">Cache</th>
              <th className="px-4 py-3">Guardrail</th>
              <th className="px-4 py-3">Latency</th>
              <th className="px-4 py-3 text-right">Cost / Saved</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60">
            {logs.map((row) => (
              <tr key={row.id} className="text-slate-200">
                <td className="px-4 py-2.5 font-mono text-slate-400">
                  {new Date(row.created_at).toLocaleTimeString()}
                </td>
                <td className="px-4 py-2.5">
                  <div className="font-medium text-white">
                    {row.api_key_name || "Unknown Key"}
                  </div>
                  <div className="font-mono text-[10px] text-slate-400">
                    {row.api_key_prefix ? `${row.api_key_prefix}…` : row.api_key_id.slice(0, 8)}
                  </div>
                </td>
                <td className="px-4 py-2.5">
                  <div className="font-mono text-indigo-300">
                    {row.resolved_provider || "gateway"}/{row.resolved_model || row.requested_model}
                  </div>
                  {row.redacted_prompt && (
                    <div className="max-w-xs truncate text-[11px] text-slate-500">
                      {row.redacted_prompt}
                    </div>
                  )}
                </td>
                <td className="px-4 py-2.5 font-mono">
                  <span
                    className={
                      row.status_code < 400
                        ? "text-emerald-300"
                        : row.status_code < 500
                        ? "text-amber-300"
                        : "text-rose-300"
                    }
                  >
                    {row.status_code}
                  </span>
                </td>
                <td className="px-4 py-2.5 font-mono">{row.cache_status}</td>
                <td className="px-4 py-2.5 font-mono text-rose-300">
                  {row.guardrail_action || "—"}
                </td>
                <td className="px-4 py-2.5 font-mono">{row.latency_ms} ms</td>
                <td className="px-4 py-2.5 text-right font-mono">
                  ${Number(row.cost_usd).toFixed(6)}
                  {Number(row.saved_cost_usd) > 0 && (
                    <span className="ml-1 text-emerald-400">
                      (-${Number(row.saved_cost_usd).toFixed(6)})
                    </span>
                  )}
                </td>
              </tr>
            ))}
            {logs.length === 0 && (
              <tr>
                <td colSpan={8} className="py-8 text-center text-slate-500">
                  No audit log entries match the current filters.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
