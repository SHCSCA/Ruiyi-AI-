"""Store pilot ASIN settings independently of the published evidence bundle."""
import json
import os
import sqlite3
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from core import StorageError
from v6_context import enabled as pg_enabled

PROFILE_DB_ENV = "RUIYI_ASIN_PROFILE_DB"
VariantRole = Literal["DRIVER", "HARVESTER", "NEW_TEST", "NORMAL"]
TargetACOS = Annotated[Decimal, Field(ge=0, le=Decimal("9999.99"), decimal_places=2)]
ReturnRate = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2)]
Keyword = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f\x7f]+$")]


def normalize_rank_keywords(words):
    normalized = [word.strip().lower() for word in words]
    if any(not word or len(word) > 160 for word in normalized) or len(set(normalized)) != len(normalized):
        raise ValueError("核心词须有效且不重复")
    return normalized


RankKeywords = Annotated[list[Keyword], Field(max_length=5), AfterValidator(normalize_rank_keywords)]

SCHEMA = """
    CREATE TABLE IF NOT EXISTS asin_profiles (
        store_id TEXT NOT NULL, child_asin TEXT NOT NULL,
        variant_role TEXT NOT NULL CHECK (variant_role IN ('DRIVER', 'HARVESTER', 'NEW_TEST', 'NORMAL')),
        target_acos_bp INTEGER CHECK (target_acos_bp BETWEEN 0 AND 999999),
        return_reserve_bp INTEGER CHECK (return_reserve_bp BETWEEN 0 AND 10000),
        rank_keywords_json TEXT,
        PRIMARY KEY (store_id, child_asin)
    ) WITHOUT ROWID
"""
SELECT = """SELECT child_asin, variant_role, target_acos_bp, return_reserve_bp, {}
            FROM asin_profiles WHERE store_id = ?"""


class Profile(BaseModel):
    variant_role: VariantRole = "NORMAL"
    target_acos: TargetACOS | None = None
    return_reserve_rate: ReturnRate | None = None
    rank_keywords: RankKeywords | None = None


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variant_role: VariantRole | None = None
    target_acos: TargetACOS | None = None
    return_reserve_rate: ReturnRate | None = None
    rank_keywords: RankKeywords | None = None

    @model_validator(mode="after")
    def validate_changes(self):
        if not self.model_fields_set or ("variant_role" in self.model_fields_set and self.variant_role is None):
            raise ValueError("请提供要修改的字段，变体角色须为有效选项")
        if "rank_keywords" in self.model_fields_set and self.rank_keywords is None:
            raise ValueError("请提供核心词列表，清除时提交空列表")
        return self


def profile_path():
    if pg_enabled():
        return None
    location = os.environ.get(PROFILE_DB_ENV)
    return Path(location) if location else None


CategoryName = Literal["shower", "faucet", "tub", "unclassified"]


class CategoryChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent_asins: list[Annotated[str, Field(pattern=r"^[A-Z0-9]{10}$")]] = Field(min_length=1)
    category: CategoryName | None

    @model_validator(mode="after")
    def validate_size(self):
        if not pg_enabled() and len(self.parent_asins) > 500:
            raise ValueError("旧版单次最多修改 500 个父体")
        return self


def parent_categories(path, store_id):
    if pg_enabled():
        from v6_profiles import categories
        return categories(store_id)
    if path is None or not path.is_file():
        return {}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='parent_categories'").fetchone():
                return {}
            return dict(db.execute("SELECT parent_asin,category FROM parent_categories WHERE store_id=?", (store_id,)))
    except (OSError, sqlite3.Error) as exc:
        raise StorageError("父体分类暂不可读") from exc


def save_categories(path, store_id, change, *, actor=None, release_id=None):
    if pg_enabled():
        from v6_profiles import save_categories as pg_save
        return pg_save(store_id, change, actor, release_id=release_id)
    try:
        path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS parent_categories (
                store_id TEXT NOT NULL, parent_asin TEXT NOT NULL, category TEXT NOT NULL,
                PRIMARY KEY(store_id,parent_asin)) WITHOUT ROWID""")
            keys = [(store_id, parent) for parent in dict.fromkeys(change.parent_asins)]
            if change.category is None:
                db.executemany("DELETE FROM parent_categories WHERE store_id=? AND parent_asin=?", keys)
            else:
                db.executemany("""INSERT INTO parent_categories VALUES (?,?,?) ON CONFLICT(store_id,parent_asin)
                    DO UPDATE SET category=excluded.category""", [(*key, change.category) for key in keys])
    except (OSError, sqlite3.Error) as exc:
        raise StorageError("父体分类保存失败") from exc


def read_settings(row):
    role, target, reserve, rank_keywords = row
    return Profile(variant_role=role, target_acos=None if target is None else Decimal(target).scaleb(-2),
                   return_reserve_rate=None if reserve is None else Decimal(reserve).scaleb(-2),
                   rank_keywords=None if rank_keywords is None else json.loads(rank_keywords))


def has_keyword_column(db):
    return any(row[1] == "rank_keywords_json" for row in db.execute("PRAGMA table_info(asin_profiles)"))


def load_profiles(path, store_id):
    if pg_enabled():
        from v6_profiles import profiles
        return profiles(store_id)
    try:
        if path is None or not path.exists():
            return {}
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            if not db.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'asin_profiles'").fetchone():
                return {}
            keywords = "rank_keywords_json" if has_keyword_column(db) else "NULL"
            return {asin: read_settings(row) for asin, *row in db.execute(SELECT.format(keywords), (store_id,))}
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise StorageError("单品档案暂不可读") from exc


def save_profile(path, store_id, asin, changes, *, actor=None, release_id=None, expected=None):
    if pg_enabled():
        from v6_profiles import save_profile as pg_save
        return pg_save(store_id, asin, changes, actor, release_id=release_id, expected=expected)
    try:
        path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(SCHEMA)
            if not has_keyword_column(db):
                db.execute("ALTER TABLE asin_profiles ADD COLUMN rank_keywords_json TEXT")
            row = db.execute(SELECT.format("rank_keywords_json") + " AND child_asin = ?", (store_id, asin)).fetchone()
            original = read_settings(row[1:]) if row else Profile()
            result = Profile.model_validate({**original.model_dump(), **changes.model_dump(exclude_unset=True)})
            target, reserve = result.target_acos, result.return_reserve_rate
            db.execute(
                """INSERT INTO asin_profiles (store_id, child_asin, variant_role, target_acos_bp,
                   return_reserve_bp, rank_keywords_json) VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT (store_id, child_asin) DO UPDATE SET variant_role=excluded.variant_role,
                   target_acos_bp=excluded.target_acos_bp, return_reserve_bp=excluded.return_reserve_bp,
                   rank_keywords_json=excluded.rank_keywords_json""",
                (store_id, asin, result.variant_role, None if target is None else int(target * 100),
                 None if reserve is None else int(reserve * 100),
                 None if result.rank_keywords is None else json.dumps(result.rank_keywords, ensure_ascii=False)),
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
    if ads and ads.total_sales is not None and effective is not None:
        reserve = (Decimal(ads.total_sales) * effective / 100).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)
    if ads and ads.spend is not None and ads.ad_sales is not None and effective_target is not None and Decimal(ads.ad_sales) > 0:
        if pg_enabled():
            # This value is the released two-place percent, including a provider
            # override. Never turn an absent rate into an alert by recomputing it.
            if ads.acos_pct is not None and ads.ratio_sources.get("acos") in ("lingxing","ratio_of_sums"):
                exceeded = Decimal(ads.acos_pct).quantize(Decimal(".01"),rounding=ROUND_HALF_UP) > effective_target
        else:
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
