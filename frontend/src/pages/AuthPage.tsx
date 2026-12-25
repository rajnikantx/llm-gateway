import { useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Loader2, Lock, Moon, Sun } from "lucide-react";
import { AuthResponse, gatewayApi } from "../api/client";

declare global {
  interface Window {
    google?: {
      accounts: {
        id: {
          initialize: (options: {
            client_id: string;
            callback: (response: { credential?: string }) => void;
            auto_select?: boolean;
          }) => void;
          renderButton: (
            parent: HTMLElement,
            options: {
              type?: "standard" | "icon";
              theme?: "outline" | "filled_blue" | "filled_black";
              size?: "large" | "medium" | "small";
              text?: "signin_with" | "signup_with" | "continue_with" | "signin";
              shape?: "rectangular" | "pill" | "circle" | "square";
              width?: number;
            }
          ) => void;
        };
      };
    };
  }
}

const GSI_SCRIPT_ID = "google-identity-services-sdk";

function loadGoogleIdentityScript(): Promise<void> {
  if (typeof window === "undefined") return Promise.resolve();
  if (window.google?.accounts?.id) return Promise.resolve();

  const existing = document.getElementById(GSI_SCRIPT_ID) as HTMLScriptElement | null;
  if (existing) {
    return new Promise((resolve, reject) => {
      existing.addEventListener("load", () => resolve(), { once: true });
      existing.addEventListener("error", () => reject(new Error("Failed to load Google Sign-In")), {
        once: true,
      });
    });
  }

  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.id = GSI_SCRIPT_ID;
    script.src = "https://accounts.google.com/gsi/client";
    script.async = true;
    script.defer = true;
    script.onload = () => resolve();
    script.onerror = () => reject(new Error("Failed to load Google Sign-In"));
    document.head.appendChild(script);
  });
}

interface AuthPageProps {
  baseUrl: string;
  onBaseUrlChange: (url: string) => void;
  onAuthenticated: (auth: AuthResponse) => void;
  theme: "dark" | "light";
  onToggleTheme: () => void;
}

export function AuthPage({
  baseUrl,
  onBaseUrlChange,
  onAuthenticated,
  theme,
  onToggleTheme,
}: AuthPageProps) {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const [name, setName] = useState("");
  const [orgName, setOrgName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [loading, setLoading] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);
  const [googleClientId, setGoogleClientId] = useState<string | null>(
    (import.meta.env.VITE_GOOGLE_CLIENT_ID as string | undefined)?.trim() || null
  );
  const [error, setError] = useState<string | null>(null);
  const googleBtnRef = useRef<HTMLDivElement | null>(null);
  const onAuthRef = useRef(onAuthenticated);
  const baseUrlRef = useRef(baseUrl);
  onAuthRef.current = onAuthenticated;
  baseUrlRef.current = baseUrl;

  useEffect(() => {
    let active = true;
    const envClientId =
      (import.meta.env.VITE_GOOGLE_CLIENT_ID as string | undefined)?.trim() || null;
    gatewayApi
      .authConfig(baseUrl)
      .then((cfg) => {
        if (!active) return;
        setGoogleClientId(cfg.google_client_id || envClientId);
      })
      .catch(() => {
        if (!active) return;
        setGoogleClientId(envClientId);
      });
    return () => {
      active = false;
    };
  }, [baseUrl]);

  useEffect(() => {
    if (!googleClientId || !googleBtnRef.current) return;
    let cancelled = false;

    void loadGoogleIdentityScript()
      .then(() => {
        if (cancelled || !googleBtnRef.current || !window.google?.accounts?.id) return;
        window.google.accounts.id.initialize({
          client_id: googleClientId,
          callback: (response) => {
            if (!response.credential) {
              setError("Google sign-in did not return a valid credential.");
              return;
            }
            setError(null);
            setGoogleLoading(true);
            void gatewayApi
              .googleLogin(baseUrlRef.current, response.credential)
              .then((authRes) => {
                onAuthRef.current(authRes);
              })
              .catch((err) => {
                setError(err instanceof Error ? err.message : "Google sign-in failed");
              })
              .finally(() => {
                setGoogleLoading(false);
              });
          },
        });

        googleBtnRef.current.innerHTML = "";
        const width = Math.min(340, Math.max(240, googleBtnRef.current.offsetWidth || 340));
        window.google.accounts.id.renderButton(googleBtnRef.current, {
          type: "standard",
          theme: theme === "dark" ? "filled_black" : "outline",
          size: "large",
          text: mode === "signup" ? "signup_with" : "continue_with",
          shape: "rectangular",
          width,
        });
      })
      .catch(() => {
        // Keep email/password form available even if Google SDK is unreachable
      });

    return () => {
      cancelled = true;
    };
  }, [googleClientId, theme, mode]);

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
    <div className="bg-devops-grid relative flex min-h-screen flex-col items-center justify-center bg-surface-950 px-4 py-10 text-zinc-100">
      <button
        type="button"
        onClick={onToggleTheme}
        title={theme === "dark" ? "Switch to Light theme" : "Switch to Dark theme"}
        className="absolute right-5 top-5 flex items-center gap-1.5 rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1.5 text-xs font-medium text-zinc-300 transition hover:bg-zinc-800 hover:text-zinc-100"
      >
        {theme === "dark" ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
        <span>{theme === "dark" ? "Light" : "Dark"}</span>
      </button>
      <div className="w-full max-w-sm">
        <div className="mb-6 flex flex-col items-center text-center">
          <img
            src="/favicon.svg"
            alt="LLM Gateway"
            className="mb-3 h-10 w-10 rounded-lg"
          />
          <h1 className="text-lg font-semibold tracking-tight text-zinc-100">
            LLM Gateway Console
          </h1>
          <p className="mt-1 text-xs text-zinc-400">
            Multi-provider inference proxy, BYOK vault, and cost control plane
          </p>
        </div>

        <div className="rounded-lg border border-zinc-800 bg-surface-900 p-5">
          <div className="mb-5 grid grid-cols-2 rounded-md border border-zinc-800 bg-surface-950 p-0.5 text-xs font-medium">
            <button
              type="button"
              onClick={() => {
                setMode("login");
                setError(null);
              }}
              className={`rounded py-1.5 transition ${
                mode === "login"
                  ? "bg-zinc-800 text-zinc-100"
                  : "text-zinc-500 hover:text-zinc-300"
              }`}
            >
              Sign in
            </button>
            <button
              type="button"
              onClick={() => {
                setMode("signup");
                setError(null);
              }}
              className={`rounded py-1.5 transition ${
                mode === "signup"
                  ? "bg-zinc-800 text-zinc-100"
                  : "text-zinc-500 hover:text-zinc-300"
              }`}
            >
              Create account
            </button>
          </div>

          {error && (
            <div className="mb-4 rounded-md border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-300">
              {error}
            </div>
          )}

          {googleClientId && (
            <div className="mb-4">
              {googleLoading && (
                <div className="flex h-[40px] w-full items-center justify-center gap-2 rounded-md border border-zinc-700 bg-surface-950 text-xs font-medium text-zinc-200">
                  <Loader2 className="h-4 w-4 animate-spin text-zinc-200" />
                  <span>Signing in with Google...</span>
                </div>
              )}
              <div
                ref={googleBtnRef}
                style={{ colorScheme: "light" }}
                className={
                  googleLoading
                    ? "hidden"
                    : "flex min-h-[40px] w-full items-center justify-center overflow-hidden rounded"
                }
              />
              <div className="mt-4 flex items-center gap-3">
                <div className="h-px flex-1 bg-zinc-800" />
                <span className="text-[10px] font-medium uppercase tracking-wider text-zinc-500">
                  or continue with email
                </span>
                <div className="h-px flex-1 bg-zinc-800" />
              </div>
            </div>
          )}

          <form onSubmit={(e) => void handleSubmit(e)} className="space-y-3.5">
            {mode === "signup" && (
              <>
                <div>
                  <label className="mb-1 block text-xs font-medium text-zinc-300">Full name</label>
                  <input
                    type="text"
                    required
                    minLength={2}
                    placeholder="Alex Morgan"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    className="w-full rounded-md border border-zinc-800 bg-surface-950 px-3 py-2 text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-zinc-300">
                    Workspace name <span className="text-zinc-500">(optional)</span>
                  </label>
                  <input
                    type="text"
                    placeholder="acme-platform"
                    value={orgName}
                    onChange={(e) => setOrgName(e.target.value)}
                    className="w-full rounded-md border border-zinc-800 bg-surface-950 px-3 py-2 text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
                  />
                </div>
              </>
            )}

            <div>
              <label className="mb-1 block text-xs font-medium text-zinc-300">Email</label>
              <input
                type="email"
                required
                placeholder="ops@company.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full rounded-md border border-zinc-800 bg-surface-950 px-3 py-2 text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
              />
            </div>

            <div>
              <label className="mb-1 block text-xs font-medium text-zinc-300">Password</label>
              <input
                type="password"
                required
                minLength={mode === "signup" ? 8 : 1}
                placeholder={mode === "signup" ? "Minimum 8 characters" : "••••••••"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                className="w-full rounded-md border border-zinc-800 bg-surface-950 px-3 py-2 text-xs text-zinc-100 placeholder:text-zinc-600 focus:border-zinc-500 focus:outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={loading || googleLoading}
              className="mt-1 flex w-full items-center justify-center gap-2 rounded-md bg-zinc-100 py-2 text-xs font-semibold text-zinc-950 transition hover:bg-white disabled:opacity-60"
            >
              {loading && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              <span>
                {loading
                  ? mode === "signup"
                    ? "Creating workspace..."
                    : "Signing in..."
                  : mode === "signup"
                  ? "Create workspace"
                  : "Sign in"}
              </span>
            </button>
          </form>

          <div className="mt-4 border-t border-zinc-800/80 pt-3">
            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="flex w-full items-center justify-between text-[11px] text-zinc-500 transition hover:text-zinc-300"
            >
              <span className="flex items-center gap-1">
                {showAdvanced ? (
                  <ChevronDown className="h-3 w-3" />
                ) : (
                  <ChevronRight className="h-3 w-3" />
                )}
                Control plane endpoint
              </span>
              <span className="max-w-[170px] truncate font-mono text-[10px] text-zinc-400">
                {baseUrl.replace(/^https?:\/\//, "")}
              </span>
            </button>
            {showAdvanced && (
              <input
                type="url"
                value={baseUrl}
                onChange={(e) => onBaseUrlChange(e.target.value)}
                placeholder="https://your-gateway-api.onrender.com"
                className="mt-2 w-full rounded-md border border-zinc-800 bg-surface-950 px-2.5 py-1.5 font-mono text-[11px] text-zinc-200 focus:border-zinc-500 focus:outline-none"
              />
            )}
          </div>
        </div>

        <div className="mt-4 flex items-center justify-center gap-1.5 text-[11px] text-zinc-500">
          <Lock className="h-3 w-3 text-zinc-500" />
          <span>AES-256-GCM encrypted BYOK · Multi-provider /v1 proxy</span>
        </div>
      </div>
    </div>
  );
}
