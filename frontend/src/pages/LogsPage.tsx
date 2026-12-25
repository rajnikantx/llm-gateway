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
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-zinc-100">Audit Logs</h1>
          <p className="text-xs text-zinc-400">
            Redacted per-request audit trail attributed by virtual key
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={keyFilter}
            onChange={(e) => setKeyFilter(e.target.value)}
            className="rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1.5 text-xs text-zinc-200 focus:border-zinc-500 focus:outline-none"
          >
            <option value="">All keys</option>
            {keys.map((k) => (
              <option key={k.id} value={k.id}>
                {k.name} ({k.key_prefix}…)
              </option>
            ))}
          </select>
          <select
            value={cacheFilter}
            onChange={(e) => setCacheFilter(e.target.value)}
            className="rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1.5 font-mono text-xs text-zinc-200 focus:border-zinc-500 focus:outline-none"
          >
            <option value="">All cache</option>
            <option value="HIT_EXACT">HIT_EXACT</option>
            <option value="HIT_SEMANTIC">HIT_SEMANTIC</option>
            <option value="MISS">MISS</option>
            <option value="BYPASS">BYPASS</option>
          </select>
          <select
            value={guardFilter}
            onChange={(e) => setGuardFilter(e.target.value)}
            className="rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1.5 font-mono text-xs text-zinc-200 focus:border-zinc-500 focus:outline-none"
          >
            <option value="">All guardrails</option>
            <option value="BLOCKED">BLOCKED</option>
            <option value="REDACTED">REDACTED</option>
          </select>
          <select
            value={providerFilter}
            onChange={(e) => setProviderFilter(e.target.value)}
            className="rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1.5 font-mono text-xs text-zinc-200 focus:border-zinc-500 focus:outline-none"
          >
            <option value="">All providers</option>
            <option value="openai">openai</option>
            <option value="anthropic">anthropic</option>
            <option value="gemini">gemini</option>
            <option value="groq">groq</option>
            <option value="local">local</option>
          </select>
          <button
            onClick={() => void load()}
            className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1.5 text-xs font-medium text-zinc-300 transition hover:bg-zinc-800 hover:text-white"
          >
            <RefreshCw className="h-3.5 w-3.5 text-zinc-400" />
            Refresh
          </button>
        </div>
      </div>

      <div className="overflow-hidden rounded-lg border border-zinc-800 bg-surface-900">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800/80 bg-surface-950/60 text-[11px] uppercase tracking-wider text-zinc-500">
              <tr>
                <th className="px-4 py-2.5 font-medium">Time</th>
                <th className="px-4 py-2.5 font-medium">Virtual Key</th>
                <th className="px-4 py-2.5 font-medium">Target</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 font-medium">Cache</th>
                <th className="px-4 py-2.5 font-medium">Guardrail</th>
                <th className="px-4 py-2.5 font-medium">Latency</th>
                <th className="px-4 py-2.5 text-right font-medium">Cost / Saved</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60 tabular-nums">
              {logs.map((row) => (
                <tr key={row.id} className="text-zinc-200 transition hover:bg-zinc-800/30">
                  <td className="px-4 py-2.5 font-mono text-[11px] text-zinc-500">
                    {new Date(row.created_at).toLocaleTimeString()}
                  </td>
                  <td className="px-4 py-2.5">
                    <div className="font-medium text-zinc-100">
                      {row.api_key_name || "Unknown Key"}
                    </div>
                    <div className="font-mono text-[10px] text-zinc-500">
                      {row.api_key_prefix ? `${row.api_key_prefix}…` : row.api_key_id.slice(0, 8)}
                    </div>
                  </td>
                  <td className="px-4 py-2.5">
                    <div className="font-mono text-zinc-200">
                      <span className="text-zinc-500">{row.resolved_provider || "gateway"}/</span>
                      {row.resolved_model || row.requested_model}
                    </div>
                    {row.redacted_prompt && (
                      <div className="max-w-xs truncate text-[11px] text-zinc-500">
                        {row.redacted_prompt}
                      </div>
                    )}
                  </td>
                  <td className="px-4 py-2.5 font-mono">
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[11px] ${
                        row.status_code < 400
                          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                          : row.status_code < 500
                          ? "border-amber-500/30 bg-amber-500/10 text-amber-400"
                          : "border-red-500/30 bg-red-500/10 text-red-400"
                      }`}
                    >
                      {row.status_code}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 font-mono text-[11px] text-zinc-400">
                    {row.cache_status}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-[11px] text-red-400">
                    {row.guardrail_action || "—"}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">{row.latency_ms} ms</td>
                  <td className="px-4 py-2.5 text-right font-mono text-zinc-200">
                    ${Number(row.cost_usd).toFixed(6)}
                    {Number(row.saved_cost_usd) > 0 && (
                      <span className="ml-1.5 text-emerald-400">
                        (-${Number(row.saved_cost_usd).toFixed(6)})
                      </span>
                    )}
                  </td>
                </tr>
              ))}
              {logs.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-zinc-500">
                    No audit log entries match the current filters.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
