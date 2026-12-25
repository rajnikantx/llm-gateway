"""Versioned per-model token pricing catalog with exact micro-dollar arithmetic."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select

from gateway.db.models import ModelCatalog
from gateway.db.session import DatabaseManager

MICRO_DOLLARS_PER_USD = Decimal("1000000")
ONE_MILLION = Decimal("1000000")


@dataclass(frozen=True)
class ModelPricing:
    """Pricing & capability metadata for a provider/model pair."""

    provider: str
    model_name: str
    input_cost_per_1m_usd: Decimal
    output_cost_per_1m_usd: Decimal
    context_window: int = 128000
    supports_tools: bool = True
    supports_json_schema: bool = True


_DEFAULT_PRICING: tuple[ModelPricing, ...] = (
    # OpenAI
    ModelPricing("openai", "gpt-4o", Decimal("2.50"), Decimal("10.00"), 128000),
    ModelPricing("openai", "gpt-4o-mini", Decimal("0.15"), Decimal("0.60"), 128000),
    ModelPricing("openai", "gpt-4.1", Decimal("2.00"), Decimal("8.00"), 1047576),
    ModelPricing("openai", "gpt-4.1-mini", Decimal("0.40"), Decimal("1.60"), 1047576),
    ModelPricing("openai", "o3-mini", Decimal("1.10"), Decimal("4.40"), 200000),
    ModelPricing("openai", "text-embedding-3-small", Decimal("0.02"), Decimal("0.00"), 8191, False, False),
    ModelPricing("openai", "text-embedding-3-large", Decimal("0.13"), Decimal("0.00"), 8191, False, False),
    # Anthropic
    ModelPricing("anthropic", "claude-3-7-sonnet-latest", Decimal("3.00"), Decimal("15.00"), 200000),
    ModelPricing("anthropic", "claude-3-5-sonnet-latest", Decimal("3.00"), Decimal("15.00"), 200000),
    ModelPricing("anthropic", "claude-3-5-haiku-latest", Decimal("0.80"), Decimal("4.00"), 200000),
    # Gemini
    ModelPricing("gemini", "gemini-2.5-pro", Decimal("1.25"), Decimal("10.00"), 1048576),
    ModelPricing("gemini", "gemini-2.5-flash", Decimal("0.15"), Decimal("0.60"), 1048576),
    ModelPricing("gemini", "gemini-2.0-flash", Decimal("0.10"), Decimal("0.40"), 1048576),
    ModelPricing("gemini", "text-embedding-004", Decimal("0.00"), Decimal("0.00"), 2048, False, False),
    # Groq
    ModelPricing("groq", "llama-3.3-70b-versatile", Decimal("0.59"), Decimal("0.79"), 131072),
    ModelPricing("groq", "llama-3.1-8b-instant", Decimal("0.05"), Decimal("0.08"), 131072),
    ModelPricing("groq", "mixtral-8x7b-32768", Decimal("0.24"), Decimal("0.24"), 32768),
    # Local vLLM / Ollama
    ModelPricing("local", "llama3.2", Decimal("0.00"), Decimal("0.00"), 128000),
    ModelPricing("local", "qwen2.5:7b", Decimal("0.00"), Decimal("0.00"), 128000),
    ModelPricing("local", "nomic-embed-text", Decimal("0.00"), Decimal("0.00"), 8192, False, False),
)

_FALLBACK_PRICING = ModelPricing("unknown", "default", Decimal("1.00"), Decimal("3.00"), 128000)


def usd_to_micros(usd: Decimal | None) -> int:
    """Convert USD Decimal to integer micro-dollars (0 when None / unlimited)."""
    if usd is None or usd <= 0:
        return 0
    return int((usd * MICRO_DOLLARS_PER_USD).to_integral_value(rounding=ROUND_HALF_UP))


def micros_to_usd(micros: int) -> Decimal:
    """Convert integer micro-dollars back to a 6-decimal USD value."""
    return (Decimal(micros) / MICRO_DOLLARS_PER_USD).quantize(Decimal("0.000001"))


class PricingCatalog:
    """In-memory pricing lookup table with optional PostgreSQL refresh."""

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], ModelPricing] = {
            (item.provider, item.model_name): item for item in _DEFAULT_PRICING
        }

    def get_pricing(self, provider: str, model_name: str) -> ModelPricing:
        exact = self._by_key.get((provider, model_name))
        if exact is not None:
            return exact
        if provider == "local":
            return ModelPricing("local", model_name, Decimal("0.00"), Decimal("0.00"), 128000)
        return _FALLBACK_PRICING

    def calculate_cost_micros(
        self,
        provider: str,
        model_name: str,
        *,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> int:
        """Compute exact cost in integer micro-dollars ($1 = 1_000_000 micros).

        Since cost_per_1m_usd is already priced per 1,000,000 tokens and
        1 USD = 1,000,000 micro-dollars, the 1,000,000 factors cancel cleanly:
            micros = prompt_tokens * input_cost_per_1m_usd
                   + completion_tokens * output_cost_per_1m_usd
        """
        pricing = self.get_pricing(provider, model_name)
        total_micros = (
            Decimal(max(0, prompt_tokens)) * pricing.input_cost_per_1m_usd
            + Decimal(max(0, completion_tokens)) * pricing.output_cost_per_1m_usd
        )
        return int(total_micros.to_integral_value(rounding=ROUND_HALF_UP))

    async def refresh_from_db(self, db: DatabaseManager) -> int:
        """Load latest enabled model pricing entries from PostgreSQL model_catalog."""
        if db.session_factory is None:
            return 0
        async with db.session_factory() as session:
            stmt = (
                select(ModelCatalog)
                .where(ModelCatalog.is_enabled.is_(True))
                .order_by(ModelCatalog.effective_from.asc())
            )
            rows = (await session.execute(stmt)).scalars().all()

        for row in rows:
            self._by_key[(row.provider, row.model_name)] = ModelPricing(
                provider=row.provider,
                model_name=row.model_name,
                input_cost_per_1m_usd=row.input_cost_per_1m_usd,
                output_cost_per_1m_usd=row.output_cost_per_1m_usd,
                context_window=row.context_window,
                supports_tools=row.supports_tools,
                supports_json_schema=row.supports_json_schema,
            )
        return len(rows)
