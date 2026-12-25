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
    setNotice("Guardrail policy saved.");
    await load();
  };

  const handleFlushCache = async () => {
    const res = await gatewayApi.invalidateCache(config);
    setNotice(
      `Cache flushed: ${res.exact_deleted} exact entries, ${res.semantic_deleted} semantic entries deleted.`
    );
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-zinc-100">
            Guardrails &amp; Cache Controls
          </h1>
          <p className="text-xs text-zinc-400">
            Configure secrets scanning, PII redaction/vaulting, prompt-injection defense, and cache
            invalidation
          </p>
        </div>
        <button
          onClick={() => void handleFlushCache()}
          className="flex items-center gap-1.5 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-300 transition hover:bg-amber-500/20"
        >
          <Eraser className="h-3.5 w-3.5" />
          Flush org cache
        </button>
      </div>

      {notice && (
        <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-300">
          {notice}
        </div>
      )}

      <form
        onSubmit={(e) => void handleCreate(e)}
        className="grid grid-cols-1 gap-3 rounded-lg border border-zinc-800 bg-surface-900 p-4 md:grid-cols-6"
      >
        <input
          placeholder="Policy name (e.g. strict-pci)"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="rounded-md border border-zinc-800 bg-surface-950 px-3 py-1.5 text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none md:col-span-2"
          required
        />
        <select
          value={secretsMode}
          onChange={(e) => setSecretsMode(e.target.value)}
          className="rounded-md border border-zinc-800 bg-surface-950 px-2.5 py-1.5 font-mono text-xs text-zinc-200 focus:border-zinc-500 focus:outline-none"
        >
          <option value="REDACT">Secrets: REDACT</option>
          <option value="BLOCK">Secrets: BLOCK</option>
          <option value="LOG_ONLY">Secrets: LOG_ONLY</option>
          <option value="OFF">Secrets: OFF</option>
        </select>
        <select
          value={piiMode}
          onChange={(e) => setPiiMode(e.target.value)}
          className="rounded-md border border-zinc-800 bg-surface-950 px-2.5 py-1.5 font-mono text-xs text-zinc-200 focus:border-zinc-500 focus:outline-none"
        >
          <option value="REDACT">PII: REDACT</option>
          <option value="BLOCK">PII: BLOCK</option>
          <option value="LOG_ONLY">PII: LOG_ONLY</option>
          <option value="OFF">PII: OFF</option>
        </select>
        <select
          value={injectionMode}
          onChange={(e) => setInjectionMode(e.target.value)}
          className="rounded-md border border-zinc-800 bg-surface-950 px-2.5 py-1.5 font-mono text-xs text-zinc-200 focus:border-zinc-500 focus:outline-none"
        >
          <option value="BLOCK">Injection: BLOCK</option>
          <option value="LOG_ONLY">Injection: LOG_ONLY</option>
          <option value="OFF">Injection: OFF</option>
        </select>
        <button
          type="submit"
          className="flex items-center justify-center gap-1.5 rounded-md bg-zinc-100 px-3 py-1.5 text-xs font-semibold text-zinc-950 transition hover:bg-white"
        >
          <Plus className="h-3.5 w-3.5" />
          Save policy
        </button>
        <label className="flex items-center gap-2 text-xs text-zinc-400 md:col-span-6">
          <input
            type="checkbox"
            checked={rehydrate}
            onChange={(e) => setRehydrate(e.target.checked)}
            className="rounded accent-zinc-200"
          />
          Rehydrate vaulted PII placeholders (<code className="font-mono text-zinc-300">&lt;EMAIL_1&gt;</code>) on response egress
        </label>
      </form>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {policies.map((p) => (
          <div key={p.id} className="rounded-lg border border-zinc-800 bg-surface-900 p-4">
            <div className="flex items-center gap-2 text-sm font-medium text-zinc-100">
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
              {p.name}
            </div>
            <div className="mt-3 flex flex-wrap gap-2 font-mono text-[11px]">
              <span className="rounded border border-zinc-800 bg-surface-950 px-2 py-0.5 text-zinc-300">
                secrets={p.secrets_mode}
              </span>
              <span className="rounded border border-zinc-800 bg-surface-950 px-2 py-0.5 text-zinc-300">
                pii={p.pii_mode}
              </span>
              <span className="rounded border border-zinc-800 bg-surface-950 px-2 py-0.5 text-zinc-300">
                injection={p.injection_mode}
              </span>
              <span className="rounded border border-zinc-800 bg-surface-950 px-2 py-0.5 text-zinc-400">
                rehydrate={p.rehydrate_pii ? "true" : "false"}
              </span>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
