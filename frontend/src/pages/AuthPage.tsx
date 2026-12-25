import { useState } from "react";
import { Cpu, KeyRound, Lock, Shield, Zap } from "lucide-react";
import { AuthResponse, gatewayApi } from "../api/client";

interface AuthPageProps {
  baseUrl: string;
  onBaseUrlChange: (url: string) => void;
  onAuthenticated: (auth: AuthResponse) => void;
}

export function AuthPage({ baseUrl, onBaseUrlChange, onAuthenticated }: AuthPageProps) {
  const [mode, setMode] = useState<"signup" | "login">("signup");
  const [name, setName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const res =
        mode === "signup"
          ? await gatewayApi.signup(baseUrl, {
              name: name.trim(),
              email: email.trim(),
              password,
              org_name: orgName.trim() || undefined,
            })
          : await gatewayApi.login(baseUrl, {
              email: email.trim(),
              password,
            });
      onAuthenticated(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-surface-950 px-4 py-10 text-slate-100">
      <div className="grid w-full max-w-4xl grid-cols-1 overflow-hidden rounded-2xl border border-slate-800 bg-surface-900 shadow-2xl md:grid-cols-2">
        <div className="flex flex-col justify-between bg-gradient-to-br from-indigo-950/80 via-surface-900 to-surface-950 p-8">
          <div>
            <div className="flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-600 shadow-lg shadow-indigo-600/30">
                <Cpu className="h-5 w-5 text-white" />
              </div>
              <div>
                <div className="text-lg font-bold text-white">LLM Gateway Cloud</div>
                <div className="text-xs text-indigo-300">OpenAI-Compatible Multi-Provider Proxy</div>
              </div>
            </div>

            <h1 className="mt-8 text-2xl font-bold leading-snug text-white">
              One Gateway URL. Every LLM Provider. Full Control.
            </h1>
            <p className="mt-3 text-sm text-slate-300">
              Connect your own OpenAI, Anthropic, Gemini, Groq, or Local API keys once, then issue
              safe virtual keys with budgets, rate limits, caching, and guardrails.
            </p>

            <div className="mt-8 space-y-4 text-xs text-slate-300">
              <Feature
                icon={<Lock className="h-4 w-4 text-emerald-400" />}
                title="Encrypted BYOK Vault (AES-256-GCM)"
                desc="Your provider API keys are encrypted at rest and never exposed to apps."
              />
              <Feature
                icon={<KeyRound className="h-4 w-4 text-indigo-400" />}
                title="Instant Virtual Keys & Budgets"
                desc="Mint scoped lgw_live_* keys with per-minute limits and daily USD caps."
              />
              <Feature
                icon={<Zap className="h-4 w-4 text-amber-400" />}
                title="Failover & Two-Tier Caching"
                desc="Zero-code provider failover, EWMA latency routing, and instant cache hits."
              />
              <Feature
                icon={<Shield className="h-4 w-4 text-sky-400" />}
                title="Built-in Guardrails & Audit Logs"
                desc="Automatic PII/secret redaction, prompt-injection defense, and cost analytics."
              />
            </div>
          </div>

          <div className="mt-8 border-t border-slate-800/80 pt-4 text-[11px] text-slate-400">
            Drop-in compatible with official OpenAI Python &amp; Node.js SDKs via{" "}
            <code className="font-mono text-indigo-300">base_url</code>.
          </div>
        </div>

        <div className="p-8">
          <div className="mb-6 flex rounded-lg border border-slate-800 bg-surface-950 p-1 text-sm">
            <button
              type="button"
              onClick={() => {
                setMode("signup");
                setError(null);
              }}
              className={`flex-1 rounded-md py-2 font-medium transition ${
                mode === "signup"
                  ? "bg-indigo-600 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Create Account
            </button>
            <button
              type="button"
              onClick={() => {
                setMode("login");
                setError(null);
              }}
              className={`flex-1 rounded-md py-2 font-medium transition ${
                mode === "login"
                  ? "bg-indigo-600 text-white"
                  : "text-slate-400 hover:text-slate-200"
              }`}
            >
              Sign In
            </button>
          </div>

          {error && (
            <div className="mb-4 rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200">
              {error}
            </div>
          )}

          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
            {mode === "signup" && (
              <>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">Full Name</label>
                  <input
                    type="text"
                    required
                    minLength={2}
                    placeholder="Rajnikant Kumar"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-300">
                    Workspace / Organization Name <span className="text-slate-500">(optional)</span>
                  </label>
                  <input
                    type="text"
                    placeholder="Acme AI"
                    value={orgName}
                    onChange={(e) => setOrgName(e.target.value)}
                    className="w-full rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
                  />
                </div>
              </>
            )}

            <div>
              <label className="mb-1 block text-xs font-medium text-slate-300">Email</label>
              <input
                type="email"
                required
                placeholder="you@company.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="mb-1 block text-xs font-medium text-slate-300">Password</label>
              <input
                type="password"
                required
                minLength={mode === "signup" ? 8 : 1}
                placeholder={mode === "signup" ? "Minimum 8 characters" : "Enter your password"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-surface-950 px-3 py-2 text-sm text-white focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={loading}
              className="w-full rounded-lg bg-indigo-600 py-2.5 text-sm font-semibold text-white transition hover:bg-indigo-500 disabled:opacity-50"
            >
              {loading
                ? mode === "signup"
                  ? "Creating Workspace..."
                  : "Signing In..."
                : mode === "signup"
                ? "Create Free Workspace"
                : "Sign In to Dashboard"}
            </button>
          </form>

          <div className="mt-6 border-t border-slate-800 pt-4">
            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="text-xs text-slate-400 hover:text-slate-200"
            >
              {showAdvanced ? "Hide" : "Configure"} Gateway API URL ({baseUrl})
            </button>
            {showAdvanced && (
              <input
                type="url"
                value={baseUrl}
                onChange={(e) => onBaseUrlChange(e.target.value)}
                placeholder="http://127.0.0.1:8000"
                className="mt-2 w-full rounded-lg border border-slate-700 bg-surface-950 px-3 py-1.5 font-mono text-xs text-slate-200 focus:border-indigo-500 focus:outline-none"
              />
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function Feature({
  icon,
  title,
  desc,
}: {
  icon: React.ReactNode;
  title: string;
  desc: string;
}) {
  return (
    <div className="flex items-start gap-3">
      <div className="mt-0.5 shrink-0">{icon}</div>
      <div>
        <div className="font-semibold text-white">{title}</div>
        <div className="text-slate-400">{desc}</div>
      </div>
    </div>
  );
}
