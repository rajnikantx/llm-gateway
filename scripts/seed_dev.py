"""Idempotent local/staging bootstrap script: seeds org, team, virtual keys, policies & pricing."""

from __future__ import annotations

import asyncio
from decimal import Decimal

from sqlalchemy import select

from gateway.auth.crypto import generate_virtual_key, hash_virtual_key
from gateway.config import get_settings
from gateway.db.models import (
    ApiKey,
    Base,
    GuardrailPolicy,
    ModelCatalog,
    Organization,
    RoutingPolicy,
    Team,
)
from gateway.db.session import DatabaseManager

DEFAULT_MODEL_CATALOG: tuple[dict[str, object], ...] = (
    {
        "provider": "openai",
        "model_name": "gpt-4o",
        "canonical_name": "openai/gpt-4o",
        "input_cost_per_1m_usd": Decimal("2.50"),
        "output_cost_per_1m_usd": Decimal("10.00"),
        "context_window": 128000,
    },
    {
        "provider": "openai",
        "model_name": "gpt-4o-mini",
        "canonical_name": "openai/gpt-4o-mini",
        "input_cost_per_1m_usd": Decimal("0.15"),
        "output_cost_per_1m_usd": Decimal("0.60"),
        "context_window": 128000,
    },
    {
        "provider": "anthropic",
        "model_name": "claude-3-5-sonnet-latest",
        "canonical_name": "anthropic/claude-3-5-sonnet-latest",
        "input_cost_per_1m_usd": Decimal("3.00"),
        "output_cost_per_1m_usd": Decimal("15.00"),
        "context_window": 200000,
    },
    {
        "provider": "anthropic",
        "model_name": "claude-3-5-haiku-latest",
        "canonical_name": "anthropic/claude-3-5-haiku-latest",
        "input_cost_per_1m_usd": Decimal("0.80"),
        "output_cost_per_1m_usd": Decimal("4.00"),
        "context_window": 200000,
    },
    {
        "provider": "gemini",
        "model_name": "gemini-2.0-flash",
        "canonical_name": "gemini/gemini-2.0-flash",
        "input_cost_per_1m_usd": Decimal("0.10"),
        "output_cost_per_1m_usd": Decimal("0.40"),
        "context_window": 1048576,
    },
    {
        "provider": "groq",
        "model_name": "llama-3.1-8b-instant",
        "canonical_name": "groq/llama-3.1-8b-instant",
        "input_cost_per_1m_usd": Decimal("0.05"),
        "output_cost_per_1m_usd": Decimal("0.08"),
        "context_window": 131072,
    },
    {
        "provider": "groq",
        "model_name": "llama-3.3-70b-versatile",
        "canonical_name": "groq/llama-3.3-70b-versatile",
        "input_cost_per_1m_usd": Decimal("0.59"),
        "output_cost_per_1m_usd": Decimal("0.79"),
        "context_window": 131072,
    },
    {
        "provider": "local",
        "model_name": "llama3.2",
        "canonical_name": "local/llama3.2",
        "input_cost_per_1m_usd": Decimal("0.00"),
        "output_cost_per_1m_usd": Decimal("0.00"),
        "context_window": 128000,
    },
)


async def seed() -> None:
    settings = get_settings()
    db = DatabaseManager(settings)
    db.init()
    assert db.engine is not None and db.session_factory is not None

    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with db.session_factory() as session:
        org = (
            await session.execute(select(Organization).where(Organization.name == "Default Org"))
        ).scalar_one_or_none()
        if org is None:
            org = Organization(
                name="Default Org",
                daily_budget_usd=Decimal("50.00"),
                monthly_budget_usd=Decimal("500.00"),
            )
            session.add(org)
            await session.flush()

        team = (
            await session.execute(
                select(Team).where(Team.org_id == org.id, Team.name == "Core Engineering")
            )
        ).scalar_one_or_none()
        if team is None:
            team = Team(
                org_id=org.id,
                name="Core Engineering",
                daily_budget_usd=Decimal("25.00"),
                monthly_budget_usd=Decimal("250.00"),
            )
            session.add(team)
            await session.flush()

        guardrail = (
            await session.execute(
                select(GuardrailPolicy).where(
                    GuardrailPolicy.org_id == org.id, GuardrailPolicy.name == "default-balanced"
                )
            )
        ).scalar_one_or_none()
        if guardrail is None:
            guardrail = GuardrailPolicy(org_id=org.id, name="default-balanced")
            session.add(guardrail)
            await session.flush()

        routing = (
            await session.execute(
                select(RoutingPolicy).where(
                    RoutingPolicy.org_id == org.id, RoutingPolicy.name == "default-routing"
                )
            )
        ).scalar_one_or_none()
        if routing is None:
            routing = RoutingPolicy(
                org_id=org.id,
                name="default-routing",
                strategy="direct",
                aliases={
                    "fast": ["groq/llama-3.1-8b-instant", "openai/gpt-4o-mini"],
                    "cheap": ["local/llama3.2", "groq/llama-3.1-8b-instant", "gemini/gemini-2.0-flash"],
                },
                fallback_chains={
                    "gpt-4o": [
                        "openai/gpt-4o",
                        "anthropic/claude-3-5-sonnet-latest",
                        "gemini/gemini-2.0-flash",
                    ]
                },
            )
            session.add(routing)
            await session.flush()

        team.default_guardrail_policy_id = guardrail.id
        team.default_routing_policy_id = routing.id

        # Seed pricing catalog if empty
        existing_models = (await session.execute(select(ModelCatalog))).scalars().all()
        if not existing_models:
            for item in DEFAULT_MODEL_CATALOG:
                session.add(ModelCatalog(**item))  # type: ignore[arg-type]

        # Mint initial admin and dev keys if none exist
        existing_keys = (await session.execute(select(ApiKey).where(ApiKey.org_id == org.id))).scalars().all()
        created_output: list[tuple[str, str]] = []
        if not existing_keys:
            admin_raw, admin_prefix = generate_virtual_key("admin")
            dev_raw, dev_prefix = generate_virtual_key("live")
            session.add(
                ApiKey(
                    org_id=org.id,
                    team_id=team.id,
                    name="bootstrap-super-admin",
                    key_prefix=admin_prefix,
                    key_hash=hash_virtual_key(admin_raw, settings.gateway_key_pepper),
                    role="super_admin",
                    scopes=["admin", "chat", "embeddings", "models"],
                    rpm_limit=600,
                    tpm_limit=1000000,
                )
            )
            session.add(
                ApiKey(
                    org_id=org.id,
                    team_id=team.id,
                    name="bootstrap-dev-key",
                    key_prefix=dev_prefix,
                    key_hash=hash_virtual_key(dev_raw, settings.gateway_key_pepper),
                    role="developer",
                    scopes=["chat", "embeddings", "models"],
                    rpm_limit=60,
                    tpm_limit=100000,
                    daily_budget_usd=Decimal("10.00"),
                )
            )
            created_output.append(("SUPER_ADMIN_KEY", admin_raw))
            created_output.append(("DEVELOPER_KEY", dev_raw))

        await session.commit()

    await db.close()
    if created_output:
        print("Seeded LLM Gateway successfully! Save these keys (shown once):")
        for label, key_val in created_output:
            print(f"  {label}={key_val}")
    else:
        print("Database already seeded — no new keys generated.")


if __name__ == "__main__":
    asyncio.run(seed())
