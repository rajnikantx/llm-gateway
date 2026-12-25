import { useEffect, useState } from "react";
import { CheckCircle2, Lock, RefreshCw, Trash2 } from "lucide-react";
import { GatewayConfig, ProviderKeyStatus, gatewayApi } from "../api/client";

const PROVIDER_META: Record<
  string,
  { label: string; models: string; placeholder: string; hint: string }
> = {
  openai: {
    label: "OpenAI",
    models: "gpt-4o · gpt-4o-mini · o3-mini · text-embedding-3-small",
    placeholder: "sk-proj-...",
    hint: "platform.openai.com/api-keys",
  },
  anthropic: {
    label: "Anthropic",
    models: "claude-3-7-sonnet-latest · claude-3-5-sonnet-latest · claude-3-5-haiku-latest",
    placeholder: "sk-ant-...",
    hint: "console.anthropic.com/settings/keys",
  },
  gemini: {
    label: "Google Gemini",
    models: "gemini-2.5-pro · gemini-2.5-flash · gemini-2.0-flash",
    placeholder: "AIza...",
    hint: "aistudio.google.com/apikey",
  },
  groq: {
    label: "Groq",
    models: "llama-3.3-70b-versatile · llama-3.1-8b-instant · mixtral-8x7b-32768",
    placeholder: "gsk_...",
    hint: "console.groq.com/keys",
  },
  local: {
    label: "Local / Custom OpenAI-Compatible",
    models: "local/llama3.2 · local/qwen2.5:7b · local/nomic-embed-text",
    placeholder: "local (or bearer token)",
    hint: "Ollama, vLLM, or self-hosted endpoint",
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
      setNotice(`Encrypted ${PROVIDER_META[provider]?.label || provider} key saved.`);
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
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-zinc-100">
            Provider Keys (BYOK)
          </h1>
          <p className="text-xs text-zinc-400">
            Upstream provider credentials encrypted at rest with AES-256-GCM and resolved server-side
            per workspace
          </p>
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

      {notice && (
        <div className="flex items-center gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-300">
          <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {error && (
        <div className="rounded-md border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-xs text-red-300">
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
              className="flex flex-col justify-between rounded-lg border border-zinc-800 bg-surface-900 p-4"
            >
              <div>
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-sm font-semibold text-zinc-100">{meta.label}</div>
                    <div className="mt-0.5 truncate font-mono text-[11px] text-zinc-500">
                      {meta.models}
                    </div>
                  </div>
                  <StatusBadge status={item} />
                </div>

                <div className="mt-4 space-y-3">
                  <div>
                    <label className="mb-1 block text-[11px] font-medium text-zinc-400">
                      API Key{" "}
                      {item.key_hint && (
                        <span className="font-mono text-zinc-500">({item.key_hint})</span>
                      )}
                    </label>
                    <input
                      type="password"
                      value={keyInputs[item.provider] || ""}
                      onChange={(e) =>
                        setKeyInputs((prev) => ({ ...prev, [item.provider]: e.target.value }))
                      }
                      placeholder={meta.placeholder}
                      className="w-full rounded-md border border-zinc-800 bg-surface-950 px-3 py-1.5 font-mono text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[11px] font-medium text-zinc-500">
                      Custom Base URL (optional)
                    </label>
                    <input
                      type="url"
                      value={urlInputs[item.provider] || ""}
                      onChange={(e) =>
                        setUrlInputs((prev) => ({ ...prev, [item.provider]: e.target.value }))
                      }
                      placeholder={item.default_base_url}
                      className="w-full rounded-md border border-zinc-800 bg-surface-950 px-3 py-1.5 font-mono text-xs text-zinc-300 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
                    />
                  </div>
                </div>
              </div>

              <div className="mt-4 flex items-center justify-between gap-2 border-t border-zinc-800/80 pt-3">
                <span className="flex items-center gap-1.5 font-mono text-[10px] text-zinc-500">
                  <Lock className="h-3 w-3 text-zinc-500" />
                  {meta.hint}
                </span>
                <div className="flex shrink-0 items-center gap-2">
                  {item.source === "byok" && (
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => void handleDelete(item.provider)}
                      className="flex items-center gap-1 rounded-md border border-zinc-800 bg-surface-950 px-2.5 py-1.5 text-xs font-medium text-red-400 transition hover:border-red-500/40 hover:bg-red-500/10 disabled:opacity-50"
                    >
                      <Trash2 className="h-3 w-3" />
                      Remove
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => void handleSave(item.provider)}
                    className="rounded-md bg-zinc-100 px-3 py-1.5 text-xs font-semibold text-zinc-950 transition hover:bg-white disabled:opacity-50"
                  >
                    {isBusy ? "Saving..." : item.source === "byok" ? "Update" : "Save key"}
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
      <span className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 font-mono text-[11px] text-emerald-400">
        <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
        BYOK {status.key_hint}
      </span>
    );
  }
  if (status.source === "platform") {
    return (
      <span className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-zinc-700 bg-zinc-800/80 px-2 py-0.5 font-mono text-[11px] text-zinc-300">
        <span className="h-1.5 w-1.5 rounded-full bg-sky-400" />
        Platform
      </span>
    );
  }
  return (
    <span className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-zinc-800 bg-surface-950 px-2 py-0.5 font-mono text-[11px] text-zinc-500">
      <span className="h-1.5 w-1.5 rounded-full bg-zinc-600" />
      Unconfigured
    </span>
  );
}
