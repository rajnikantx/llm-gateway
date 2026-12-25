import { useEffect, useState } from "react";
import { Plus, RefreshCw, RotateCcw } from "lucide-react";
import { GatewayConfig, ProviderHealth, RoutingPolicy, gatewayApi } from "../api/client";

export function RoutingPage({ config }: { config: GatewayConfig }) {
  const [health, setHealth] = useState<ProviderHealth[]>([]);
  const [policies, setPolicies] = useState<RoutingPolicy[]>([]);
  const [name, setName] = useState("");
  const [strategy, setStrategy] = useState<"direct" | "alias" | "latency" | "cost">("latency");
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    if (!config.apiKey) return;
    setError(null);
    try {
      const [h, p] = await Promise.all([
        gatewayApi.providersHealth(config),
        gatewayApi.listRoutingPolicies(config),
      ]);
      setHealth(h);
      setPolicies(p);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load routing state");
    }
  };

  useEffect(() => {
    void load();
  }, [config.baseUrl, config.apiKey]);

  const handleReset = async (provider: string, model: string) => {
    await gatewayApi.resetCircuit(config, provider, model);
    await load();
  };

  const handleCreatePolicy = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    await gatewayApi.createRoutingPolicy(config, {
      name: name.trim(),
      strategy,
      aliases: { fast: ["groq/llama-3.1-8b-instant", "openai/gpt-4o-mini"] },
    });
    setName("");
    await load();
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-zinc-100">
            Routing &amp; Provider Health
          </h1>
          <p className="text-xs text-zinc-400">
            Shared Redis circuit breakers, EWMA TTFT telemetry, and model routing policies
          </p>
        </div>
        <button
          onClick={() => void load()}
          className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1.5 text-xs font-medium text-zinc-300 transition hover:bg-zinc-800 hover:text-white"
        >
          <RefreshCw className="h-3.5 w-3.5 text-zinc-400" />
          Refresh
        </button>
      </div>

      {error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-xs text-red-300">
          {error}
        </div>
      )}

      <div className="overflow-hidden rounded-lg border border-zinc-800 bg-surface-900">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800/80 bg-surface-950/60 text-[11px] uppercase tracking-wider text-zinc-500">
              <tr>
                <th className="px-4 py-2.5 font-medium">Provider</th>
                <th className="px-4 py-2.5 font-medium">Model</th>
                <th className="px-4 py-2.5 font-medium">Circuit</th>
                <th className="px-4 py-2.5 font-medium">Failures</th>
                <th className="px-4 py-2.5 font-medium">EWMA TTFT</th>
                <th className="px-4 py-2.5 text-right font-medium">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60 tabular-nums">
              {health.map((h) => (
                <tr
                  key={`${h.provider}-${h.model}`}
                  className="text-zinc-200 transition hover:bg-zinc-800/30"
                >
                  <td className="px-4 py-2.5 font-mono text-zinc-400">{h.provider}</td>
                  <td className="px-4 py-2.5 font-mono text-zinc-100">{h.model}</td>
                  <td className="px-4 py-2.5">
                    <span
                      className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-[11px] ${
                        h.state === "CLOSED"
                          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                          : h.state === "HALF_OPEN"
                          ? "border-amber-500/30 bg-amber-500/10 text-amber-400"
                          : "border-red-500/30 bg-red-500/10 text-red-400"
                      }`}
                    >
                      <span
                        className={`h-1.5 w-1.5 rounded-full ${
                          h.state === "CLOSED"
                            ? "bg-emerald-400"
                            : h.state === "HALF_OPEN"
                            ? "bg-amber-400"
                            : "bg-red-400"
                        }`}
                      />
                      {h.state}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-400">{h.fail_count}</td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    {h.ewma_ttft_ms != null
                      ? `${h.ewma_ttft_ms.toFixed(1)} ms (${h.samples})`
                      : "—"}
                  </td>
                  <td className="px-4 py-2.5 text-right">
                    <button
                      onClick={() => void handleReset(h.provider, h.model)}
                      className="inline-flex items-center gap-1 rounded border border-zinc-800 bg-surface-950 px-2 py-1 text-[11px] font-medium text-zinc-400 transition hover:border-zinc-600 hover:text-zinc-100"
                    >
                      <RotateCcw className="h-3 w-3" />
                      Reset
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <form
        onSubmit={(e) => void handleCreatePolicy(e)}
        className="flex flex-wrap items-center gap-2.5 rounded-lg border border-zinc-800 bg-surface-900 p-4"
      >
        <input
          placeholder="New routing policy name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="min-w-[200px] flex-1 rounded-md border border-zinc-800 bg-surface-950 px-3 py-1.5 text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
          required
        />
        <select
          value={strategy}
          onChange={(e) => setStrategy(e.target.value as "direct" | "alias" | "latency" | "cost")}
          className="rounded-md border border-zinc-800 bg-surface-950 px-3 py-1.5 font-mono text-xs text-zinc-200 focus:border-zinc-500 focus:outline-none"
        >
          <option value="latency">latency (EWMA TTFT)</option>
          <option value="cost">cost (cheapest)</option>
          <option value="alias">alias</option>
          <option value="direct">direct</option>
        </select>
        <button
          type="submit"
          className="flex items-center gap-1.5 rounded-md bg-zinc-100 px-3 py-1.5 text-xs font-semibold text-zinc-950 transition hover:bg-white"
        >
          <Plus className="h-3.5 w-3.5" />
          Add policy
        </button>
      </form>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {policies.map((p) => (
          <div key={p.id} className="rounded-lg border border-zinc-800 bg-surface-900 p-4">
            <div className="flex items-center justify-between">
              <span className="text-sm font-medium text-zinc-100">{p.name}</span>
              <span className="rounded border border-zinc-700 bg-zinc-800 px-2 py-0.5 font-mono text-[11px] text-zinc-300">
                {p.strategy}
              </span>
            </div>
            <div className="mt-2 font-mono text-[11px] text-zinc-500">
              retries={p.max_retries} · timeout={p.timeout_ms}ms
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
