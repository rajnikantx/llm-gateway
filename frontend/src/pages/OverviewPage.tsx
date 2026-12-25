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
import { RefreshCw } from "lucide-react";
import { AnalyticsSummary, GatewayConfig, gatewayApi } from "../api/client";

export function OverviewPage({
  config,
  theme = "dark",
}: {
  config: GatewayConfig;
  theme?: "dark" | "light";
}) {
  const isLight = theme === "light";
  const gridStroke = isLight ? "#e4e4e7" : "#27272a";
  const axisStroke = isLight ? "#71717a" : "#71717a";
  const spendStroke = isLight ? "#18181b" : "#e4e4e7";
  const savedStroke = isLight ? "#059669" : "#34d399";
  const barFill = isLight ? "#27272a" : "#a1a1aa";
  const tooltipStyle = {
    backgroundColor: isLight ? "#ffffff" : "#09090b",
    border: `1px solid ${isLight ? "#e4e4e7" : "#27272a"}`,
    borderRadius: "6px",
    fontSize: "11px",
    color: isLight ? "#09090b" : "#f4f4f5",
  };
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

  const totalHits = (data?.cache_hits_exact ?? 0) + (data?.cache_hits_semantic ?? 0);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-zinc-100">Overview</h1>
          <p className="text-xs text-zinc-400">
            Inference spend, cache savings, latency percentiles, and per-key attribution
          </p>
        </div>
        <div className="flex items-center gap-2">
          <div className="flex rounded-md border border-zinc-800 bg-surface-900 p-0.5 text-xs">
            {[24, 168, 720].map((h) => (
              <button
                key={h}
                onClick={() => setHours(h)}
                className={`rounded px-2.5 py-1 font-mono text-[11px] font-medium transition ${
                  hours === h
                    ? "bg-zinc-800 text-zinc-100"
                    : "text-zinc-500 hover:text-zinc-300"
                }`}
              >
                {h === 24 ? "24h" : h === 168 ? "7d" : "30d"}
              </button>
            ))}
          </div>
          <button
            onClick={() => void load()}
            disabled={loading}
            className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1.5 text-xs font-medium text-zinc-300 transition hover:bg-zinc-800 hover:text-white disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 text-zinc-400 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-xs text-red-300">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 divide-y divide-zinc-800/80 rounded-lg border border-zinc-800 bg-surface-900 sm:grid-cols-2 sm:divide-x sm:divide-y-0 lg:grid-cols-5">
        <MetricCell
          label="Total Spend"
          value={`$${(data?.total_cost_usd ?? 0).toFixed(4)}`}
          sub={`${(data?.total_tokens ?? 0).toLocaleString()} tokens`}
        />
        <MetricCell
          label="Cache Savings"
          value={`$${(data?.total_saved_cost_usd ?? 0).toFixed(4)}`}
          sub={`${data?.cache_hit_rate_pct ?? 0}% hit rate (${totalHits} hits)`}
          accent="emerald"
        />
        <MetricCell
          label="P95 Latency"
          value={`${Math.round(data?.p95_latency_ms ?? 0)} ms`}
          sub={`P95 TTFT: ${data?.p95_ttft_ms != null ? `${Math.round(data.p95_ttft_ms)} ms` : "—"}`}
        />
        <MetricCell
          label="Requests"
          value={(data?.total_requests ?? 0).toLocaleString()}
          sub={`${data?.uptime_pct ?? 100}% ok · ${data?.error_requests ?? 0} 5xx`}
        />
        <MetricCell
          label="Guardrails"
          value={`${data?.guardrail_blocks ?? 0} blocked`}
          sub={`${data?.guardrail_redactions ?? 0} redacted`}
          accent={(data?.guardrail_blocks ?? 0) > 0 ? "amber" : undefined}
        />
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded-lg border border-zinc-800 bg-surface-900 p-4">
          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-xs font-medium uppercase tracking-wider text-zinc-400">
              Spend vs. Cache Savings (USD / hr)
            </h2>
            <div className="flex items-center gap-3 text-[11px] text-zinc-500">
              <span className="flex items-center gap-1.5">
                <span className={`h-2 w-2 rounded-sm ${isLight ? "bg-zinc-900" : "bg-zinc-200"}`} />
                Spend
              </span>
              <span className="flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-sm bg-emerald-500" />
                Saved
              </span>
            </div>
          </div>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={data?.timeseries ?? []}>
                <CartesianGrid strokeDasharray="2 4" stroke={gridStroke} vertical={false} />
                <XAxis dataKey="bucket" stroke={axisStroke} fontSize={10} tickLine={false} />
                <YAxis stroke={axisStroke} fontSize={10} tickLine={false} axisLine={false} />
                <Tooltip
                  cursor={{ stroke: isLight ? "#d4d4d8" : "#3f3f46", strokeWidth: 1 }}
                  contentStyle={tooltipStyle}
                />
                <Area
                  type="monotone"
                  dataKey="cost_usd"
                  name="Spend ($)"
                  stroke={spendStroke}
                  strokeWidth={1.5}
                  fill={spendStroke}
                  fillOpacity={0.08}
                />
                <Area
                  type="monotone"
                  dataKey="saved_cost_usd"
                  name="Saved ($)"
                  stroke={savedStroke}
                  strokeWidth={1.5}
                  fill={savedStroke}
                  fillOpacity={0.12}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        </div>

        <div className="rounded-lg border border-zinc-800 bg-surface-900 p-4">
          <h2 className="mb-3 text-xs font-medium uppercase tracking-wider text-zinc-400">
            Requests by Provider
          </h2>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={data?.by_provider ?? []}>
                <CartesianGrid strokeDasharray="2 4" stroke={gridStroke} vertical={false} />
                <XAxis dataKey="provider" stroke={axisStroke} fontSize={11} tickLine={false} />
                <YAxis stroke={axisStroke} fontSize={10} tickLine={false} axisLine={false} />
                <Tooltip cursor={false} contentStyle={tooltipStyle} />
                <Bar dataKey="requests" name="Requests" fill={barFill} radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
      </div>

      <div className="overflow-hidden rounded-lg border border-zinc-800 bg-surface-900">
        <div className="border-b border-zinc-800 px-4 py-3">
          <h2 className="text-xs font-medium uppercase tracking-wider text-zinc-300">
            Usage &amp; Spend by Virtual Key
          </h2>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800/80 bg-surface-950/60 text-[11px] uppercase tracking-wider text-zinc-500">
              <tr>
                <th className="px-4 py-2.5 font-medium">Virtual Key</th>
                <th className="px-4 py-2.5 font-medium">Requests</th>
                <th className="px-4 py-2.5 font-medium">Tokens</th>
                <th className="px-4 py-2.5 font-medium">Avg Latency</th>
                <th className="px-4 py-2.5 font-medium">Cache Saved</th>
                <th className="px-4 py-2.5 text-right font-medium">Spend (USD)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60 tabular-nums">
              {(data?.by_key ?? []).map((row) => (
                <tr key={row.api_key_id} className="text-zinc-200 transition hover:bg-zinc-800/30">
                  <td className="px-4 py-2.5">
                    <div className="font-medium text-zinc-100">{row.key_name}</div>
                    <div className="font-mono text-[11px] text-zinc-500">{row.key_prefix}…</div>
                  </td>
                  <td className="px-4 py-2.5 font-mono">{row.requests.toLocaleString()}</td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {row.tokens.toLocaleString()}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">{row.avg_latency_ms} ms</td>
                  <td className="px-4 py-2.5 font-mono text-emerald-400">
                    ${row.saved_cost_usd.toFixed(6)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-zinc-100">
                    ${row.cost_usd.toFixed(6)}
                  </td>
                </tr>
              ))}
              {(!data || (data.by_key ?? []).length === 0) && (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-zinc-500">
                    No key usage recorded in this window.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="overflow-hidden rounded-lg border border-zinc-800 bg-surface-900">
        <div className="border-b border-zinc-800 px-4 py-3">
          <h2 className="text-xs font-medium uppercase tracking-wider text-zinc-300">
            Model Usage &amp; Cost Breakdown
          </h2>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800/80 bg-surface-950/60 text-[11px] uppercase tracking-wider text-zinc-500">
              <tr>
                <th className="px-4 py-2.5 font-medium">Provider</th>
                <th className="px-4 py-2.5 font-medium">Model</th>
                <th className="px-4 py-2.5 font-medium">Requests</th>
                <th className="px-4 py-2.5 font-medium">Tokens</th>
                <th className="px-4 py-2.5 text-right font-medium">Spend (USD)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60 tabular-nums">
              {(data?.by_model ?? []).map((row) => (
                <tr
                  key={`${row.provider}-${row.model}`}
                  className="text-zinc-200 transition hover:bg-zinc-800/30"
                >
                  <td className="px-4 py-2.5 font-mono text-zinc-400">{row.provider}</td>
                  <td className="px-4 py-2.5 font-mono text-zinc-100">{row.model}</td>
                  <td className="px-4 py-2.5 font-mono">{row.requests.toLocaleString()}</td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">
                    {row.tokens.toLocaleString()}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-zinc-100">
                    ${row.cost_usd.toFixed(6)}
                  </td>
                </tr>
              ))}
              {(!data || data.by_model.length === 0) && (
                <tr>
                  <td colSpan={5} className="px-4 py-6 text-center text-zinc-500">
                    No model traffic recorded yet. Send a request via Live Playground or SDK.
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

function MetricCell({
  label,
  value,
  sub,
  accent,
}: {
  label: string;
  value: string;
  sub: string;
  accent?: "emerald" | "amber";
}) {
  const valueClass =
    accent === "emerald"
      ? "text-emerald-400"
      : accent === "amber"
      ? "text-amber-400"
      : "text-zinc-100";
  return (
    <div className="p-4">
      <div className="text-[11px] font-medium uppercase tracking-wider text-zinc-500">{label}</div>
      <div className={`mt-1.5 font-mono text-xl font-semibold tabular-nums ${valueClass}`}>
        {value}
      </div>
      <div className="mt-1 font-mono text-[11px] text-zinc-500">{sub}</div>
    </div>
  );
}
