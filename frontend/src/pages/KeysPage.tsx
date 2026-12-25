import { useEffect, useState } from "react";
import { Check, Copy, Play, Plus, RotateCw, Trash2 } from "lucide-react";
import { GatewayConfig, KeySummary, gatewayApi } from "../api/client";

interface KeysPageProps {
  config: GatewayConfig;
  onUseInPlayground?: (virtualKey: string) => void;
}

export function KeysPage({ config, onUseInPlayground }: KeysPageProps) {
  const [keys, setKeys] = useState<KeySummary[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [revealedKey, setRevealedKey] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState(false);
  const [name, setName] = useState("");
  const [rpm, setRpm] = useState(60);
  const [tpm, setTpm] = useState(100000);
  const [dailyBudget, setDailyBudget] = useState("10.00");
  const [allowedModels, setAllowedModels] = useState("");

  const QUICK_MODELS = [
    "fast",
    "cheap",
    "gpt-4o-mini",
    "gpt-4o",
    "claude-3-5-sonnet-latest",
    "gemini-2.0-flash",
    "llama-3.1-8b-instant",
  ];

  const toggleQuickModel = (model: string) => {
    const current = allowedModels
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const exists = current.includes(model);
    const next = exists ? current.filter((m) => m !== model) : [...current, model];
    setAllowedModels(next.join(", "));
  };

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
        role: "developer",
        rpm_limit: rpm,
        tpm_limit: tpm,
        daily_budget_usd: dailyBudget ? dailyBudget : null,
        allowed_models: models.length > 0 ? models : null,
      });
      setRevealedKey(created.api_key);
      setCopiedKey(false);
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
      setCopiedKey(false);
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

  const handleCopy = (val: string) => {
    void navigator.clipboard.writeText(val);
    setCopiedKey(true);
    setTimeout(() => setCopiedKey(false), 1800);
  };

  const gatewayV1Url = `${config.baseUrl.replace(/\/$/, "")}/v1`;

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-lg font-semibold tracking-tight text-zinc-100">Virtual Keys</h1>
        <p className="text-xs text-zinc-400">
          Issue scoped <code className="font-mono text-zinc-300">lgw_live_*</code> credentials with
          per-key RPM/TPM rate limits, daily USD caps, and model allowlists
        </p>
      </div>

      {revealedKey && (
        <div className="rounded-lg border border-emerald-500/30 bg-surface-900 p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium uppercase tracking-wider text-emerald-400">
              Secret created — store now, shown once
            </span>
            <button
              onClick={() => setRevealedKey(null)}
              className="text-[11px] text-zinc-500 hover:text-zinc-300"
            >
              Dismiss
            </button>
          </div>
          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-md border border-zinc-800 bg-surface-950 px-3 py-2 font-mono text-xs text-zinc-100">
            <span className="truncate">{revealedKey}</span>
            <div className="flex shrink-0 items-center gap-2">
              <button
                onClick={() => handleCopy(revealedKey)}
                className="flex items-center gap-1 rounded border border-zinc-700 bg-zinc-800 px-2.5 py-1 font-sans text-[11px] font-medium text-zinc-100 hover:bg-zinc-700"
              >
                {copiedKey ? (
                  <Check className="h-3 w-3 text-emerald-400" />
                ) : (
                  <Copy className="h-3 w-3" />
                )}
                {copiedKey ? "Copied" : "Copy"}
              </button>
              {onUseInPlayground && (
                <button
                  onClick={() => onUseInPlayground(revealedKey)}
                  className="flex items-center gap-1 rounded bg-zinc-100 px-2.5 py-1 font-sans text-[11px] font-semibold text-zinc-950 hover:bg-white"
                >
                  <Play className="h-3 w-3" />
                  Test in Playground
                </button>
              )}
            </div>
          </div>
          <pre className="mt-2.5 overflow-x-auto rounded-md border border-zinc-800 bg-surface-950 p-3 font-mono text-[11px] text-zinc-400">
{`from openai import OpenAI

client = OpenAI(
    base_url="${gatewayV1Url}",
    api_key="${revealedKey}",
)`}
          </pre>
        </div>
      )}

      {error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-xs text-red-300">
          {error}
        </div>
      )}

      <form
        onSubmit={(e) => void handleCreate(e)}
        className="rounded-lg border border-zinc-800 bg-surface-900 p-4"
      >
        <div className="mb-3 text-[11px] font-medium uppercase tracking-wider text-zinc-400">
          Mint New Virtual Key
        </div>
        <div className="grid grid-cols-1 items-end gap-3 sm:grid-cols-2 lg:grid-cols-12">
          <div className="sm:col-span-2 lg:col-span-4">
            <label className="mb-1 block whitespace-nowrap text-[11px] text-zinc-500">
              Key Name
            </label>
            <input
              placeholder="e.g. dev-rahul or prod-chatbot"
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="h-8 w-full rounded-md border border-zinc-800 bg-surface-950 px-3 text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
              required
            />
          </div>
          <div className="lg:col-span-2">
            <label className="mb-1 block whitespace-nowrap text-[11px] text-zinc-500">
              RPM Limit
            </label>
            <input
              type="number"
              value={rpm}
              onChange={(e) => setRpm(Number(e.target.value))}
              className="h-8 w-full rounded-md border border-zinc-800 bg-surface-950 px-3 font-mono text-xs text-zinc-100 focus:border-zinc-500 focus:outline-none"
            />
          </div>
          <div className="lg:col-span-2">
            <label className="mb-1 block whitespace-nowrap text-[11px] text-zinc-500">
              TPM Limit
            </label>
            <input
              type="number"
              value={tpm}
              onChange={(e) => setTpm(Number(e.target.value))}
              className="h-8 w-full rounded-md border border-zinc-800 bg-surface-950 px-3 font-mono text-xs text-zinc-100 focus:border-zinc-500 focus:outline-none"
            />
          </div>
          <div className="lg:col-span-2">
            <label className="mb-1 block whitespace-nowrap text-[11px] text-zinc-500">
              Daily Cap ($)
            </label>
            <input
              type="text"
              placeholder="10.00"
              value={dailyBudget}
              onChange={(e) => setDailyBudget(e.target.value)}
              className="h-8 w-full rounded-md border border-zinc-800 bg-surface-950 px-3 font-mono text-xs text-zinc-100 focus:border-zinc-500 focus:outline-none"
            />
          </div>
          <div className="lg:col-span-2">
            <button
              type="submit"
              className="flex h-8 w-full items-center justify-center gap-1.5 whitespace-nowrap rounded-md bg-zinc-100 px-3 text-xs font-semibold text-zinc-950 transition hover:bg-white"
            >
              <Plus className="h-3.5 w-3.5 shrink-0" />
              Mint key
            </button>
          </div>
          <div className="space-y-2 sm:col-span-2 lg:col-span-12">
            <input
              placeholder="Allowed models (optional, comma-separated, e.g. gpt-4o-mini, fast — leave empty for all)"
              value={allowedModels}
              onChange={(e) => setAllowedModels(e.target.value)}
              className="w-full rounded-md border border-zinc-800 bg-surface-950 px-3 py-1.5 font-mono text-[11px] text-zinc-300 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
            />
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] uppercase tracking-wider text-zinc-500">Quick add:</span>
              {QUICK_MODELS.map((m) => {
                const selected = allowedModels
                  .split(",")
                  .map((s) => s.trim())
                  .includes(m);
                return (
                  <button
                    key={m}
                    type="button"
                    onClick={() => toggleQuickModel(m)}
                    className={`rounded border px-2 py-0.5 font-mono text-[10px] transition ${
                      selected
                        ? "border-zinc-500 bg-zinc-800 text-zinc-100"
                        : "border-zinc-800 bg-surface-950 text-zinc-500 hover:border-zinc-700 hover:text-zinc-300"
                    }`}
                  >
                    {selected ? "✓ " : "+ "}
                    {m}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </form>

      <div className="overflow-hidden rounded-lg border border-zinc-800 bg-surface-900">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-zinc-800/80 bg-surface-950/60 text-[11px] uppercase tracking-wider text-zinc-500">
              <tr>
                <th className="px-4 py-2.5 font-medium">Name &amp; Prefix</th>
                <th className="px-4 py-2.5 font-medium">Rate Limits</th>
                <th className="px-4 py-2.5 font-medium">Daily Cap</th>
                <th className="px-4 py-2.5 font-medium">Allowed Models</th>
                <th className="px-4 py-2.5 font-medium">Status</th>
                <th className="px-4 py-2.5 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800/60 tabular-nums">
              {keys.map((k) => (
                <tr key={k.id} className="text-zinc-200 transition hover:bg-zinc-800/30">
                  <td className="px-4 py-2.5">
                    <div className="font-medium text-zinc-100">{k.name}</div>
                    <div className="font-mono text-[11px] text-zinc-500">{k.key_prefix}…</div>
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    {k.rpm_limit} RPM / {k.tpm_limit.toLocaleString()} TPM
                  </td>
                  <td className="px-4 py-2.5 font-mono text-zinc-300">
                    {k.daily_budget_usd ? `$${k.daily_budget_usd}` : "Unlimited"}
                  </td>
                  <td className="px-4 py-2.5 font-mono text-[11px] text-zinc-500">
                    {k.allowed_models && k.allowed_models.length > 0
                      ? k.allowed_models.join(", ")
                      : "All models"}
                  </td>
                  <td className="px-4 py-2.5">
                    <span
                      className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-[11px] ${
                        k.is_active
                          ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                          : "border-zinc-800 bg-surface-950 text-zinc-500"
                      }`}
                    >
                      <span
                        className={`h-1.5 w-1.5 rounded-full ${
                          k.is_active ? "bg-emerald-400" : "bg-zinc-600"
                        }`}
                      />
                      {k.is_active ? "Active" : "Revoked"}
                    </span>
                  </td>
                  <td className="px-4 py-2.5 text-right">
                    {k.is_active && (
                      <div className="inline-flex items-center gap-1.5">
                        <button
                          onClick={() => void handleRotate(k.id)}
                          title="Rotate key (1h grace window)"
                          className="rounded border border-zinc-800 bg-surface-950 p-1.5 text-zinc-400 transition hover:border-zinc-600 hover:text-zinc-100"
                        >
                          <RotateCw className="h-3 w-3" />
                        </button>
                        <button
                          onClick={() => void handleRevoke(k.id)}
                          title="Revoke immediately"
                          className="rounded border border-zinc-800 bg-surface-950 p-1.5 text-zinc-400 transition hover:border-red-500/40 hover:bg-red-500/10 hover:text-red-400"
                        >
                          <Trash2 className="h-3 w-3" />
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
              {keys.length === 0 && (
                <tr>
                  <td colSpan={6} className="px-4 py-6 text-center text-zinc-500">
                    No virtual keys found.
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
