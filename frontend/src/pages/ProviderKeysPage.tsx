import { useEffect, useState } from "react";
import { CheckCircle2, Cloud, KeyRound, Lock, RefreshCw, Trash2 } from "lucide-react";
import { GatewayConfig, ProviderKeyStatus, gatewayApi } from "../api/client";

const PROVIDER_META: Record<
  string,
  { label: string; models: string; placeholder: string; hint: string }
> = {
  openai: {
    label: "OpenAI",
    models: "gpt-4o, gpt-4o-mini, o3-mini, text-embedding-3-small",
    placeholder: "sk-proj-...",
    hint: "Get your key from platform.openai.com/api-keys",
  },
  anthropic: {
    label: "Anthropic",
    models: "claude-3-7-sonnet-latest, claude-3-5-sonnet-latest, claude-3-5-haiku-latest",
    placeholder: "sk-ant-...",
    hint: "Get your key from console.anthropic.com/settings/keys",
  },
  gemini: {
    label: "Google Gemini",
    models: "gemini-2.5-pro, gemini-2.5-flash, gemini-2.0-flash",
    placeholder: "AIza...",
    hint: "Get your key from aistudio.google.com/apikey",
  },
  groq: {
    label: "Groq",
    models: "llama-3.3-70b-versatile, llama-3.1-8b-instant, mixtral-8x7b-32768",
    placeholder: "gsk_...",
    hint: "Get your key from console.groq.com/keys",
  },
  local: {
    label: "Local / Custom OpenAI-Compatible (Ollama / vLLM)",
    models: "local/llama3.2, local/qwen2.5:7b, local/nomic-embed-text",
    placeholder: "local (or bearer token)",
    hint: "Point Base URL to your Ollama, vLLM, or local mock server",
  },
};

export function ProviderKeysPage({ config }: { config: GatewayConfig }) {
  const [items, setItems] = useState<ProviderKeyStatus[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [keyInputs, setKeyInputs] = useState<Record<string, string>>({});
  const [urlInputs, setUrlInputs] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await gatewayApi.listProviderKeys(config);
      setItems(data);
      const nextUrls: Record<string, string> = {};
      for (const item of data) {
        nextUrls[item.provider] = item.base_url || "";
      }
      setUrlInputs(nextUrls);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load provider keys");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [config.baseUrl, config.apiKey]);

  const handleSave = async (provider: string) => {
    const rawKey = (keyInputs[provider] || "").trim();
    if (!rawKey) {
      setError(`Enter an API key for ${PROVIDER_META[provider]?.label || provider} before saving.`);
      return;
    }
    setSaving(provider);
    setError(null);
    setNotice(null);
    try {
      await gatewayApi.saveProviderKey(config, provider, {
        api_key: rawKey,
        base_url: (urlInputs[provider] || "").trim() || null,
      });
      setKeyInputs((prev) => ({ ...prev, [provider]: "" }));
      setNotice(`Saved encrypted ${PROVIDER_META[provider]?.label || provider} API key.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save provider key");
    } finally {
      setSaving(null);
    }
  };

  const handleDelete = async (provider: string) => {
    setSaving(provider);
    setError(null);
    setNotice(null);
    try {
      await gatewayApi.deleteProviderKey(config, provider);
      setNotice(`Removed BYOK key for ${PROVIDER_META[provider]?.label || provider}.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to remove provider key");
    } finally {
      setSaving(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-white">Provider Keys (BYOK)</h1>
          <p className="text-sm text-slate-400">
            Connect your own LLM provider API keys once. Keys are encrypted with AES-256-GCM at rest
            and automatically used for all virtual keys in your workspace.
          </p>
        </div>
        <button
          onClick={() => void load()}
          disabled={loading}
          className="flex items-center gap-1.5 rounded-lg bg-surface-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-surface-700 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Refresh
        </button>
      </div>

      {notice && (
        <div className="flex items-center gap-2 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3 text-sm text-emerald-200">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          <span>{notice}</span>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-3 text-sm text-rose-200">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {items.map((item) => {
          const meta = PROVIDER_META[item.provider] || {
            label: item.provider,
            models: "",
            placeholder: "Enter API key",
            hint: "",
          };
          const isBusy = saving === item.provider;
          return (
            <div
              key={item.provider}
              className="flex flex-col justify-between rounded-xl border border-slate-800 bg-surface-900 p-5"
            >
              <div>
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2 text-base font-semibold text-white">
                      <Cloud className="h-4 w-4 text-indigo-400" />
                      {meta.label}
                    </div>
                    <div className="mt-1 font-mono text-[11px] text-slate-400">{meta.models}</div>
                  </div>
                  <StatusBadge status={item} />
                </div>

                <div className="mt-4 space-y-3">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-300">
                      API Key {item.key_hint ? `(Current: ${item.key_hint})` : ""}
                    </label>
                    <input
                      type="password"
                      value={keyInputs[item.provider] || ""}
                      onChange={(e) =>
                        setKeyInputs((prev) => ({ ...prev, [item.provider]: e.target.value }))
                      }
                      placeholder={meta.placeholder}
                      className="w-full rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 font-mono text-xs text-white focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-xs font-medium text-slate-400">
                      Custom Base URL <span className="text-slate-500">(optional override)</span>
                    </label>
                    <input
                      type="url"
                      value={urlInputs[item.provider] || ""}
                      onChange={(e) =>
                        setUrlInputs((prev) => ({ ...prev, [item.provider]: e.target.value }))
                      }
                      placeholder={item.default_base_url}
                      className="w-full rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 font-mono text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
                    />
                  </div>
                </div>
              </div>

              <div className="mt-4 flex items-center justify-between gap-2 border-t border-slate-800/80 pt-4">
                <span className="flex items-center gap-1.5 text-[11px] text-slate-400">
                  <Lock className="h-3 w-3 text-emerald-400" />
                  {meta.hint}
                </span>
                <div className="flex shrink-0 items-center gap-2">
                  {item.source === "byok" && (
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => void handleDelete(item.provider)}
                      className="flex items-center gap-1 rounded-lg border border-rose-500/40 bg-rose-500/10 px-2.5 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-50"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      Remove
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => void handleSave(item.provider)}
                    className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
                  >
                    <KeyRound className="h-3.5 w-3.5" />
                    {isBusy ? "Saving..." : item.source === "byok" ? "Update Key" : "Save Key"}
                  </button>
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function StatusBadge({ status }: { status: ProviderKeyStatus }) {
  if (status.source === "byok") {
    return (
      <span className="shrink-0 rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-0.5 font-mono text-[11px] font-medium text-emerald-300">
        BYOK {status.key_hint}
      </span>
    );
  }
  if (status.source === "platform") {
    return (
      <span className="shrink-0 rounded-full border border-sky-500/40 bg-sky-500/15 px-2.5 py-0.5 text-[11px] font-medium text-sky-300">
        Platform Default
      </span>
    );
  }
  return (
    <span className="shrink-0 rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-[11px] font-medium text-slate-400">
      Not Configured
    </span>
  );
}
