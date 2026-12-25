import { useEffect, useState } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Activity, DollarSign, Gauge, RefreshCw, ShieldAlert, Zap } from "lucide-react";
import { AnalyticsSummary, GatewayConfig, gatewayApi } from "../api/client";

export function OverviewPage({ config }: { config: GatewayConfig }) {
  const [hours, setHours] = useState(24);
  const [data, setData] = useState<AnalyticsSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = async () => {
    if (!config.apiKey) return;
    setLoading(true);
    setError(null);
    try {
      setData(await gatewayApi.analyticsSummary(config, hours));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load analytics");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [config.baseUrl, config.apiKey, hours]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-white">Overview & Cost Analytics</h1>
          <p className="text-sm text-slate-400">
            Real-time spend, two-tier cache savings, latency SLOs, and guardrail events
          </p>
        </div>
        <div className="flex items-center gap-2">
          {[24, 168, 720].map((h) => (
            <button
              key={h}
              onClick={() => setHours(h)}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                hours === h
                  ? "bg-indigo-600 text-white"
                  : "bg-surface-800 text-slate-300 hover:bg-surface-700"
              }`}
            >
              {h === 24 ? "24h" : h === 168 ? "7d" : "30d"}
            </button>
          ))}
          <button
            onClick={() => void load()}
            disabled={loading}
            className="flex items-center gap-1.5 rounded-lg bg-surface-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-surface-700 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <KpiCard
          title="Total Spend"
          value={`$${(data?.total_cost_usd ?? 0).toFixed(4)}`}
          sub={`${(data?.total_tokens ?? 0).toLocaleString()} tokens`}
          icon={<DollarSign className="h-4 w-4 text-emerald-400" />}
        />
        <KpiCard
          title="Cache Savings"
          value={`$${(data?.total_saved_cost_usd ?? 0).toFixed(4)}`}
          sub={`${data?.cache_hit_rate_pct ?? 0}% hit rate (${(data?.cache_hits_exact ?? 0) + (data?.cache_hits_semantic ?? 0)} hits)`}
          icon={<Zap className="h-4 w-4 text-amber-400" />}
        />
        <KpiCard
          title="P95 Latency"
          value={`${Math.round(data?.p95_latency_ms ?? 0)} ms`}
          sub={`P95 TTFT: ${data?.p95_ttft_ms != null ? `${Math.round(data.p95_ttft_ms)} ms` : "—"}`}
          icon={<Gauge className="h-4 w-4 text-sky-400" />}
        />
        <KpiCard
          title="Requests & Uptime"
          value={(data?.total_requests ?? 0).toLocaleString()}
          sub={`${data?.uptime_pct ?? 100}% uptime (${data?.error_requests ?? 0} 5xx)`}
          icon={<Activity className="h-4 w-4 text-indigo-400" />}
        />
        <KpiCard
          title="Guardrails"
          value={`${data?.guardrail_blocks ?? 0} blocked`}
          sub={`${data?.guardrail_redactions ?? 0} redacted`}
          icon={<ShieldAlert className="h-4 w-4 text-rose-400" />}
        />
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-surface-900 p-5">
          <h2 className="mb-4 text-sm font-semibold text-slate-200">
            Spend vs. Cache Savings (USD / Hour)
          </h2>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={data?.timeseries ?? []}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis dataKey="bucket" stroke="#64748b" fontSize={11} />
                <YAxis stroke="#64748b" fontSize={11} />
                <Tooltip
                  contentStyle={{ backgroundColor: "#0f172a", border: "1px solid #334155" }}
                />
                <Area
                  type="monotone"
                  dataKey="cost_usd"
                  name="Spend ($)"
                  stroke="#6366f1"
                  fill="#6366f1"
                  fillOpacity={0.25}
                />
                <Area
                  type="monotone"
                  dataKey="saved_cost_usd"
                  name="Saved ($)"
                  stroke="#10b981"
                  fill="#10b981"
                  fillOpacity={0.25}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-surface-900 p-5">
          <h2 className="mb-4 text-sm font-semibold text-slate-200">Requests by Provider</h2>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={data?.by_provider ?? []}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
                <XAxis dataKey="provider" stroke="#64748b" fontSize={12} />
                <YAxis stroke="#64748b" fontSize={11} />
                <Tooltip
                  contentStyle={{ backgroundColor: "#0f172a", border: "1px solid #334155" }}
                />
                <Bar dataKey="requests" name="Requests" fill="#38bdf8" radius={[6, 6, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-surface-900 p-5">
        <div className="mb-3">
          <h2 className="text-sm font-semibold text-slate-200">
            Usage &amp; Spend by Virtual Key / Developer
          </h2>
          <p className="text-xs text-slate-400">
            Track exactly which developer, app, or playground key generated each request and cost
          </p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-800 text-xs uppercase text-slate-400">
              <tr>
                <th className="py-2 pr-4">Virtual Key / Developer</th>
                <th className="py-2 pr-4">Requests</th>
                <th className="py-2 pr-4">Tokens</th>
                <th className="py-2 pr-4">Avg Latency</th>
                <th className="py-2 pr-4">Cache Saved</th>
                <th className="py-2 text-right">Spend (USD)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {(data?.by_key ?? []).map((row) => (
                <tr key={row.api_key_id} className="text-slate-200">
                  <td className="py-2.5 pr-4">
                    <div className="font-medium text-white">{row.key_name}</div>
                    <div className="font-mono text-[11px] text-slate-400">{row.key_prefix}…</div>
                  </td>
                  <td className="py-2.5 pr-4">{row.requests.toLocaleString()}</td>
                  <td className="py-2.5 pr-4">{row.tokens.toLocaleString()}</td>
                  <td className="py-2.5 pr-4 font-mono text-xs">{row.avg_latency_ms} ms</td>
                  <td className="py-2.5 pr-4 font-mono text-xs text-emerald-400">
                    ${row.saved_cost_usd.toFixed(6)}
                  </td>
                  <td className="py-2.5 text-right font-mono">${row.cost_usd.toFixed(6)}</td>
                </tr>
              ))}
              {(!data || (data.by_key ?? []).length === 0) && (
                <tr>
                  <td colSpan={6} className="py-6 text-center text-slate-500">
                    No key usage recorded yet — send a request with any Virtual Key!
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="rounded-xl border border-slate-800 bg-surface-900 p-5">
        <h2 className="mb-3 text-sm font-semibold text-slate-200">Model Usage & Cost Breakdown</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b border-slate-800 text-xs uppercase text-slate-400">
              <tr>
                <th className="py-2 pr-4">Provider</th>
                <th className="py-2 pr-4">Model</th>
                <th className="py-2 pr-4">Requests</th>
                <th className="py-2 pr-4">Tokens</th>
                <th className="py-2 text-right">Spend (USD)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {(data?.by_model ?? []).map((row) => (
                <tr key={`${row.provider}-${row.model}`} className="text-slate-200">
                  <td className="py-2.5 pr-4 font-mono text-xs text-indigo-300">{row.provider}</td>
                  <td className="py-2.5 pr-4 font-mono text-xs">{row.model}</td>
                  <td className="py-2.5 pr-4">{row.requests.toLocaleString()}</td>
                  <td className="py-2.5 pr-4">{row.tokens.toLocaleString()}</td>
                  <td className="py-2.5 text-right font-mono">${row.cost_usd.toFixed(6)}</td>
                </tr>
              ))}
              {(!data || data.by_model.length === 0) && (
                <tr>
                  <td colSpan={5} className="py-6 text-center text-slate-500">
                    No traffic recorded yet — send a prompt in the Live Playground!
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

function KpiCard({
  title,
  value,
  sub,
  icon,
}: {
  title: string;
  value: string;
  sub: string;
  icon: React.ReactNode;
}) {
  return (
    <div className="rounded-xl border border-slate-800 bg-surface-900 p-4">
      <div className="flex items-center justify-between text-xs font-medium text-slate-400">
        <span>{title}</span>
        {icon}
      </div>
      <div className="mt-2 text-2xl font-bold text-white">{value}</div>
      <div className="mt-1 text-xs text-slate-400">{sub}</div>
    </div>
  );
}
