"""FastAPI application factory, middleware, and resource lifespan."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from gateway import __version__
from gateway.api.admin.analytics import router as admin_analytics_router
from gateway.api.admin.cache import router as admin_cache_router
from gateway.api.admin.guardrails import router as admin_guardrails_router
from gateway.api.admin.health import router as admin_providers_router
from gateway.api.admin.keys import router as admin_keys_router
from gateway.api.admin.orgs import router as admin_orgs_router
from gateway.api.admin.providers import router as admin_provider_keys_router
from gateway.api.admin.routing import router as admin_routing_router
from gateway.api.auth_routes import router as auth_router
from gateway.api.errors import register_exception_handlers
from gateway.api.health import router as health_router
from gateway.api.security import RequestBodySizeLimitMiddleware, SecurityHeadersMiddleware
from gateway.api.v1.chat import router as v1_chat_router
from gateway.api.v1.embeddings import router as v1_embeddings_router
from gateway.api.v1.models import router as v1_models_router
from gateway.auth.key_store import ApiKeyStore
from gateway.cache.exact import ExactCacheStore
from gateway.cache.manager import TwoTierCacheManager
from gateway.cache.semantic import SemanticCacheStore
from gateway.config import Settings, get_settings
from gateway.core.redis_client import RedisManager
from gateway.db.session import DatabaseManager
from gateway.guardrails.engine import GuardrailEngine
from gateway.observability.audit_writer import AsyncAuditWriter
from gateway.observability.logging import configure_logging, get_logger
from gateway.observability.metrics import GatewayMetrics
from gateway.observability.metrics import router as metrics_router
from gateway.observability.tracing import configure_tracing
from gateway.providers.credentials import ByokCredentialResolver
from gateway.providers.pricing import PricingCatalog
from gateway.providers.registry import ProviderRegistry
from gateway.ratelimit.budgets import SoftAlertDispatcher
from gateway.ratelimit.estimator import TokenEstimator
from gateway.ratelimit.limiter import DistributedRateLimiter
from gateway.routing.circuit_breaker import SharedCircuitBreaker
from gateway.routing.failover import FailoverExecutor
from gateway.routing.router import RoutingEngine
from gateway.workers.ml_pool import MLWorkerPool

logger = get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(
        log_level=resolved_settings.log_level,
        log_format=resolved_settings.log_format,
    )
    configure_tracing(resolved_settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db_manager = DatabaseManager(resolved_settings)
        redis_manager = RedisManager(resolved_settings)
        db_manager.init()
        redis_manager.init()

        http_client = httpx.AsyncClient(
            http2=True,
            timeout=httpx.Timeout(
                connect=resolved_settings.upstream_connect_timeout_seconds,
                read=resolved_settings.upstream_read_timeout_seconds,
                write=10.0,
                pool=5.0,
            ),
            limits=httpx.Limits(
                max_connections=200,
                max_keepalive_connections=50,
                keepalive_expiry=30.0,
            ),
        )

        app.state.settings = resolved_settings
        app.state.db = db_manager
        app.state.redis = redis_manager
        app.state.http_client = http_client
        app.state.key_store = ApiKeyStore(resolved_settings, db_manager, redis_manager)
        credential_resolver = ByokCredentialResolver(resolved_settings, db_manager)
        app.state.credential_resolver = credential_resolver
        app.state.provider_registry = ProviderRegistry(
            http_client, resolved_settings, credentials=credential_resolver
        )
        app.state.pricing_catalog = PricingCatalog()
        app.state.token_estimator = TokenEstimator()
        app.state.alert_dispatcher = SoftAlertDispatcher(redis_manager, http_client)
        app.state.rate_limiter = DistributedRateLimiter(
            resolved_settings, redis_manager, app.state.alert_dispatcher
        )
        app.state.circuit_breaker = SharedCircuitBreaker(redis_manager)
        app.state.routing_engine = RoutingEngine(
            app.state.provider_registry,
            app.state.pricing_catalog,
            app.state.circuit_breaker,
            db_manager,
        )
        app.state.failover_executor = FailoverExecutor(app.state.circuit_breaker)
        ml_pool = MLWorkerPool(resolved_settings)
        exact_cache = ExactCacheStore(redis_manager)
        semantic_cache = SemanticCacheStore(db_manager, ml_pool.embed_text)
        cache_manager = TwoTierCacheManager(exact_cache, semantic_cache)
        app.state.ml_pool = ml_pool
        app.state.cache_manager = cache_manager
        app.state.guardrail_engine = GuardrailEngine(
            resolved_settings, db_manager, redis_manager, ml_pool
        )
        metrics = GatewayMetrics()
        audit_writer = AsyncAuditWriter(db_manager)
        audit_writer.start()
        app.state.metrics = metrics
        app.state.audit_writer = audit_writer

        logger.info(
            "gateway_started",
            version=__version__,
            env=resolved_settings.app_env,
            profile=resolved_settings.deploy_profile,
        )
        try:
            yield
        finally:
            await cache_manager.drain()
            await audit_writer.stop()
            ml_pool.shutdown()
            await http_client.aclose()
            await redis_manager.close()
            await db_manager.close()
            logger.info("gateway_stopped")

    app = FastAPI(
        title="LLM Gateway",
        description="OpenAI-compatible multi-provider LLM API gateway.",
        version=__version__,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_allow_origins,
        allow_origin_regex=resolved_settings.cors_allow_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[
            "X-Gateway-Request-ID",
            "X-Gateway-Provider",
            "X-Gateway-Model",
            "X-Gateway-Cache-Status",
            "X-Gateway-Cache-Similarity",
            "X-Gateway-Fallback-Count",
            "X-Gateway-Guardrail-Action",
            "X-Gateway-Latency-Ms",
            "X-Gateway-Cost-USD",
            "X-Gateway-Tokens-Total",
        ],
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        RequestBodySizeLimitMiddleware,
        max_body_bytes=resolved_settings.max_request_body_bytes,
    )

    @app.middleware("http")
    async def request_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = request.headers.get("X-Gateway-Request-ID") or f"req_{uuid.uuid4().hex}"
        request.state.request_id = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
        try:
            response = await call_next(request)
            response.headers["X-Gateway-Request-ID"] = request_id
            return response
        finally:
            structlog.contextvars.clear_contextvars()

    register_exception_handlers(app)

    @app.get("/", include_in_schema=False)
    async def root_status() -> dict[str, object]:
        return {
            "service": resolved_settings.app_name,
            "status": "ok",
            "version": __version__,
            "profile": resolved_settings.deploy_profile,
            "endpoints": {
                "openai_data_plane": "/v1",
                "docs": "/docs",
                "health_live": "/health/live",
                "health_ready": "/health/ready",
            },
        }

    app.include_router(health_router)
    app.include_router(metrics_router)
    app.include_router(auth_router)
    app.include_router(v1_chat_router)
    app.include_router(v1_embeddings_router)
    app.include_router(v1_models_router)
    app.include_router(admin_orgs_router)
    app.include_router(admin_keys_router)
    app.include_router(admin_provider_keys_router)
    app.include_router(admin_routing_router)
    app.include_router(admin_providers_router)
    app.include_router(admin_cache_router)
    app.include_router(admin_guardrails_router)
    app.include_router(admin_analytics_router)

    return app


app = create_app()
