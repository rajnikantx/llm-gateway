import { useEffect, useState } from "react";
import {
  BarChart3,
  Check,
  Cloud,
  Copy,
  KeyRound,
  LogOut,
  Moon,
  Network,
  ScrollText,
  Server,
  Shield,
  Sun,
  Terminal,
} from "lucide-react";
import { AuthResponse, GatewayConfig, OrgInfo, UserSummary, gatewayApi } from "./api/client";
import { AuthPage } from "./pages/AuthPage";
import { GuardrailsPage } from "./pages/GuardrailsPage";
import { KeysPage } from "./pages/KeysPage";
import { LogsPage } from "./pages/LogsPage";
import { OverviewPage } from "./pages/OverviewPage";
import { PlaygroundPage } from "./pages/PlaygroundPage";
import { ProviderKeysPage } from "./pages/ProviderKeysPage";
import { RoutingPage } from "./pages/RoutingPage";

type TabId =
  | "overview"
  | "providers"
  | "keys"
  | "playground"
  | "routing"
  | "guardrails"
  | "logs";

interface NavItem {
  id: TabId;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
}

const NAV_GROUPS: { group: string; items: NavItem[] }[] = [
  {
    group: "Observe",
    items: [
      { id: "overview", label: "Overview", icon: BarChart3 },
      { id: "logs", label: "Audit Logs", icon: ScrollText },
    ],
  },
  {
    group: "Access",
    items: [
      { id: "providers", label: "Provider Keys", icon: Cloud },
      { id: "keys", label: "Virtual Keys", icon: KeyRound },
    ],
  },
  {
    group: "Traffic & Safety",
    items: [
      { id: "routing", label: "Routing & Health", icon: Network },
      { id: "guardrails", label: "Guardrails", icon: Shield },
    ],
  },
  {
    group: "Tools",
    items: [{ id: "playground", label: "Live Playground", icon: Terminal }],
  },
];

const ALL_NAV_ITEMS: NavItem[] = NAV_GROUPS.flatMap((g) => g.items);

const DEFAULT_BASE_URL =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) || "http://127.0.0.1:8000";

export default function App() {
  const [tab, setTab] = useState<TabId>("overview");
  const [baseUrl, setBaseUrl] = useState(
    () => sessionStorage.getItem("lgw_base_url") || DEFAULT_BASE_URL
  );
  const [authToken, setAuthToken] = useState(() => sessionStorage.getItem("lgw_jwt") || "");
  const [playgroundKey, setPlaygroundKey] = useState(
    () => sessionStorage.getItem("lgw_playground_key") || ""
  );
  const [user, setUser] = useState<UserSummary | null>(null);
  const [org, setOrg] = useState<OrgInfo | null>(null);
  const [checkingAuth, setCheckingAuth] = useState(() => Boolean(sessionStorage.getItem("lgw_jwt")));
  const [status, setStatus] = useState<"checking" | "online" | "offline">("checking");
  const [profile, setProfile] = useState<string>("");
  const [copiedEndpoint, setCopiedEndpoint] = useState(false);
  const [confirmSignOut, setConfirmSignOut] = useState(false);
  const [theme, setTheme] = useState<"dark" | "light">(() =>
    localStorage.getItem("lgw_theme") === "light" ? "light" : "dark"
  );

  const config: GatewayConfig = { baseUrl, apiKey: authToken };
  const endpointUrl = `${baseUrl.replace(/\/$/, "")}/v1`;

  useEffect(() => {
    const root = document.documentElement;
    if (theme === "light") {
      root.classList.add("light");
      root.classList.remove("dark");
    } else {
      root.classList.add("dark");
      root.classList.remove("light");
    }
    localStorage.setItem("lgw_theme", theme);
  }, [theme]);

  const toggleTheme = () => setTheme((prev) => (prev === "dark" ? "light" : "dark"));

  useEffect(() => {
    sessionStorage.setItem("lgw_base_url", baseUrl);
  }, [baseUrl]);

  useEffect(() => {
    if (authToken) {
      sessionStorage.setItem("lgw_jwt", authToken);
    } else {
      sessionStorage.removeItem("lgw_jwt");
    }
  }, [authToken]);

  useEffect(() => {
    if (playgroundKey) {
      sessionStorage.setItem("lgw_playground_key", playgroundKey);
    } else {
      sessionStorage.removeItem("lgw_playground_key");
    }
  }, [playgroundKey]);

  useEffect(() => {
    let active = true;
    setStatus("checking");
    gatewayApi
      .healthLive({ baseUrl, apiKey: "" })
      .then((res) => {
        if (!active) return;
        setStatus(res.status === "ok" ? "online" : "offline");
        setProfile(res.profile);
      })
      .catch(() => {
        if (active) setStatus("offline");
      });
    return () => {
      active = false;
    };
  }, [baseUrl]);

  useEffect(() => {
    if (!authToken) {
      setUser(null);
      setOrg(null);
      setCheckingAuth(false);
      return;
    }
    if (user && org) {
      setCheckingAuth(false);
      return;
    }
    let active = true;
    setCheckingAuth(true);
    gatewayApi
      .me({ baseUrl, apiKey: authToken })
      .then((res) => {
        if (!active) return;
        setUser(res.user);
        setOrg(res.org);
      })
      .catch(() => {
        if (!active) return;
        setAuthToken("");
        setUser(null);
        setOrg(null);
      })
      .finally(() => {
        if (active) setCheckingAuth(false);
      });
    return () => {
      active = false;
    };
  }, [authToken, baseUrl]);

  const handleAuthenticated = (res: AuthResponse) => {
    setAuthToken(res.access_token);
    setUser(res.user);
    setOrg(res.org);
    if (res.starter_api_key) {
      setPlaygroundKey(res.starter_api_key);
      setTab("providers");
    } else {
      setTab("overview");
    }
  };

  const handleSignOut = () => {
    setConfirmSignOut(false);
    setAuthToken("");
    setUser(null);
    setOrg(null);
    setPlaygroundKey("");
  };

  useEffect(() => {
    if (!confirmSignOut) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setConfirmSignOut(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirmSignOut]);

  const handleCopyEndpoint = () => {
    void navigator.clipboard.writeText(endpointUrl);
    setCopiedEndpoint(true);
    setTimeout(() => setCopiedEndpoint(false), 1800);
  };

  if (checkingAuth) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-surface-950 font-mono text-xs text-zinc-500">
        Connecting to control plane...
      </div>
    );
  }

  if (!authToken || !user) {
    return (
      <AuthPage
        baseUrl={baseUrl}
        onBaseUrlChange={setBaseUrl}
        onAuthenticated={handleAuthenticated}
        theme={theme}
        onToggleTheme={toggleTheme}
      />
    );
  }

  const activeNav = ALL_NAV_ITEMS.find((i) => i.id === tab);

  return (
    <div className="flex h-screen overflow-hidden bg-surface-950 text-zinc-100">
      <aside className="hidden h-screen w-60 shrink-0 flex-col border-r border-zinc-800/80 bg-surface-900 md:flex">
        <div className="flex shrink-0 items-center gap-2.5 border-b border-zinc-800/80 px-4 py-3">
          <div className="flex h-7 w-7 items-center justify-center rounded-md border border-zinc-700 bg-zinc-900 text-zinc-100">
            <Server className="h-3.5 w-3.5" />
          </div>
          <div className="leading-tight">
            <div className="text-[13px] font-semibold tracking-tight text-zinc-100">
              LLM Gateway
            </div>
            <div className="font-mono text-[10px] text-zinc-500">control-plane</div>
          </div>
        </div>

        <nav className="flex-1 space-y-5 overflow-hidden px-3 py-4">
          {NAV_GROUPS.map(({ group, items }) => (
            <div key={group}>
              <div className="mb-1.5 px-2 text-[10px] font-medium uppercase tracking-wider text-zinc-500">
                {group}
              </div>
              <div className="space-y-0.5">
                {items.map(({ id, label, icon: Icon }) => {
                  const active = tab === id;
                  return (
                    <button
                      key={id}
                      onClick={() => setTab(id)}
                      className={`flex w-full items-center gap-2.5 rounded-md px-2.5 py-1.5 text-[13px] font-medium transition ${
                        active
                          ? "bg-zinc-800 text-zinc-100"
                          : "text-zinc-400 hover:bg-zinc-800/50 hover:text-zinc-200"
                      }`}
                    >
                      <Icon
                        className={`h-3.5 w-3.5 ${active ? "text-zinc-100" : "text-zinc-500"}`}
                      />
                      {label}
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </nav>

        <div className="shrink-0 space-y-2.5 border-t border-zinc-800/80 p-3">
          <div className="rounded-md border border-zinc-800 bg-surface-950 px-2.5 py-2 text-[11px]">
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5 font-medium text-zinc-300">
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    status === "online"
                      ? "bg-emerald-400"
                      : status === "checking"
                      ? "bg-amber-400"
                      : "bg-red-500"
                  }`}
                />
                {status === "online"
                  ? "Operational"
                  : status === "checking"
                  ? "Checking..."
                  : "Offline"}
              </span>
              {profile && (
                <span className="rounded bg-zinc-800 px-1.5 py-0.5 font-mono text-[10px] text-zinc-400">
                  {profile}
                </span>
              )}
            </div>
            <div className="mt-1.5 flex items-center justify-between gap-1.5 rounded border border-zinc-800/80 bg-surface-900 px-1.5 py-1">
              <code
                title={endpointUrl}
                className="truncate font-mono text-[10px] text-zinc-400"
              >
                {endpointUrl.replace(/^https?:\/\//, "")}
              </code>
              <button
                type="button"
                onClick={handleCopyEndpoint}
                title="Copy Base URL"
                className="shrink-0 rounded p-0.5 text-zinc-500 transition hover:bg-zinc-800 hover:text-zinc-200"
              >
                {copiedEndpoint ? (
                  <Check className="h-3 w-3 text-emerald-400" />
                ) : (
                  <Copy className="h-3 w-3" />
                )}
              </button>
            </div>
          </div>

          <div className="flex items-center justify-between gap-2 rounded-md border border-zinc-800/80 bg-surface-950/60 px-2.5 py-2">
            <div className="min-w-0">
              <div className="truncate text-xs font-medium leading-tight text-zinc-200">
                {user.name}
              </div>
              <div className="truncate font-mono text-[10px] text-zinc-500">{user.email}</div>
            </div>
            <button
              type="button"
              onClick={() => setConfirmSignOut(true)}
              title="Sign out"
              aria-label="Sign out"
              className="flex shrink-0 items-center justify-center rounded-md border border-zinc-800 bg-surface-900 p-1.5 text-zinc-400 transition hover:border-zinc-700 hover:bg-zinc-800 hover:text-zinc-100"
            >
              <LogOut className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-zinc-800/80 bg-surface-950/95 px-5 py-2.5">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-zinc-100">{org?.name || "Workspace"}</span>
            <span className="text-zinc-700">/</span>
            <span className="text-xs text-zinc-400">{activeNav?.label}</span>
          </div>

          <div className="flex items-center gap-2">
            <div className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1">
              <span className="text-[10px] uppercase tracking-wider text-zinc-500">Base URL</span>
              <code className="max-w-[200px] truncate font-mono text-[11px] text-zinc-300 sm:max-w-none">
                {endpointUrl}
              </code>
              <button
                type="button"
                onClick={handleCopyEndpoint}
                title="Copy Data Plane Base URL"
                className="ml-1 flex items-center gap-1 rounded border border-zinc-800 bg-surface-950 px-1.5 py-0.5 text-[10px] font-medium text-zinc-400 transition hover:border-zinc-700 hover:text-zinc-100"
              >
                {copiedEndpoint ? (
                  <>
                    <Check className="h-3 w-3 text-emerald-400" />
                    <span className="text-emerald-400">Copied</span>
                  </>
                ) : (
                  <>
                    <Copy className="h-3 w-3" />
                    <span>Copy</span>
                  </>
                )}
              </button>
            </div>

            <button
              type="button"
              onClick={toggleTheme}
              title={theme === "dark" ? "Switch to Light theme" : "Switch to Dark theme"}
              className="flex items-center gap-1.5 rounded-md border border-zinc-800 bg-surface-900 px-2.5 py-1 text-xs font-medium text-zinc-300 transition hover:bg-zinc-800 hover:text-zinc-100"
            >
              {theme === "dark" ? (
                <>
                  <Sun className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">Light</span>
                </>
              ) : (
                <>
                  <Moon className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">Dark</span>
                </>
              )}
            </button>

            <button
              type="button"
              onClick={() => setConfirmSignOut(true)}
              title="Sign out"
              aria-label="Sign out"
              className="flex items-center justify-center rounded-md border border-zinc-800 bg-surface-900 p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100 md:hidden"
            >
              <LogOut className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="flex w-full flex-wrap gap-1 border-t border-zinc-800/80 pt-2 md:hidden">
            {ALL_NAV_ITEMS.map(({ id, label }) => (
              <button
                key={id}
                onClick={() => setTab(id)}
                className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                  tab === id
                    ? "bg-zinc-800 text-zinc-100"
                    : "text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </header>

        <main className="flex-1 overflow-y-auto">
          <div className="mx-auto w-full max-w-7xl space-y-5 p-5 sm:p-6">
            {tab === "overview" && <OverviewPage config={config} theme={theme} />}
            {tab === "providers" && <ProviderKeysPage config={config} />}
            {tab === "keys" && (
              <KeysPage
                config={config}
                onUseInPlayground={(k) => {
                  setPlaygroundKey(k);
                  setTab("playground");
                }}
              />
            )}
            {tab === "playground" && (
              <PlaygroundPage
                baseUrl={baseUrl}
                virtualKey={playgroundKey}
                onVirtualKeyChange={setPlaygroundKey}
              />
            )}
            {tab === "routing" && <RoutingPage config={config} />}
            {tab === "guardrails" && <GuardrailsPage config={config} />}
            {tab === "logs" && <LogsPage config={config} />}
          </div>
        </main>
      </div>

      {confirmSignOut && (
        <div
          onClick={() => setConfirmSignOut(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 px-4 backdrop-blur-[2px]"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-xs rounded-lg border border-zinc-800 bg-surface-900 p-5 shadow-xl"
          >
            <h2 className="text-sm font-semibold text-zinc-100">Sign out?</h2>
            <p className="mt-1.5 text-xs leading-relaxed text-zinc-400">
              Are you sure you want to sign out of{" "}
              <span className="font-medium text-zinc-200">{org?.name || "your workspace"}</span>?
            </p>
            <div className="mt-4 flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setConfirmSignOut(false)}
                className="rounded-md border border-zinc-800 bg-surface-950 px-3 py-1.5 text-xs font-medium text-zinc-300 transition hover:bg-zinc-800 hover:text-zinc-100"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleSignOut}
                className="rounded-md bg-red-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-red-500"
              >
                Sign out
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
