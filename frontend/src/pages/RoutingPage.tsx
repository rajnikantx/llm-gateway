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
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-white">Routing & Provider Health</h1>
          <p className="text-sm text-slate-400">
            Live Redis circuit breakers (CLOSED / OPEN / HALF_OPEN), EWMA TTFT latency, and routing
            policies
          </p>
        </div>
        <button
          onClick={() => void load()}
          className="flex items-center gap-1.5 rounded-lg bg-surface-800 px-3 py-1.5 text-xs text-slate-200 hover:bg-surface-700"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          Refresh
        </button>
      </div>

      {error && (
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-surface-900">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-slate-800 text-xs uppercase text-slate-400">
            <tr>
              <th className="px-4 py-3">Provider</th>
              <th className="px-4 py-3">Model</th>
              <th className="px-4 py-3">Circuit State</th>
              <th className="px-4 py-3">Failures</th>
              <th className="px-4 py-3">EWMA TTFT</th>
              <th className="px-4 py-3 text-right">Reset</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60">
            {health.map((h) => (
              <tr key={`${h.provider}-${h.model}`} className="text-slate-200">
                <td className="px-4 py-2.5 font-mono text-xs text-indigo-300">{h.provider}</td>
                <td className="px-4 py-2.5 font-mono text-xs">{h.model}</td>
                <td className="px-4 py-2.5">
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${
                      h.state === "CLOSED"
                        ? "bg-emerald-500/20 text-emerald-300"
                        : h.state === "HALF_OPEN"
                        ? "bg-amber-500/20 text-amber-300"
                        : "bg-rose-500/20 text-rose-300"
                    }`}
                  >
                    {h.state}
                  </span>
                </td>
                <td className="px-4 py-2.5 font-mono text-xs">{h.fail_count}</td>
                <td className="px-4 py-2.5 font-mono text-xs">
                  {h.ewma_ttft_ms != null ? `${h.ewma_ttft_ms.toFixed(1)} ms (${h.samples})` : "—"}
                </td>
                <td className="px-4 py-2.5 text-right">
                  <button
                    onClick={() => void handleReset(h.provider, h.model)}
                    className="inline-flex items-center gap-1 rounded bg-surface-800 px-2.5 py-1 text-xs text-slate-300 hover:bg-indigo-600 hover:text-white"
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

      <form
        onSubmit={(e) => void handleCreatePolicy(e)}
        className="flex flex-wrap items-center gap-3 rounded-xl border border-slate-800 bg-surface-900 p-4"
      >
        <input
          placeholder="New Routing Policy Name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="flex-1 rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white"
          required
        />
        <select
          value={strategy}
          onChange={(e) => setStrategy(e.target.value as "direct" | "alias" | "latency" | "cost")}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white"
        >
          <option value="latency">latency (EWMA TTFT)</option>
          <option value="cost">cost (Cheapest)</option>
          <option value="alias">alias</option>
          <option value="direct">direct</option>
        </select>
        <button
          type="submit"
          className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500"
        >
          <Plus className="h-4 w-4" />
          Add Policy
        </button>
      </form>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {policies.map((p) => (
          <div key={p.id} className="rounded-xl border border-slate-800 bg-surface-900 p-4">
            <div className="flex items-center justify-between">
              <span className="font-medium text-white">{p.name}</span>
              <span className="rounded bg-indigo-500/20 px-2 py-0.5 font-mono text-xs text-indigo-300">
                {p.strategy}
              </span>
            </div>
            <div className="mt-2 text-xs text-slate-400">
              Max retries: {p.max_retries} · Timeout: {p.timeout_ms} ms
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
