export interface GatewayConfig {
  baseUrl: string;
  apiKey: string;
}

export interface UserSummary {
  id: string;
  email: string;
  name: string;
  role: string;
  org_id: string;
  created_at: string;
}

export interface OrgInfo {
  id: string;
  name: string;
  created_at: string;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  user: UserSummary;
  org: OrgInfo;
  starter_api_key?: string | null;
}

export interface ProviderKeyStatus {
  provider: string;
  configured: boolean;
  source: "byok" | "platform" | "none";
  key_hint: string | null;
  base_url: string | null;
  default_base_url: string;
  updated_at: string | null;
}

export interface AnalyticsSummary {
  hours: number;
  total_requests: number;
  error_requests: number;
  uptime_pct: number;
  total_cost_usd: number;
  total_saved_cost_usd: number;
  total_tokens: number;
  cache_hits_exact: number;
  cache_hits_semantic: number;
  cache_hit_rate_pct: number;
  guardrail_blocks: number;
  guardrail_redactions: number;
  avg_latency_ms: number;
  p95_latency_ms: number;
  avg_ttft_ms: number | null;
  p95_ttft_ms: number | null;
  by_provider: { provider: string; requests: number; cost_usd: number; avg_latency_ms: number }[];
  by_model: { provider: string; model: string; requests: number; tokens: number; cost_usd: number }[];
  by_key: {
    api_key_id: string;
    key_name: string;
    key_prefix: string;
    requests: number;
    tokens: number;
    cost_usd: number;
    saved_cost_usd: number;
    avg_latency_ms: number;
  }[];
  timeseries: {
    bucket: string;
    requests: number;
    cost_usd: number;
    saved_cost_usd: number;
    cache_hits: number;
  }[];
}

export interface KeySummary {
  id: string;
  org_id: string;
  team_id: string | null;
  name: string;
  key_prefix: string;
  role: string;
  scopes: string[];
  allowed_models: string[] | null;
  rpm_limit: number;
  tpm_limit: number;
  daily_budget_usd: string | null;
  monthly_budget_usd: string | null;
  is_active: boolean;
  expires_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

export interface KeyCreated extends KeySummary {
  api_key: string;
}

export interface ProviderHealth {
  provider: string;
  model: string;
  state: string;
  fail_count: number;
  opened_at_ms: number;
  ewma_ttft_ms: number | null;
  samples: number;
}

export interface RoutingPolicy {
  id: string;
  org_id: string;
  name: string;
  strategy: "direct" | "alias" | "latency" | "cost";
  aliases: Record<string, string[]>;
  fallback_chains: Record<string, string[]>;
  max_retries: number;
  timeout_ms: number;
}

export interface GuardrailPolicy {
  id: string;
  org_id: string;
  name: string;
  secrets_mode: "OFF" | "LOG_ONLY" | "REDACT" | "BLOCK";
  pii_mode: "OFF" | "LOG_ONLY" | "REDACT" | "BLOCK";
  pii_entities: string[];
  rehydrate_pii: boolean;
  injection_mode: "OFF" | "LOG_ONLY" | "BLOCK";
  injection_threshold: number;
  output_scan_enabled: boolean;
  on_ml_error: "FAIL_OPEN" | "FAIL_CLOSED";
}

export interface AuditLogItem {
  id: string;
  request_id: string;
  api_key_id: string;
  api_key_name: string | null;
  api_key_prefix: string | null;
  endpoint: string;
  requested_model: string;
  resolved_provider: string | null;
  resolved_model: string | null;
  is_stream: boolean;
  status_code: number;
  cache_status: string;
  fallback_count: number;
  guardrail_action: string | null;
  guardrail_reasons: string[] | null;
  total_tokens: number;
  cost_usd: string;
  saved_cost_usd: string;
  latency_ms: number;
  ttft_ms: number | null;
  redacted_prompt: string | null;
  redacted_response: string | null;
  error_code: string | null;
  created_at: string;
}

export interface PlaygroundTelemetry {
  requestId: string;
  provider: string;
  model: string;
  cacheStatus: string;
  fallbackCount: string;
  latencyMs: string;
  ttftMs?: string;
  costUsd: string;
  guardrailAction?: string;
  statusCode: number;
}

async function apiFetch<T>(
  cfg: GatewayConfig,
  path: string,
  init: RequestInit = {}
): Promise<T> {
  const url = `${cfg.baseUrl.replace(/\/$/, "")}${path}`;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init.headers as Record<string, string> | undefined),
  };
  if (cfg.apiKey) {
    headers["Authorization"] = `Bearer ${cfg.apiKey}`;
  }
  const resp = await fetch(url, { ...init, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const msg = data?.error?.message || `HTTP ${resp.status}`;
    throw new Error(msg);
  }
  return data as T;
}

export const gatewayApi = {
  healthLive: (cfg: GatewayConfig) =>
    apiFetch<{ status: string; version: string; profile: string }>(cfg, "/health/live"),
  authConfig: (baseUrl: string) =>
    apiFetch<{ google_oauth_enabled: boolean; google_client_id: string | null }>(
      { baseUrl, apiKey: "" },
      "/auth/config"
    ),
  signup: (
    baseUrl: string,
    body: { name: string; email: string; password: string; org_name?: string }
  ) =>
    apiFetch<AuthResponse>({ baseUrl, apiKey: "" }, "/auth/signup", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  login: (baseUrl: string, body: { email: string; password: string }) =>
    apiFetch<AuthResponse>({ baseUrl, apiKey: "" }, "/auth/login", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  googleLogin: (baseUrl: string, credential: string) =>
    apiFetch<AuthResponse>({ baseUrl, apiKey: "" }, "/auth/google", {
      method: "POST",
      body: JSON.stringify({ credential }),
    }),
  me: (cfg: GatewayConfig) => apiFetch<{ user: UserSummary; org: OrgInfo }>(cfg, "/auth/me"),
  listProviderKeys: (cfg: GatewayConfig) =>
    apiFetch<ProviderKeyStatus[]>(cfg, "/admin/v1/provider-keys"),
  saveProviderKey: (
    cfg: GatewayConfig,
    provider: string,
    body: { api_key: string; base_url?: string | null }
  ) =>
    apiFetch<ProviderKeyStatus>(cfg, `/admin/v1/provider-keys/${encodeURIComponent(provider)}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  deleteProviderKey: (cfg: GatewayConfig, provider: string) =>
    apiFetch<ProviderKeyStatus>(cfg, `/admin/v1/provider-keys/${encodeURIComponent(provider)}`, {
      method: "DELETE",
    }),
  analyticsSummary: (cfg: GatewayConfig, hours = 24) =>
    apiFetch<AnalyticsSummary>(cfg, `/admin/v1/analytics/summary?hours=${hours}`),
  listLogs: (
    cfg: GatewayConfig,
    params: {
      cache_status?: string;
      guardrail_action?: string;
      provider?: string;
      api_key_id?: string;
      limit?: number;
    }
  ) => {
    const q = new URLSearchParams();
    if (params.cache_status) q.set("cache_status", params.cache_status);
    if (params.guardrail_action) q.set("guardrail_action", params.guardrail_action);
    if (params.provider) q.set("provider", params.provider);
    if (params.api_key_id) q.set("api_key_id", params.api_key_id);
    if (params.limit) q.set("limit", String(params.limit));
    return apiFetch<AuditLogItem[]>(cfg, `/admin/v1/logs?${q.toString()}`);
  },
  listKeys: (cfg: GatewayConfig) => apiFetch<KeySummary[]>(cfg, "/admin/v1/keys"),
  createKey: (cfg: GatewayConfig, body: Record<string, unknown>) =>
    apiFetch<KeyCreated>(cfg, "/admin/v1/keys", { method: "POST", body: JSON.stringify(body) }),
  rotateKey: (cfg: GatewayConfig, keyId: string, graceSeconds = 3600) =>
    apiFetch<{ new_key: KeyCreated; old_key_expires_at: string }>(
      cfg,
      `/admin/v1/keys/${keyId}/rotate`,
      { method: "POST", body: JSON.stringify({ grace_period_seconds: graceSeconds }) }
    ),
  revokeKey: (cfg: GatewayConfig, keyId: string) =>
    apiFetch<{ id: string; status: string }>(cfg, `/admin/v1/keys/${keyId}`, { method: "DELETE" }),
  providersHealth: (cfg: GatewayConfig) =>
    apiFetch<ProviderHealth[]>(cfg, "/admin/v1/providers/health"),
  resetCircuit: (cfg: GatewayConfig, provider: string, model: string) =>
    apiFetch<{ state: string }>(
      cfg,
      `/admin/v1/providers/${encodeURIComponent(provider)}/${encodeURIComponent(model)}/circuit/reset`,
      { method: "POST" }
    ),
  listRoutingPolicies: (cfg: GatewayConfig) =>
    apiFetch<RoutingPolicy[]>(cfg, "/admin/v1/routing/policies"),
  createRoutingPolicy: (cfg: GatewayConfig, body: Record<string, unknown>) =>
    apiFetch<RoutingPolicy>(cfg, "/admin/v1/routing/policies", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listGuardrailPolicies: (cfg: GatewayConfig) =>
    apiFetch<GuardrailPolicy[]>(cfg, "/admin/v1/guardrails/policies"),
  createGuardrailPolicy: (cfg: GatewayConfig, body: Record<string, unknown>) =>
    apiFetch<GuardrailPolicy>(cfg, "/admin/v1/guardrails/policies", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  invalidateCache: (cfg: GatewayConfig, model?: string) =>
    apiFetch<{ exact_deleted: number; semantic_deleted: number }>(
      cfg,
      "/admin/v1/cache/invalidate",
      { method: "POST", body: JSON.stringify(model ? { model } : {}) }
    ),
};

export async function runPlaygroundChat(
  baseUrl: string,
  virtualKey: string,
  payload: {
    model: string;
    systemPrompt: string;
    userPrompt: string;
    temperature: number;
    stream: boolean;
    strategy?: string;
  },
  onToken: (delta: string) => void
): Promise<{ text: string; telemetry: PlaygroundTelemetry; error?: string }> {
  const url = `${baseUrl.replace(/\/$/, "")}/v1/chat/completions`;
  const messages: { role: string; content: string }[] = [];
  if (payload.systemPrompt.trim()) {
    messages.push({ role: "system", content: payload.systemPrompt.trim() });
  }
  messages.push({ role: "user", content: payload.userPrompt });

  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${virtualKey}`,
  };
  if (payload.strategy && payload.strategy !== "auto") {
    headers["X-Gateway-Strategy"] = payload.strategy;
  }

  const started = performance.now();
  const resp = await fetch(url, {
    method: "POST",
    headers,
    body: JSON.stringify({
      model: payload.model,
      messages,
      temperature: payload.temperature,
      stream: payload.stream,
    }),
  });

  const telemetry: PlaygroundTelemetry = {
    requestId: resp.headers.get("X-Gateway-Request-ID") || "-",
    provider: resp.headers.get("X-Gateway-Provider") || "-",
    model: resp.headers.get("X-Gateway-Model") || payload.model,
    cacheStatus: resp.headers.get("X-Gateway-Cache-Status") || "-",
    fallbackCount: resp.headers.get("X-Gateway-Fallback-Count") || "0",
    latencyMs:
      resp.headers.get("X-Gateway-Latency-Ms") || `${Math.round(performance.now() - started)}`,
    costUsd: resp.headers.get("X-Gateway-Cost-USD") || "0.000000",
    guardrailAction: resp.headers.get("X-Gateway-Guardrail-Action") || undefined,
    statusCode: resp.status,
  };

  if (!resp.ok) {
    const errJson = await resp.json().catch(() => ({}));
    return {
      text: "",
      telemetry,
      error: errJson?.error?.message || `HTTP ${resp.status}`,
    };
  }

  if (!payload.stream) {
    const data = await resp.json();
    const content = data?.choices?.[0]?.message?.content || "";
    onToken(content);
    return { text: content, telemetry };
  }

  const reader = resp.body?.getReader();
  if (!reader) return { text: "", telemetry };
  const decoder = new TextDecoder();
  let buffer = "";
  let fullText = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";

    for (const line of lines) {
      if (!line.startsWith("data:")) continue;
      const raw = line.slice(5).trim();
      if (!raw || raw === "[DONE]") continue;
      try {
        const parsed = JSON.parse(raw);
        if (parsed?.error?.message) {
          return { text: fullText, telemetry, error: parsed.error.message };
        }
        const delta = parsed?.choices?.[0]?.delta?.content;
        if (typeof delta === "string" && delta) {
          fullText += delta;
          onToken(delta);
        }
        if (parsed?.x_gateway) {
          telemetry.latencyMs = String(parsed.x_gateway.latency_ms ?? telemetry.latencyMs);
          if (parsed.x_gateway.ttft_ms != null) {
            telemetry.ttftMs = String(parsed.x_gateway.ttft_ms);
          }
          if (parsed.x_gateway.cost_usd != null) {
            telemetry.costUsd = Number(parsed.x_gateway.cost_usd).toFixed(6);
          }
        }
      } catch {
        // Ignore malformed SSE comment lines
      }
    }
  }

  return { text: fullText, telemetry };
}
