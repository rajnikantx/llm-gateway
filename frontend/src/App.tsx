import { useEffect, useState } from "react";
import {
  Activity,
  BarChart3,
  Building2,
  Cloud,
  Cpu,
  KeyRound,
  LogOut,
  Network,
  ScrollText,
  Shield,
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

const NAV_ITEMS: { id: TabId; label: string; icon: React.ComponentType<{ className?: string }> }[] =
  [
    { id: "overview", label: "Overview", icon: BarChart3 },
    { id: "providers", label: "Provider Keys (BYOK)", icon: Cloud },
    { id: "keys", label: "Virtual Keys", icon: KeyRound },
    { id: "playground", label: "Live Playground", icon: Terminal },
    { id: "routing", label: "Routing & Health", icon: Network },
    { id: "guardrails", label: "Guardrails", icon: Shield },
    { id: "logs", label: "Audit Logs", icon: ScrollText },
  ];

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

  const config: GatewayConfig = { baseUrl, apiKey: authToken };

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
    setAuthToken("");
    setUser(null);
    setOrg(null);
    setPlaygroundKey("");
  };

  if (checkingAuth) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-surface-950 text-sm text-slate-400">
        Loading workspace...
      </div>
    );
  }

  if (!authToken || !user) {
    return (
      <AuthPage
        baseUrl={baseUrl}
        onBaseUrlChange={setBaseUrl}
        onAuthenticated={handleAuthenticated}
      />
    );
  }

  return (
    <div className="flex min-h-screen bg-surface-950 text-slate-100">
      <aside className="hidden w-64 shrink-0 flex-col border-r border-slate-800 bg-surface-900 p-4 md:flex">
        <div className="mb-6 flex items-center gap-2.5 px-2">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600">
            <Cpu className="h-4 w-4 text-white" />
          </div>
          <div>
            <div className="text-sm font-bold text-white">LLM Gateway</div>
            <div className="text-[11px] text-slate-400">SaaS Control Plane</div>
          </div>
        </div>

        <nav className="space-y-1">
          {NAV_ITEMS.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition ${
                tab === id
                  ? "bg-indigo-600/20 text-indigo-300"
                  : "text-slate-400 hover:bg-surface-800 hover:text-slate-200"
              }`}
            >
              <Icon className="h-4 w-4" />
              {label}
            </button>
          ))}
        </nav>

        <div className="mt-auto space-y-2 rounded-lg border border-slate-800 bg-surface-950 p-3 text-xs">
          <div className="flex items-center gap-2 font-medium">
            <Activity
              className={`h-3.5 w-3.5 ${
                status === "online"
                  ? "text-emerald-400"
                  : status === "checking"
                  ? "text-amber-400"
                  : "text-rose-400"
              }`}
            />
            <span>
              {status === "online"
                ? `Connected (${profile || "live"})`
                : status === "checking"
                ? "Connecting..."
                : "Gateway Offline"}
            </span>
          </div>
          <div className="truncate font-mono text-[10px] text-slate-500">{baseUrl}/v1</div>
        </div>
      </aside>

      <div className="flex flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-surface-900/80 px-6 py-3 backdrop-blur">
          <div className="flex items-center gap-3">
            <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-surface-950 px-3 py-1.5 text-xs">
              <Building2 className="h-3.5 w-3.5 text-indigo-400" />
              <span className="font-semibold text-white">{org?.name || "Workspace"}</span>
            </div>
            <span className="hidden text-xs text-slate-400 sm:inline">
              Endpoint:{" "}
              <code className="rounded bg-surface-950 px-1.5 py-0.5 font-mono text-indigo-300">
                {baseUrl.replace(/\/$/, "")}/v1
              </code>
            </span>
          </div>

          <div className="flex items-center gap-3">
            <div className="text-right text-xs">
              <div className="font-medium text-white">{user.name}</div>
              <div className="text-[11px] text-slate-400">{user.email}</div>
            </div>
            <button
              onClick={handleSignOut}
              className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-surface-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-rose-500/50 hover:text-rose-200"
            >
              <LogOut className="h-3.5 w-3.5" />
              Sign Out
            </button>
          </div>

          <div className="flex w-full flex-wrap gap-1 md:hidden">
            {NAV_ITEMS.map(({ id, label }) => (
              <button
                key={id}
                onClick={() => setTab(id)}
                className={`rounded px-2 py-1 text-xs ${
                  tab === id ? "bg-indigo-600 text-white" : "bg-surface-800 text-slate-300"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </header>

        <main className="flex-1 space-y-6 p-6">
          {tab === "overview" && <OverviewPage config={config} />}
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
        </main>
      </div>
    </div>
  );
}
