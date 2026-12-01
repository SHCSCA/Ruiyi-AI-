"""Store pilot ASIN settings independently of the published evidence bundle."""
import os
import sqlite3
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core import StorageError

PROFILE_DB_ENV = "RUIYI_ASIN_PROFILE_DB"
VariantRole = Literal["DRIVER", "HARVESTER", "NEW_TEST", "NORMAL"]
TargetACOS = Annotated[Decimal, Field(ge=0, le=Decimal("9999.99"), decimal_places=2)]
ReturnRate = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]
SCHEMA = """
    CREATE TABLE IF NOT EXISTS asin_profiles (
        store_id TEXT NOT NULL, child_asin TEXT NOT NULL,
        variant_role TEXT NOT NULL CHECK (variant_role IN ('DRIVER', 'HARVESTER', 'NEW_TEST', 'NORMAL')),
        target_acos_bp INTEGER CHECK (target_acos_bp BETWEEN 0 AND 999999),
        return_reserve_bp INTEGER CHECK (return_reserve_bp BETWEEN 0 AND 10000),
        PRIMARY KEY (store_id, child_asin)
    ) WITHOUT ROWID
"""
SELECT = "SELECT child_asin, variant_role, target_acos_bp, return_reserve_bp FROM asin_profiles WHERE store_id = ?"


class Profile(BaseModel):
    variant_role: VariantRole = "NORMAL"
    target_acos: TargetACOS | None = None
    return_reserve_rate: ReturnRate | None = None


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variant_role: VariantRole | None = None
    target_acos: TargetACOS | None = None
    return_reserve_rate: ReturnRate | None = None

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set or ("variant_role" in self.model_fields_set and self.variant_role is None):
            raise ValueError("请提供要修改的字段，变体角色须为有效选项")
        return self


def profile_path():
    location = os.environ.get(PROFILE_DB_ENV)
    return Path(location) if location else None


def read_settings(row):
    role, target, reserve = row
    return Profile(variant_role=role, target_acos=None if target is None else Decimal(target).scaleb(-2),
                   return_reserve_rate=None if reserve is None else Decimal(reserve).scaleb(-2))


def load_profiles(path, store_id):
    try:
        if path is None or not path.exists():
            return {}
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'asin_profiles'").fetchone():
                return {}
            return {asin: read_settings(row) for asin, *row in db.execute(SELECT, (store_id,))}
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise StorageError("单品档案暂不可读") from exc


def save_profile(path, store_id, asin, changes):
    try:
        path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(SCHEMA)
            row = db.execute(SELECT + " AND child_asin = ?", (store_id, asin)).fetchone()
            original = read_settings(row[1:]) if row else Profile()
            result = Profile.model_validate({**original.model_dump(), **changes.model_dump(exclude_unset=True)})
            target, reserve = result.target_acos, result.return_reserve_rate
            db.execute(
                """INSERT INTO asin_profiles VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (store_id, child_asin) DO UPDATE SET variant_role=excluded.variant_role,
                   target_acos_bp=excluded.target_acos_bp, return_reserve_bp=excluded.return_reserve_bp""",
                (store_id, asin, result.variant_role, None if target is None else int(target * 100),
                 None if reserve is None else int(reserve * 100)),
            )
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise StorageError("无法保存单品档案") from exc


def profile_view(child, saved, category_rate, mature_target=None):
    settings = saved or Profile()
    rate, target = settings.return_reserve_rate, settings.target_acos
    effective = rate if rate is not None else category_rate
    inherited_target = mature_target if child.lifecycle_stage == "MATURE" else None
    effective_target = target if target is not None else inherited_target
    ads = child.advertising
    reserve, exceeded = None, None
    if ads and effective is not None:
        reserve = (Decimal(ads.total_sales) * effective / 100).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)
    if ads and effective_target is not None and Decimal(ads.ad_sales) > 0:
        exceeded = (Decimal(ads.spend) * 100) > (Decimal(ads.ad_sales) * effective_target)
    return {
        "variant_role": settings.variant_role, "target_acos": None if target is None else format(target, ".2f"),
        "effective_target_acos": None if effective_target is None else format(effective_target, ".2f"),
        "target_acos_source": "override" if target is not None else "mature" if inherited_target is not None else None,
        "return_reserve_rate": None if rate is None else format(rate, ".2f"),
        "effective_return_rate": None if effective is None else format(effective, ".2f"),
        "return_reserve_source": "override" if rate is not None else "category" if effective is not None else None,
        "return_reserve_amount": None if reserve is None else format(reserve, ".4f"),
        "over_target_acos": exceeded,
    }


def family_reserve(settings):
    amounts = [child["return_reserve_amount"] for child in settings]
    missing = amounts.count(None)
    return {"return_reserve_amount": None if missing or not amounts else format(sum(map(Decimal, amounts)), ".4f"),
            "missing_child_reserve": missing}
