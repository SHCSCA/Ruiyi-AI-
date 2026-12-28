"""Store-scoped operating thresholds for the private pilot."""
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from asin_profiles import ReturnRate, TargetACOS, profile_path
from core import StorageError
from v6_context import enabled as pg_enabled
from search_terms import Rules

SCHEMA = """
    CREATE TABLE IF NOT EXISTS cfg_business_rules (
        store_id TEXT NOT NULL, marketplace_id TEXT NOT NULL, settings_json TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision > 0), updated_at TEXT NOT NULL,
        PRIMARY KEY (store_id, marketplace_id)
    ) WITHOUT ROWID
"""
SELECT = """SELECT settings_json, revision, updated_at
            FROM cfg_business_rules WHERE store_id=? AND marketplace_id='US'"""
PositiveCount = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]
MarginFloor = Annotated[Decimal, Field(ge=Decimal("-9999.99"), le=Decimal("9999.99"), decimal_places=2)]


class RuleGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CategoryReturnRates(RuleGroup):
    shower: ReturnRate | None
    faucet: ReturnRate | None
    tub: ReturnRate | None


class SearchTermRules(RuleGroup):
    click_waste: PositiveCount
    aba_protect: PositiveCount
    accidental_orders_lt: PositiveCount
    scale_acos_max: TargetACOS
    negative_roots: list[str] = Field(max_length=100)

    @field_validator("negative_roots")
    @classmethod
    def normalize_roots(cls, roots):
        words = [word.strip().casefold() for word in roots]
        if any(not word.isalnum() or len(word) > 80 for word in words):
            raise ValueError("负面词根须为单个字母或数字词")
        return list(dict.fromkeys(words))

    def classifier(self):
        return Rules(roots=tuple(self.negative_roots), clicks_min=self.click_waste, aba_max=self.aba_protect,
                     accidental_orders_lt=self.accidental_orders_lt, scale_acos_max=self.scale_acos_max)


class InventoryAlerts(RuleGroup):
    warn_days: PositiveCount
    crit_days: PositiveCount

    @model_validator(mode="after")
    def threshold_order(self):
        if self.crit_days >= self.warn_days:
            raise ValueError("高危天数必须小于预警天数")
        return self


class ProfitTargets(RuleGroup):
    min_margin: MarginFloor
    mature_target_acos: TargetACOS


class AIModelConfig(RuleGroup):
    provider: Literal["deepseek", "openai", "rules"] = "deepseek"


class BusinessRules(RuleGroup):
    category_return_rates: CategoryReturnRates
    search_term_rules: SearchTermRules
    inventory_dos_alerts: InventoryAlerts
    profit_targets: ProfitTargets
    ai_model_config: AIModelConfig = Field(default_factory=AIModelConfig)


@dataclass(frozen=True)
class RulesState:
    values: BusinessRules
    revision: int = 0
    updated_at: str | None = None


class RulesConflict(ValueError):
    pass


def defaults(category_rates):
    search = Rules()
    return BusinessRules(
        category_return_rates=CategoryReturnRates(**{name: category_rates.get(name) for name in ("shower", "faucet", "tub")}),
        search_term_rules=SearchTermRules(click_waste=search.clicks_min, aba_protect=search.aba_max,
                                         accidental_orders_lt=search.accidental_orders_lt,
                                         scale_acos_max=search.scale_acos_max, negative_roots=list(search.roots)),
        inventory_dos_alerts=InventoryAlerts(warn_days=30, crit_days=20),
        profit_targets=ProfitTargets(min_margin=12, mature_target_acos=35),
    )


def current_rules(store_id, category_rates=None):
    if pg_enabled():
        from v6_profiles import rules
        return rules(store_id, category_rates)
    path = profile_path()
    try:
        if path and path.exists():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
                if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='cfg_business_rules'").fetchone():
                    row = db.execute(SELECT, (store_id.upper(),)).fetchone()
                    if row:
                        return RulesState(BusinessRules.model_validate_json(row[0]), row[1], row[2])
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise StorageError("运营规则暂不可读") from exc
    return RulesState(defaults(category_rates or {}))


def save_rules(path, store_id, values, expected_revision, *, actor=None):
    if pg_enabled():
        from v6_profiles import save_rules as pg_save
        return pg_save(store_id, values, expected_revision, actor)
    try:
        path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(SCHEMA)
            key = store_id.upper()
            original = db.execute(SELECT, (key,)).fetchone()
            revision = original[1] if original else 0
            if expected_revision is not None and expected_revision != revision:
                raise RulesConflict("规则已有新版本")
            # An older client can still save its fields without resetting this store's provider.
            if original and "ai_model_config" not in values.model_fields_set:
                try:
                    saved = BusinessRules.model_validate_json(original[0])
                except ValueError as exc:
                    raise StorageError("运营规则暂不可读") from exc
                values = values.model_copy(update={"ai_model_config": saved.ai_model_config})
            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                """INSERT INTO cfg_business_rules VALUES (?, 'US', ?, ?, ?)
                   ON CONFLICT (store_id, marketplace_id) DO UPDATE SET settings_json=excluded.settings_json,
                     revision=excluded.revision, updated_at=excluded.updated_at""",
                (key, values.model_dump_json(), revision + 1, now),
            )
        return RulesState(values, revision + 1, now)
    except (OSError, sqlite3.Error) as exc:
        raise StorageError("无法保存运营规则") from exc


def dos_alert(days, rules):
    if days is None:
        return None
    if days < rules.crit_days:
        return "critical"
    return "warning" if days < rules.warn_days else "normal"


def below_margin(gross, income, floor):
    if gross is None or income is None or Decimal(income) <= 0:
        return None
    return Decimal(gross) * 100 < Decimal(income) * floor
