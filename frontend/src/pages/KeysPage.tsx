import { useEffect, useState } from "react";
import { Copy, KeyRound, Plus, RotateCw, Trash2 } from "lucide-react";
import { GatewayConfig, KeySummary, gatewayApi } from "../api/client";

export function KeysPage({ config }: { config: GatewayConfig }) {
  const [keys, setKeys] = useState<KeySummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [revealedKey, setRevealedKey] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [role, setRole] = useState("developer");
  const [rpm, setRpm] = useState(60);
  const [tpm, setTpm] = useState(100000);
  const [dailyBudget, setDailyBudget] = useState("10.00");
  const [allowedModels, setAllowedModels] = useState("");

  const load = async () => {
    if (!config.apiKey) return;
    setError(null);
    try {
      setKeys(await gatewayApi.listKeys(config));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load keys");
    }
  };

  useEffect(() => {
    void load();
  }, [config.baseUrl, config.apiKey]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setError(null);
    try {
      const models = allowedModels
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const created = await gatewayApi.createKey(config, {
        name: name.trim(),
        role,
        rpm_limit: rpm,
        tpm_limit: tpm,
        daily_budget_usd: dailyBudget ? dailyBudget : null,
        allowed_models: models.length > 0 ? models : null,
      });
      setRevealedKey(created.api_key);
      setName("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create key");
    }
  };

  const handleRotate = async (id: string) => {
    try {
      const res = await gatewayApi.rotateKey(config, id, 3600);
      setRevealedKey(res.new_key.api_key);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Rotation failed");
    }
  };

  const handleRevoke = async (id: string) => {
    try {
      await gatewayApi.revokeKey(config, id);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Revocation failed");
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Virtual API Keys & Quotas</h1>
        <p className="text-sm text-slate-400">
          Issue HMAC-SHA256 virtual keys with RPM/TPM rate limits, USD budgets, and model allowlists
        </p>
      </div>

      {revealedKey && (
        <div className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-4">
          <div className="text-xs font-semibold uppercase tracking-wide text-emerald-300">
            Save this key now — it will never be displayed again
          </div>
          <div className="mt-2 flex items-center justify-between gap-3 rounded-lg bg-surface-950 p-3 font-mono text-sm text-emerald-200">
            <span className="truncate">{revealedKey}</span>
            <button
              onClick={() => void navigator.clipboard.writeText(revealedKey)}
              className="flex shrink-0 items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-xs font-sans font-medium text-white hover:bg-emerald-500"
            >
              <Copy className="h-3.5 w-3.5" />
              Copy
            </button>
          </div>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-200">
          {error}
        </div>
      )}

      <form
        onSubmit={(e) => void handleCreate(e)}
        className="grid grid-cols-1 gap-3 rounded-xl border border-slate-800 bg-surface-900 p-5 md:grid-cols-6"
      >
        <input
          placeholder="Key Name (e.g. support-bot)"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white md:col-span-2"
          required
        />
        <select
          value={role}
          onChange={(e) => setRole(e.target.value)}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white"
        >
          <option value="developer">developer</option>
          <option value="org_admin">org_admin</option>
          <option value="team_admin">team_admin</option>
          <option value="readonly">readonly</option>
        </select>
        <input
          type="number"
          placeholder="RPM"
          value={rpm}
          onChange={(e) => setRpm(Number(e.target.value))}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white"
        />
        <input
          type="text"
          placeholder="Daily USD (10.00)"
          value={dailyBudget}
          onChange={(e) => setDailyBudget(e.target.value)}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white"
        />
        <button
          type="submit"
          className="flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500"
        >
          <Plus className="h-4 w-4" />
          Mint Key
        </button>
        <input
          placeholder="Allowed models comma-separated (leave empty for all)"
          value={allowedModels}
          onChange={(e) => setAllowedModels(e.target.value)}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-xs text-slate-200 md:col-span-4"
        />
        <input
          type="number"
          placeholder="TPM Limit"
          value={tpm}
          onChange={(e) => setTpm(Number(e.target.value))}
          className="rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-xs text-slate-200 md:col-span-2"
        />
      </form>

      <div className="overflow-x-auto rounded-xl border border-slate-800 bg-surface-900">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-slate-800 text-xs uppercase text-slate-400">
            <tr>
              <th className="px-4 py-3">Name & Prefix</th>
              <th className="px-4 py-3">Role</th>
              <th className="px-4 py-3">Limits (RPM / TPM)</th>
              <th className="px-4 py-3">Daily Cap</th>
              <th className="px-4 py-3">Status</th>
              <th className="px-4 py-3 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60">
            {keys.map((k) => (
              <tr key={k.id} className="text-slate-200">
                <td className="px-4 py-3">
                  <div className="flex items-center gap-2 font-medium text-white">
                    <KeyRound className="h-3.5 w-3.5 text-indigo-400" />
                    {k.name}
                  </div>
                  <div className="font-mono text-xs text-slate-400">{k.key_prefix}…</div>
                </td>
                <td className="px-4 py-3 font-mono text-xs text-indigo-300">{k.role}</td>
                <td className="px-4 py-3 font-mono text-xs">
                  {k.rpm_limit} RPM / {k.tpm_limit.toLocaleString()} TPM
                </td>
                <td className="px-4 py-3 font-mono text-xs">
                  {k.daily_budget_usd ? `$${k.daily_budget_usd}` : "Unlimited"}
                </td>
                <td className="px-4 py-3">
                  <span
                    className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${
                      k.is_active
                        ? "bg-emerald-500/20 text-emerald-300"
                        : "bg-rose-500/20 text-rose-300"
                    }`}
                  >
                    {k.is_active ? "Active" : "Revoked"}
                  </span>
                </td>
                <td className="px-4 py-3 text-right">
                  {k.is_active && (
                    <div className="inline-flex items-center gap-2">
                      <button
                        onClick={() => void handleRotate(k.id)}
                        title="Rotate key (1h grace window)"
                        className="rounded bg-surface-800 p-1.5 text-slate-300 hover:bg-indigo-600 hover:text-white"
                      >
                        <RotateCw className="h-3.5 w-3.5" />
                      </button>
                      <button
                        onClick={() => void handleRevoke(k.id)}
                        title="Revoke immediately"
                        className="rounded bg-surface-800 p-1.5 text-slate-300 hover:bg-rose-600 hover:text-white"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
