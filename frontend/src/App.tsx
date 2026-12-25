import { useEffect, useState } from "react";
import {
  Activity,
  BarChart3,
  Cpu,
  KeyRound,
  Network,
  ScrollText,
  Shield,
  Terminal,
} from "lucide-react";
import { GatewayConfig, gatewayApi } from "./api/client";
import { GuardrailsPage } from "./pages/GuardrailsPage";
import { KeysPage } from "./pages/KeysPage";
import { LogsPage } from "./pages/LogsPage";
import { OverviewPage } from "./pages/OverviewPage";
import { PlaygroundPage } from "./pages/PlaygroundPage";
import { RoutingPage } from "./pages/RoutingPage";

type TabId = "overview" | "playground" | "keys" | "routing" | "guardrails" | "logs";

const NAV_ITEMS: { id: TabId; label: string; icon: React.ComponentType<{ className?: string }> }[] =
  [
    { id: "overview", label: "Overview", icon: BarChart3 },
    { id: "playground", label: "Live Playground", icon: Terminal },
    { id: "keys", label: "Virtual Keys", icon: KeyRound },
    { id: "routing", label: "Routing & Health", icon: Network },
    { id: "guardrails", label: "Guardrails", icon: Shield },
    { id: "logs", label: "Audit Logs", icon: ScrollText },
  ];

const DEFAULT_BASE_URL =
  (import.meta.env.VITE_API_BASE_URL as string | undefined) || "http://localhost:8000";

export default function App() {
  const [tab, setTab] = useState<TabId>("overview");
  const [baseUrl, setBaseUrl] = useState(
    () => sessionStorage.getItem("lgw_base_url") || DEFAULT_BASE_URL
  );
  const [apiKey, setApiKey] = useState(() => sessionStorage.getItem("lgw_api_key") || "");
  const [status, setStatus] = useState<"checking" | "online" | "offline">("checking");
  const [profile, setProfile] = useState<string>("");

  const config: GatewayConfig = { baseUrl, apiKey };

  useEffect(() => {
    sessionStorage.setItem("lgw_base_url", baseUrl);
  }, [baseUrl]);

  useEffect(() => {
    sessionStorage.setItem("lgw_api_key", apiKey);
  }, [apiKey]);

  useEffect(() => {
    let active = true;
    setStatus("checking");
    gatewayApi
      .healthLive(config)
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

  return (
    <div className="flex min-h-screen bg-surface-950 text-slate-100">
      <aside className="hidden w-60 shrink-0 flex-col border-r border-slate-800 bg-surface-900 p-4 md:flex">
        <div className="mb-6 flex items-center gap-2.5 px-2">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600">
            <Cpu className="h-4 w-4 text-white" />
          </div>
          <div>
            <div className="text-sm font-bold text-white">LLM Gateway</div>
            <div className="text-[11px] text-slate-400">Control Plane v0.1</div>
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

        <div className="mt-auto rounded-lg border border-slate-800 bg-surface-950 p-3 text-xs">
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
        </div>
      </aside>

      <div className="flex flex-1 flex-col">
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-surface-900/80 px-6 py-3 backdrop-blur">
          <div className="flex flex-1 flex-wrap items-center gap-3">
            <input
              type="url"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="Gateway Base URL (http://localhost:8000)"
              className="w-64 rounded-lg border border-slate-700 bg-surface-950 px-3 py-1.5 font-mono text-xs text-slate-200"
            />
            <input
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="Paste Virtual Key (lgw_admin_* or lgw_live_*)"
              className="w-80 rounded-lg border border-slate-700 bg-surface-950 px-3 py-1.5 font-mono text-xs text-slate-200"
            />
          </div>
          <div className="flex gap-1 md:hidden">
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

        <main className="flex-1 p-6">
          {tab === "overview" && <OverviewPage config={config} />}
          {tab === "playground" && <PlaygroundPage config={config} />}
          {tab === "keys" && <KeysPage config={config} />}
          {tab === "routing" && <RoutingPage config={config} />}
          {tab === "guardrails" && <GuardrailsPage config={config} />}
          {tab === "logs" && <LogsPage config={config} />}
        </main>
      </div>
    </div>
  );
}
