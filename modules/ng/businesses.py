"""WORLD WAR — Business (کسب‌وکار) system.

Player-owned businesses with members, ranks, hourly owner income,
work shifts, salary fund, warnings, and admin oversight.
Ownership is tied to player_id (survives country destroy).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
TEHRAN = ZoneInfo("Asia/Tehran")

# ── Tunables (not hardcoded in handlers) ────────────────────────────────
DEFAULT_OWNER_INCOME_PER_MEMBER = 200_000_000.0  # per member / hour
DEFAULT_OWNER_INCOME_EMPTY = 10_000_000.0  # when 0 members
DEFAULT_BUY_PRICE = 1_000_000_000.0
JOIN_FEE_MIN = 10_000_000.0
JOIN_FEE_MAX = 800_000_000.0
WORK_DURATION_SEC = 3 * 60  # 3 minutes
WORK_CHUNKS_PER_HOUR = 4  # 4 works fill hourly salary cap
KICK_COOLDOWN_MAX_MIN = 100
WITHDRAW_FULL_START_HOUR = 18  # 18:00 Tehran inclusive
WITHDRAW_FULL_END_HOUR = 0  # until 00:00 (exclusive of next day full window end)

# Special ranks: no salary fund work
SPECIAL_NO_WORK_RANKS = frozenset({"fire", "فایر", "travel", "سفر"})

# Default rank templates: code -> (label_fa, hourly_salary_cap)
DEFAULT_RANKS: list[tuple[str, str, float]] = [
    ("employee", "کارمند", 200_000_000.0),
    ("expert", "کارشناس", 400_000_000.0),
    ("lead", "سرپرست", 600_000_000.0),
    ("manager", "مدیر بخش", 800_000_000.0),
    ("deputy", "معاون", 1_000_000_000.0),
    ("fire", "فایر", 0.0),
    ("travel", "سفر", 0.0),
]

# Seed businesses (code, name, description, buy_price)
SEED_BUSINESSES: list[tuple[str, str, str, float]] = [
    (
        "nasa",
        "🚀 شرکت ناسا",
        "سازمان پژوهش و فناوری فضایی — پروژه‌های پیشرفته و مأموریت‌های علمی.",
        1_000_000_000.0,
    ),
    (
        "telecom",
        "📡 شرکت مخابرات",
        "زیرساخت ارتباطی و شبکه‌های مخابراتی کشور.",
        1_000_000_000.0,
    ),
    (
        "utilities",
        "⚡ شرکت آب، برق و گاز",
        "تأمین انرژی و خدمات عمومی زیرساختی.",
        1_000_000_000.0,
    ),
]

# Staff ranks that may open central business admin panel
BIZ_ADMIN_RANKS = frozenset({
    "director", "creator", "manager", "country_manager", "co_leader",
})


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_tehran() -> datetime:
    return datetime.now(TEHRAN)


def iso(dt: datetime | None = None) -> str:
    d = dt or now_utc()
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.isoformat()


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d
    except Exception:
        return None


def fmt_money(n: float | int) -> str:
    try:
        v = int(float(n))
    except Exception:
        v = 0
    return f"{v:,}".replace(",", "٬")


def is_no_work_rank(rank_code: str) -> bool:
    r = (rank_code or "").lower().strip()
    return r in SPECIAL_NO_WORK_RANKS or r in ("fire", "travel")


def withdraw_is_full_rate(when: datetime | None = None) -> bool:
    """True if 18:00 <= t < 24:00 Tehran (100% withdraw)."""
    t = when or now_tehran()
    if t.tzinfo is None:
        t = t.replace(tzinfo=TEHRAN)
    else:
        t = t.astimezone(TEHRAN)
    h = t.hour
    return h >= WITHDRAW_FULL_START_HOUR  # 18..23


class BusinessError(Exception):
    pass


class BusinessService:
    def __init__(self, game):
        self.g = game
        self.db = game.db

    # ── Schema ──────────────────────────────────────────────────────────
    async def ensure_schema(self) -> None:
        stmts = [
            """
            CREATE TABLE IF NOT EXISTS ng_businesses (
                id SERIAL PRIMARY KEY,
                code TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                buy_price REAL NOT NULL DEFAULT 1000000000,
                owner_player_id BIGINT,
                join_fee REAL NOT NULL DEFAULT 0,
                join_free INTEGER NOT NULL DEFAULT 1,
                owner_income_per_member REAL NOT NULL DEFAULT 200000000,
                owner_income_empty REAL NOT NULL DEFAULT 10000000,
                active INTEGER NOT NULL DEFAULT 1,
                last_owner_payout_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ng_business_ranks (
                id SERIAL PRIMARY KEY,
                business_id INTEGER NOT NULL,
                rank_code TEXT NOT NULL,
                rank_label TEXT NOT NULL,
                hourly_salary_cap REAL NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                UNIQUE(business_id, rank_code)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ng_business_members (
                id SERIAL PRIMARY KEY,
                business_id INTEGER NOT NULL,
                player_id BIGINT NOT NULL,
                rank_code TEXT NOT NULL DEFAULT 'employee',
                salary_fund REAL NOT NULL DEFAULT 0,
                hour_key TEXT,
                works_in_hour INTEGER NOT NULL DEFAULT 0,
                joined_at TEXT NOT NULL,
                UNIQUE(business_id, player_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ng_business_rejoin_blocks (
                player_id BIGINT NOT NULL,
                business_id INTEGER NOT NULL,
                blocked_until TEXT NOT NULL,
                PRIMARY KEY (player_id, business_id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ng_business_warnings (
                id SERIAL PRIMARY KEY,
                business_id INTEGER NOT NULL,
                player_id BIGINT NOT NULL,
                by_player_id BIGINT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ng_business_work_jobs (
                id SERIAL PRIMARY KEY,
                business_id INTEGER NOT NULL,
                player_id BIGINT NOT NULL,
                started_at TEXT NOT NULL,
                ends_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                reward REAL NOT NULL DEFAULT 0,
                hour_key TEXT,
                completed_at TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ng_business_owner_payouts (
                id SERIAL PRIMARY KEY,
                business_id INTEGER NOT NULL,
                owner_player_id BIGINT NOT NULL,
                members_count INTEGER NOT NULL,
                amount REAL NOT NULL,
                period_key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(business_id, period_key)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ng_business_tx (
                id SERIAL PRIMARY KEY,
                business_id INTEGER NOT NULL,
                player_id BIGINT,
                kind TEXT NOT NULL,
                amount REAL NOT NULL DEFAULT 0,
                meta TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ng_business_owner_history (
                id SERIAL PRIMARY KEY,
                business_id INTEGER NOT NULL,
                old_owner BIGINT,
                new_owner BIGINT,
                by_admin BIGINT,
                created_at TEXT NOT NULL
            )
            """,
        ]
        for s in stmts:
            try:
                await self.db.execute(s)
            except Exception:
                # sqlite may not like SERIAL — fallback
                try:
                    s2 = s.replace("SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY")
                    await self.db.execute(s2)
                except Exception:
                    log.exception("biz schema stmt")
        await self._seed_defaults()

    async def _next_id(self, table: str) -> int:
        try:
            row = await self.db.fetchrow(f"SELECT COALESCE(MAX(id),0) AS m FROM {table}")
            return int((row or {}).get("m") or 0) + 1
        except Exception:
            return int(now_utc().timestamp())

    async def _seed_defaults(self) -> None:
        now = iso()
        for code, name, desc, price in SEED_BUSINESSES:
            try:
                row = await self.db.fetchrow(
                    "SELECT id FROM ng_businesses WHERE code=$1", (code,)
                )
                if row:
                    bid = int(row["id"])
                else:
                    try:
                        await self.db.execute(
                            """
                            INSERT INTO ng_businesses
                            (code, name, description, buy_price, join_fee, join_free,
                             owner_income_per_member, owner_income_empty, active, created_at, updated_at)
                            VALUES ($1,$2,$3,$4,0,1,$5,$6,1,$7,$7)
                            """,
                            (
                                code, name, desc, price,
                                DEFAULT_OWNER_INCOME_PER_MEMBER,
                                DEFAULT_OWNER_INCOME_EMPTY,
                                now,
                            ),
                        )
                    except Exception:
                        nid = await self._next_id("ng_businesses")
                        await self.db.execute(
                            """
                            INSERT INTO ng_businesses
                            (id, code, name, description, buy_price, join_fee, join_free,
                             owner_income_per_member, owner_income_empty, active, created_at, updated_at)
                            VALUES ($1,$2,$3,$4,$5,0,1,$6,$7,1,$8,$8)
                            """,
                            (
                                nid, code, name, desc, price,
                                DEFAULT_OWNER_INCOME_PER_MEMBER,
                                DEFAULT_OWNER_INCOME_EMPTY,
                                now,
                            ),
                        )
                    row = await self.db.fetchrow(
                        "SELECT id FROM ng_businesses WHERE code=$1", (code,)
                    )
                    bid = int(row["id"])
                # ranks
                for i, (rc, rl, cap) in enumerate(DEFAULT_RANKS):
                    exists = await self.db.fetchrow(
                        "SELECT id FROM ng_business_ranks WHERE business_id=$1 AND rank_code=$2",
                        (bid, rc),
                    )
                    if not exists:
                        try:
                            await self.db.execute(
                                """
                                INSERT INTO ng_business_ranks
                                (business_id, rank_code, rank_label, hourly_salary_cap, sort_order)
                                VALUES ($1,$2,$3,$4,$5)
                                """,
                                (bid, rc, rl, cap, i),
                            )
                        except Exception:
                            rid = await self._next_id("ng_business_ranks")
                            await self.db.execute(
                                """
                                INSERT INTO ng_business_ranks
                                (id, business_id, rank_code, rank_label, hourly_salary_cap, sort_order)
                                VALUES ($1,$2,$3,$4,$5,$6)
                                """,
                                (rid, bid, rc, rl, cap, i),
                            )
            except Exception:
                log.exception("seed business %s", code)

    # ── Queries ─────────────────────────────────────────────────────────
    async def list_businesses(self, active_only: bool = True) -> list[dict]:
        q = "SELECT * FROM ng_businesses"
        if active_only:
            q += " WHERE COALESCE(active,1)=1"
        q += " ORDER BY id"
        try:
            rows = await self.db.fetch(q)
            return [dict(r) for r in (rows or [])]
        except Exception:
            log.exception("list_businesses")
            return []

    async def get(self, business_id: int) -> dict | None:
        try:
            row = await self.db.fetchrow(
                "SELECT * FROM ng_businesses WHERE id=$1", (int(business_id),)
            )
            return dict(row) if row else None
        except Exception:
            return None

    async def get_by_code(self, code: str) -> dict | None:
        try:
            row = await self.db.fetchrow(
                "SELECT * FROM ng_businesses WHERE code=$1", (str(code),)
            )
            return dict(row) if row else None
        except Exception:
            return None

    async def member_count(self, business_id: int) -> int:
        try:
            row = await self.db.fetchrow(
                "SELECT COUNT(*) AS c FROM ng_business_members WHERE business_id=$1",
                (int(business_id),),
            )
            return int((row or {}).get("c") or 0)
        except Exception:
            return 0

    async def get_member(self, business_id: int, player_id: int) -> dict | None:
        try:
            row = await self.db.fetchrow(
                "SELECT * FROM ng_business_members WHERE business_id=$1 AND player_id=$2",
                (int(business_id), int(player_id)),
            )
            return dict(row) if row else None
        except Exception:
            return None

    async def player_membership(self, player_id: int) -> dict | None:
        """First membership row joined with business (one business per player policy)."""
        try:
            row = await self.db.fetchrow(
                """
                SELECT m.*, b.name AS business_name, b.code AS business_code,
                       b.owner_player_id AS biz_owner
                FROM ng_business_members m
                JOIN ng_businesses b ON b.id = m.business_id
                WHERE m.player_id=$1 AND COALESCE(b.active,1)=1
                ORDER BY m.joined_at
                LIMIT 1
                """,
                (int(player_id),),
            )
            return dict(row) if row else None
        except Exception:
            log.exception("player_membership")
            return None

    async def owned_business(self, player_id: int) -> dict | None:
        try:
            row = await self.db.fetchrow(
                """
                SELECT * FROM ng_businesses
                WHERE owner_player_id=$1 AND COALESCE(active,1)=1
                ORDER BY id LIMIT 1
                """,
                (int(player_id),),
            )
            return dict(row) if row else None
        except Exception:
            return None

    async def ranks_for(self, business_id: int) -> list[dict]:
        try:
            rows = await self.db.fetch(
                """
                SELECT * FROM ng_business_ranks
                WHERE business_id=$1
                ORDER BY sort_order, id
                """,
                (int(business_id),),
            )
            return [dict(r) for r in (rows or [])]
        except Exception:
            return []

    async def rank_info(self, business_id: int, rank_code: str) -> dict | None:
        try:
            row = await self.db.fetchrow(
                """
                SELECT * FROM ng_business_ranks
                WHERE business_id=$1 AND rank_code=$2
                """,
                (int(business_id), str(rank_code)),
            )
            return dict(row) if row else None
        except Exception:
            return None

    def rank_label(self, ranks: list[dict], code: str) -> str:
        for r in ranks:
            if str(r.get("rank_code")) == str(code):
                return str(r.get("rank_label") or code)
        return str(code)

    async def owner_hourly_income(self, business_id: int) -> float:
        b = await self.get(business_id)
        if not b:
            return 0.0
        n = await self.member_count(business_id)
        per = float(b.get("owner_income_per_member") or DEFAULT_OWNER_INCOME_PER_MEMBER)
        empty = float(b.get("owner_income_empty") or DEFAULT_OWNER_INCOME_EMPTY)
        if n <= 0:
            return empty
        return float(n) * per

    # ── Admin: set owner ────────────────────────────────────────────────
    async def set_owner(self, admin_id: int, business_id: int, new_owner_id: int) -> str:
        b = await self.get(business_id)
        if not b:
            raise BusinessError("کسب‌وکار یافت نشد.")
        if not int(b.get("active") or 0):
            raise BusinessError("این کسب‌وکار غیرفعال است.")
        # verify player exists
        pl = await self.db.fetchrow(
            "SELECT player_id, display_name, username FROM ng_players WHERE player_id=$1",
            (int(new_owner_id),),
        )
        if not pl:
            raise BusinessError("بازیکن در دیتابیس یافت نشد. ابتدا باید ربات را استارت زده باشد.")
        old = b.get("owner_player_id")
        if old is not None and int(old) == int(new_owner_id):
            raise BusinessError("این بازیکن هم‌اکنون مالک است.")
        # one business ownership
        other = await self.db.fetchrow(
            """
            SELECT id, name FROM ng_businesses
            WHERE owner_player_id=$1 AND id<>$2 AND COALESCE(active,1)=1
            """,
            (int(new_owner_id), int(business_id)),
        )
        if other:
            raise BusinessError(f"این بازیکن هم‌اکنون مالک «{other.get('name')}» است.")
        now = iso()
        await self.db.execute(
            """
            UPDATE ng_businesses
            SET owner_player_id=$1, updated_at=$2
            WHERE id=$3
            """,
            (int(new_owner_id), now, int(business_id)),
        )
        hid = await self._next_id("ng_business_owner_history")
        try:
            await self.db.execute(
                """
                INSERT INTO ng_business_owner_history
                (id, business_id, old_owner, new_owner, by_admin, created_at)
                VALUES ($1,$2,$3,$4,$5,$6)
                """,
                (hid, int(business_id), int(old) if old is not None else None,
                 int(new_owner_id), int(admin_id), now),
            )
        except Exception:
            try:
                await self.db.execute(
                    """
                    INSERT INTO ng_business_owner_history
                    (business_id, old_owner, new_owner, by_admin, created_at)
                    VALUES ($1,$2,$3,$4,$5)
                    """,
                    (int(business_id), int(old) if old is not None else None,
                     int(new_owner_id), int(admin_id), now),
                )
            except Exception:
                log.exception("owner history")
        name = (pl.get("display_name") or pl.get("username") or str(new_owner_id))
        return f"✅ مالک «{b.get('name')}» به {name} (`{new_owner_id}`) تنظیم شد."

    async def clear_owner(self, admin_id: int, business_id: int) -> str:
        """Remove current owner without assigning a new one (admin only)."""
        if not await self.actor_is_biz_admin(admin_id):
            raise BusinessError("مجوز ندارید.")
        b = await self.get(business_id)
        if not b:
            raise BusinessError("کسب‌وکار یافت نشد.")
        old = b.get("owner_player_id")
        if old is None:
            raise BusinessError("این کسب‌وکار هم‌اکنون مالک ندارد.")
        now = iso()
        await self.db.execute(
            "UPDATE ng_businesses SET owner_player_id=NULL, updated_at=$1 WHERE id=$2",
            (now, int(business_id)),
        )
        hid = await self._next_id("ng_business_owner_history")
        try:
            await self.db.execute(
                """
                INSERT INTO ng_business_owner_history
                (id, business_id, old_owner, new_owner, by_admin, created_at)
                VALUES ($1,$2,$3,NULL,$4,$5)
                """,
                (hid, int(business_id), int(old), int(admin_id), now),
            )
        except Exception:
            try:
                await self.db.execute(
                    """
                    INSERT INTO ng_business_owner_history
                    (business_id, old_owner, new_owner, by_admin, created_at)
                    VALUES ($1,$2,NULL,$3,$4)
                    """,
                    (int(business_id), int(old), int(admin_id), now),
                )
            except Exception:
                log.exception("clear owner history")
        await self._tx(int(business_id), int(admin_id), "clear_owner", 0, f"old={old}")
        try:
            bot = getattr(self.g, "bot", None) or getattr(self.g, "_bot_ref", None)
            if bot and hasattr(bot, "send_message"):
                await bot.send_message(
                    int(old),
                    f"ℹ️ مالکیت شما بر کسب‌وکار «{b.get('name')}» توسط مدیریت لغو شد.",
                )
        except Exception:
            pass
        return f"✅ مالک فعلی (`{old}`) از «{b.get('name')}» حذف شد."

    async def kick_all_members(self, admin_id: int, business_id: int) -> str:
        """Kick every member with no rejoin cooldown (admin only)."""
        if not await self.actor_is_biz_admin(admin_id):
            raise BusinessError("مجوز ندارید.")
        b = await self.get(business_id)
        if not b:
            raise BusinessError("کسب‌وکار یافت نشد.")
        rows = await self.db.fetch(
            "SELECT player_id FROM ng_business_members WHERE business_id=$1",
            (int(business_id),),
        )
        ids = [int(r["player_id"]) for r in (rows or [])]
        await self.db.execute(
            "DELETE FROM ng_business_members WHERE business_id=$1",
            (int(business_id),),
        )
        await self.db.execute(
            """
            UPDATE ng_business_work_jobs SET status='cancelled'
            WHERE business_id=$1 AND status='active'
            """,
            (int(business_id),),
        )
        # clear rejoin blocks so they can join again immediately
        await self.db.execute(
            "DELETE FROM ng_business_rejoin_blocks WHERE business_id=$1",
            (int(business_id),),
        )
        await self._tx(int(business_id), int(admin_id), "kick_all", float(len(ids)), f"n={len(ids)}")
        bot = getattr(self.g, "bot", None) or getattr(self.g, "_bot_ref", None)
        for tid in ids:
            try:
                if bot and hasattr(bot, "send_message"):
                    await bot.send_message(
                        tid,
                        f"🚫 شما از کسب‌وکار «{b.get('name')}» توسط مدیریت اخراج شدید.\n"
                        f"محدودیت عضویت مجدد اعمال نشده است.",
                    )
            except Exception:
                pass
        return f"✅ {len(ids)} عضو از «{b.get('name')}» اخراج شدند (بدون محدودیت عضویت مجدد)."

    async def set_buy_price(self, admin_id: int, business_id: int, price: float) -> str:
        if not await self.actor_is_biz_admin(admin_id):
            raise BusinessError("مجوز ندارید.")
        price = float(price)
        if price < 0:
            raise BusinessError("مبلغ خرید نمی‌تواند منفی باشد.")
        b = await self.get(business_id)
        if not b:
            raise BusinessError("کسب‌وکار یافت نشد.")
        await self.db.execute(
            "UPDATE ng_businesses SET buy_price=$1, updated_at=$2 WHERE id=$3",
            (price, iso(), int(business_id)),
        )
        await self._tx(int(business_id), int(admin_id), "set_buy_price", price, "")
        return f"✅ قیمت خرید «{b.get('name')}» روی {fmt_money(price)} تنظیم شد."

    async def set_rank_salary_cap(
        self, admin_id: int, business_id: int, rank_code: str, cap: float
    ) -> str:
        if not await self.actor_is_biz_admin(admin_id):
            raise BusinessError("مجوز ندارید.")
        cap = float(cap)
        if cap < 0:
            raise BusinessError("سقف حقوق نمی‌تواند منفی باشد.")
        info = await self.rank_info(business_id, rank_code)
        if not info:
            raise BusinessError("رنک یافت نشد.")
        await self.db.execute(
            """
            UPDATE ng_business_ranks
            SET hourly_salary_cap=$1
            WHERE business_id=$2 AND rank_code=$3
            """,
            (cap, int(business_id), str(rank_code)),
        )
        await self._tx(
            int(business_id), int(admin_id), "set_rank_cap", cap, f"rank={rank_code}"
        )
        return (
            f"✅ سقف حقوق ساعتی رنک «{info.get('rank_label')}» "
            f"روی {fmt_money(cap)} تنظیم شد."
        )

    async def set_owner_income_per_member(
        self, admin_id: int, amount: float, business_id: int | None = None
    ) -> str:
        """Set hourly owner income per member (absolute amount, not millions).

        If business_id is None, updates ALL active businesses.
        """
        if not await self.actor_is_biz_admin(admin_id):
            raise BusinessError("مجوز ندارید.")
        amount = float(amount)
        if amount < 0:
            raise BusinessError("مبلغ نمی‌تواند منفی باشد.")
        now = iso()
        if business_id is not None:
            b = await self.get(int(business_id))
            if not b:
                raise BusinessError("کسب‌وکار یافت نشد.")
            await self.db.execute(
                """
                UPDATE ng_businesses
                SET owner_income_per_member=$1, updated_at=$2
                WHERE id=$3
                """,
                (amount, now, int(business_id)),
            )
            await self._tx(int(business_id), int(admin_id), "set_owner_income", amount, "single")
            return (
                f"✅ درآمد ساعتی مالک «{b.get('name')}» به‌ازای هر عضو "
                f"روی {fmt_money(amount)} تنظیم شد."
            )
        await self.db.execute(
            """
            UPDATE ng_businesses
            SET owner_income_per_member=$1, updated_at=$2
            WHERE COALESCE(active,1)=1
            """,
            (amount, now),
        )
        await self._tx(0, int(admin_id), "set_owner_income_all", amount, "all")
        return (
            f"✅ درآمد ساعتی مالک برای همه کسب‌وکارها به‌ازای هر عضو "
            f"روی {fmt_money(amount)} تنظیم شد.\n"
            f"(جایگزین مقدار پیش‌فرض ۲۰۰ میلیون)"
        )

    # ── Join fee settings ───────────────────────────────────────────────
    async def set_join_free(self, owner_id: int, business_id: int) -> str:
        await self._assert_owner_or_admin(owner_id, business_id, manage=True)
        await self.db.execute(
            """
            UPDATE ng_businesses
            SET join_free=1, join_fee=0, updated_at=$1
            WHERE id=$2
            """,
            (iso(), int(business_id)),
        )
        return "✅ ورود به کسب‌وکار رایگان شد."

    async def set_join_fee(self, owner_id: int, business_id: int, amount: float) -> str:
        await self._assert_owner_or_admin(owner_id, business_id, manage=True)
        amount = float(amount)
        if amount < JOIN_FEE_MIN or amount > JOIN_FEE_MAX:
            raise BusinessError(
                f"مبلغ ورود باید بین {fmt_money(JOIN_FEE_MIN)} تا {fmt_money(JOIN_FEE_MAX)} باشد."
            )
        await self.db.execute(
            """
            UPDATE ng_businesses
            SET join_free=0, join_fee=$1, updated_at=$2
            WHERE id=$3
            """,
            (amount, iso(), int(business_id)),
        )
        return f"✅ مبلغ ورود روی {fmt_money(amount)} تنظیم شد."

    # ── Membership ──────────────────────────────────────────────────────
    async def join(self, player_id: int, business_id: int) -> str:
        b = await self.get(business_id)
        if not b or not int(b.get("active") or 0):
            raise BusinessError("کسب‌وکار در دسترس نیست.")
        if await self.player_membership(player_id):
            raise BusinessError("شما هم‌اکنون عضو یک کسب‌وکار هستید.")
        # rejoin block
        blk = await self.db.fetchrow(
            """
            SELECT blocked_until FROM ng_business_rejoin_blocks
            WHERE player_id=$1 AND business_id=$2
            """,
            (int(player_id), int(business_id)),
        )
        if blk:
            until = parse_iso(blk.get("blocked_until"))
            if until and until > now_utc():
                left = int((until - now_utc()).total_seconds() // 60) + 1
                raise BusinessError(f"تا {left} دقیقه دیگر نمی‌توانید به این کسب‌وکار بپیوندید.")
            else:
                await self.db.execute(
                    "DELETE FROM ng_business_rejoin_blocks WHERE player_id=$1 AND business_id=$2",
                    (int(player_id), int(business_id)),
                )
        fee = 0.0
        free = int(b.get("join_free") or 0) == 1
        if not free:
            fee = float(b.get("join_fee") or 0)
            if fee < JOIN_FEE_MIN:
                raise BusinessError("مبلغ ورود نامعتبر است. با مالک تماس بگیرید.")
            bal = await self.player_balance(int(player_id))
            if bal < fee:
                raise BusinessError(
                    f"❌ موجودی شما برای ورود به این کسب‌وکار کافی نیست.\n\n"
                    f"💰 هزینه ورود: {fmt_money(fee)}\n"
                    f"💳 موجودی فعلی: {fmt_money(bal)}\n"
                    f"📌 حداقل مبلغ موردنیاز: {fmt_money(fee)}"
                )
        owner_id = b.get("owner_player_id")
        now = iso()
        if fee > 0 and not owner_id:
            raise BusinessError(
                "این کسب‌وکار فعلاً مالک ندارد؛ ورود پولی ممکن نیست. بعداً تلاش کنید."
            )
        # Transfer entry fee → owner treasury/cash (must be recorded)
        if fee > 0 and owner_id:
            await self.debit_player_money(
                int(player_id), fee, reason=f"biz_join_fee:{business_id}"
            )
            await self.credit_player_money(
                int(owner_id), fee, reason=f"biz_join_fee_in:{business_id}"
            )
            await self._tx(
                int(business_id),
                int(player_id),
                "join_fee",
                fee,
                f"to_owner={owner_id}",
            )
        ranks = await self.ranks_for(business_id)
        default_rank = "employee"
        if ranks:
            default_rank = str(ranks[0].get("rank_code") or "employee")
        try:
            await self.db.execute(
                """
                INSERT INTO ng_business_members
                (business_id, player_id, rank_code, salary_fund, hour_key, works_in_hour, joined_at)
                VALUES ($1,$2,$3,0,NULL,0,$4)
                """,
                (int(business_id), int(player_id), default_rank, now),
            )
        except Exception:
            mid = await self._next_id("ng_business_members")
            await self.db.execute(
                """
                INSERT INTO ng_business_members
                (id, business_id, player_id, rank_code, salary_fund, hour_key, works_in_hour, joined_at)
                VALUES ($1,$2,$3,$4,0,NULL,0,$5)
                """,
                (mid, int(business_id), int(player_id), default_rank, now),
            )
        # notify owner — explicit entry-fee message when paid
        if owner_id:
            try:
                bot = getattr(self.g, "bot", None) or getattr(self.g, "_bot_ref", None)
                pl = await self.db.fetchrow(
                    "SELECT display_name, username FROM ng_players WHERE player_id=$1",
                    (int(player_id),),
                )
                uname = (pl or {}).get("display_name") or (pl or {}).get("username") or str(player_id)
                if bot and hasattr(bot, "send_message"):
                    if fee > 0:
                        msg = (
                            f"🎉 عضو جدیدی به کسب‌وکار شما پیوست!\n\n"
                            f"🏢 کسب‌وکار: {b.get('name')}\n"
                            f"👤 عضو جدید: {uname}\n"
                            f"💵 به‌خاطر ورودی {fmt_money(fee)} پول دریافت کردید.\n\n"
                            f"✅ مبلغ ورودی مستقیماً به حساب (جیب) شما واریز و ثبت شد."
                        )
                    else:
                        msg = (
                            f"🎉 عضو جدیدی به کسب‌وکار شما پیوست!\n\n"
                            f"🏢 کسب‌وکار: {b.get('name')}\n"
                            f"👤 عضو جدید: {uname}\n"
                            f"💵 مبلغ دریافتی شما: ۰ (ورود رایگان)"
                        )
                    await bot.send_message(int(owner_id), msg)
            except Exception:
                log.exception("notify owner join")
        return f"✅ با موفقیت به «{b.get('name')}» پیوستید."

    async def kick(
        self,
        actor_id: int,
        business_id: int,
        target_id: int,
        cooldown_min: int,
    ) -> str:
        await self._assert_owner_or_admin(actor_id, business_id, manage=True)
        mem = await self.get_member(business_id, target_id)
        if not mem:
            raise BusinessError("این بازیکن عضو این کسب‌وکار نیست.")
        cooldown_min = int(cooldown_min)
        if cooldown_min < 0 or cooldown_min > KICK_COOLDOWN_MAX_MIN:
            raise BusinessError(f"مدت محدودیت باید بین ۰ تا {KICK_COOLDOWN_MAX_MIN} دقیقه باشد.")
        b = await self.get(business_id)
        await self.db.execute(
            "DELETE FROM ng_business_members WHERE business_id=$1 AND player_id=$2",
            (int(business_id), int(target_id)),
        )
        # cancel active work
        await self.db.execute(
            """
            UPDATE ng_business_work_jobs
            SET status='cancelled'
            WHERE business_id=$1 AND player_id=$2 AND status='active'
            """,
            (int(business_id), int(target_id)),
        )
        if cooldown_min > 0:
            until = iso(now_utc() + timedelta(minutes=cooldown_min))
            try:
                await self.db.execute(
                    """
                    INSERT INTO ng_business_rejoin_blocks (player_id, business_id, blocked_until)
                    VALUES ($1,$2,$3)
                    ON CONFLICT (player_id, business_id)
                    DO UPDATE SET blocked_until=$3
                    """,
                    (int(target_id), int(business_id), until),
                )
            except Exception:
                await self.db.execute(
                    "DELETE FROM ng_business_rejoin_blocks WHERE player_id=$1 AND business_id=$2",
                    (int(target_id), int(business_id)),
                )
                await self.db.execute(
                    """
                    INSERT INTO ng_business_rejoin_blocks (player_id, business_id, blocked_until)
                    VALUES ($1,$2,$3)
                    """,
                    (int(target_id), int(business_id), until),
                )
        try:
            bot = getattr(self.g, "bot", None) or getattr(self.g, "_bot_ref", None)
            if bot and hasattr(bot, "send_message"):
                await bot.send_message(
                    int(target_id),
                    f"🚫 شما از کسب‌وکار «{b.get('name')}» اخراج شدید.\n"
                    + (f"عضویت مجدد تا {cooldown_min} دقیقه محدود است." if cooldown_min else ""),
                )
        except Exception:
            pass
        return f"✅ عضو `{target_id}` اخراج شد." + (
            f" محدودیت عضویت مجدد: {cooldown_min} دقیقه." if cooldown_min else " بدون محدودیت زمانی."
        )

    async def set_member_rank(
        self, actor_id: int, business_id: int, target_id: int, rank_code: str
    ) -> str:
        await self._assert_owner_or_admin(actor_id, business_id, manage=True)
        mem = await self.get_member(business_id, target_id)
        if not mem:
            raise BusinessError("عضو یافت نشد.")
        info = await self.rank_info(business_id, rank_code)
        if not info:
            raise BusinessError("رنک نامعتبر است.")
        old = mem.get("rank_code")
        await self.db.execute(
            """
            UPDATE ng_business_members SET rank_code=$1
            WHERE business_id=$2 AND player_id=$3
            """,
            (str(rank_code), int(business_id), int(target_id)),
        )
        b = await self.get(business_id)
        try:
            bot = getattr(self.g, "bot", None) or getattr(self.g, "_bot_ref", None)
            if bot and hasattr(bot, "send_message"):
                await bot.send_message(
                    int(target_id),
                    f"🎖 رنک شما در «{b.get('name')}» به «{info.get('rank_label')}» تغییر کرد.",
                )
        except Exception:
            pass
        return f"✅ رنک از `{old}` به «{info.get('rank_label')}» تغییر کرد."

    # ── Warnings ────────────────────────────────────────────────────────
    async def add_warning(
        self, actor_id: int, business_id: int, target_id: int, reason: str
    ) -> str:
        await self._assert_owner_or_admin(actor_id, business_id, manage=True)
        reason = (reason or "").strip()
        if len(reason) < 2:
            raise BusinessError("دلیل اخطار الزامی است.")
        if not await self.get_member(business_id, target_id):
            raise BusinessError("عضو یافت نشد.")
        now = iso()
        try:
            await self.db.execute(
                """
                INSERT INTO ng_business_warnings
                (business_id, player_id, by_player_id, reason, created_at, active)
                VALUES ($1,$2,$3,$4,$5,1)
                """,
                (int(business_id), int(target_id), int(actor_id), reason[:500], now),
            )
        except Exception:
            wid = await self._next_id("ng_business_warnings")
            await self.db.execute(
                """
                INSERT INTO ng_business_warnings
                (id, business_id, player_id, by_player_id, reason, created_at, active)
                VALUES ($1,$2,$3,$4,$5,$6,1)
                """,
                (wid, int(business_id), int(target_id), int(actor_id), reason[:500], now),
            )
        cnt = await self.active_warning_count(business_id, target_id)
        b = await self.get(business_id)
        actor_name = await self._player_name(actor_id)
        try:
            bot = getattr(self.g, "bot", None) or getattr(self.g, "_bot_ref", None)
            if bot and hasattr(bot, "send_message"):
                await bot.send_message(
                    int(target_id),
                    f"⚠️ اخطار جدید برای شما ثبت شد.\n\n"
                    f"🏢 کسب‌وکار: {b.get('name')}\n"
                    f"👤 صادرکننده: {actor_name}\n"
                    f"📝 دلیل: {reason}\n"
                    f"🔢 تعداد اخطارهای فعال: {cnt}",
                )
        except Exception:
            pass
        return f"✅ اخطار ثبت شد. اخطارهای فعال: {cnt}"

    async def active_warnings(self, business_id: int, player_id: int) -> list[dict]:
        try:
            rows = await self.db.fetch(
                """
                SELECT * FROM ng_business_warnings
                WHERE business_id=$1 AND player_id=$2 AND COALESCE(active,1)=1
                ORDER BY id DESC
                """,
                (int(business_id), int(player_id)),
            )
            return [dict(r) for r in (rows or [])]
        except Exception:
            return []

    async def active_warning_count(self, business_id: int, player_id: int) -> int:
        return len(await self.active_warnings(business_id, player_id))

    async def deactivate_warning(self, actor_id: int, warning_id: int) -> str:
        row = await self.db.fetchrow(
            "SELECT * FROM ng_business_warnings WHERE id=$1", (int(warning_id),)
        )
        if not row:
            raise BusinessError("اخطار یافت نشد.")
        await self._assert_owner_or_admin(actor_id, int(row["business_id"]), manage=True)
        await self.db.execute(
            "UPDATE ng_business_warnings SET active=0 WHERE id=$1",
            (int(warning_id),),
        )
        return "✅ اخطار حذف (از اعتبار خارج) شد."

    async def deactivate_all_warnings(
        self, actor_id: int, business_id: int, target_id: int
    ) -> str:
        await self._assert_owner_or_admin(actor_id, business_id, manage=True)
        await self.db.execute(
            """
            UPDATE ng_business_warnings SET active=0
            WHERE business_id=$1 AND player_id=$2 AND COALESCE(active,1)=1
            """,
            (int(business_id), int(target_id)),
        )
        return "✅ تمام اخطارهای فعال این عضو از اعتبار خارج شد."

    # ── Work ────────────────────────────────────────────────────────────
    def _hour_key(self, when: datetime | None = None) -> str:
        t = when or now_tehran()
        if t.tzinfo is None:
            t = t.replace(tzinfo=TEHRAN)
        else:
            t = t.astimezone(TEHRAN)
        return t.strftime("%Y-%m-%d-%H")

    async def start_work(self, player_id: int) -> str:
        mem = await self.player_membership(player_id)
        if not mem:
            raise BusinessError("شما عضو هیچ کسب‌وکاری نیستید.")
        if is_no_work_rank(str(mem.get("rank_code") or "")):
            raise BusinessError("با رنک فعلی (فایر/سفر) امکان کار کردن ندارید.")
        active = await self.db.fetchrow(
            """
            SELECT id FROM ng_business_work_jobs
            WHERE player_id=$1 AND status='active'
            LIMIT 1
            """,
            (int(player_id),),
        )
        if active:
            raise BusinessError("یک شیفت کاری فعال دارید. تا پایان آن صبر کنید.")
        bid = int(mem["business_id"])
        info = await self.rank_info(bid, str(mem.get("rank_code") or "employee"))
        cap = float((info or {}).get("hourly_salary_cap") or 0)
        if cap <= 0:
            raise BusinessError("سقف حقوق این رنک صفر است.")
        hk = self._hour_key()
        works = int(mem.get("works_in_hour") or 0)
        if str(mem.get("hour_key") or "") != hk:
            works = 0
        if works >= WORK_CHUNKS_PER_HOUR:
            raise BusinessError(
                "سقف حقوق این ساعت تکمیل شده است.\n"
                "ساعت بعد می‌توانید دوباره کار کنید."
            )
        chunk = cap / float(WORK_CHUNKS_PER_HOUR)
        started = now_utc()
        ends = started + timedelta(seconds=WORK_DURATION_SEC)
        try:
            await self.db.execute(
                """
                INSERT INTO ng_business_work_jobs
                (business_id, player_id, started_at, ends_at, status, reward, hour_key)
                VALUES ($1,$2,$3,$4,'active',$5,$6)
                """,
                (bid, int(player_id), iso(started), iso(ends), chunk, hk),
            )
        except Exception:
            jid = await self._next_id("ng_business_work_jobs")
            await self.db.execute(
                """
                INSERT INTO ng_business_work_jobs
                (id, business_id, player_id, started_at, ends_at, status, reward, hour_key)
                VALUES ($1,$2,$3,$4,$5,'active',$6,$7)
                """,
                (jid, bid, int(player_id), iso(started), iso(ends), chunk, hk),
            )
        b = await self.get(bid)
        ranks = await self.ranks_for(bid)
        rl = self.rank_label(ranks, str(mem.get("rank_code")))
        return (
            f"💼 شیفت کاری شما آغاز شد!\n\n"
            f"🏢 محل کار: {b.get('name')}\n"
            f"🎖 رنک: {rl}\n\n"
            f"⏳ در حال انجام وظایف شغلی هستید...\n\n"
            f"این فرایند ۳ دقیقه زمان می‌برد.\n"
            f"لطفاً صبور باشید؛ پس از اتمام کار، نتیجه برای شما ارسال خواهد شد."
        )

    async def process_due_work_jobs(self) -> int:
        now_s = iso()
        try:
            rows = await self.db.fetch(
                """
                SELECT * FROM ng_business_work_jobs
                WHERE status='active' AND ends_at <= $1
                LIMIT 50
                """,
                (now_s,),
            )
        except Exception:
            log.exception("list due work")
            return 0
        n = 0
        for r in rows or []:
            try:
                await self._complete_work(dict(r))
                n += 1
            except Exception:
                log.exception("complete work %s", r.get("id"))
        return n

    async def _complete_work(self, job: dict) -> None:
        jid = int(job["id"])
        pid = int(job["player_id"])
        bid = int(job["business_id"])
        reward = float(job.get("reward") or 0)
        hk = str(job.get("hour_key") or self._hour_key())
        # still member?
        mem = await self.get_member(bid, pid)
        if not mem:
            await self.db.execute(
                "UPDATE ng_business_work_jobs SET status='cancelled', completed_at=$1 WHERE id=$2",
                (iso(), jid),
            )
            return
        if is_no_work_rank(str(mem.get("rank_code") or "")):
            await self.db.execute(
                "UPDATE ng_business_work_jobs SET status='cancelled', completed_at=$1 WHERE id=$2",
                (iso(), jid),
            )
            return
        info = await self.rank_info(bid, str(mem.get("rank_code") or "employee"))
        cap = float((info or {}).get("hourly_salary_cap") or 0)
        works = int(mem.get("works_in_hour") or 0)
        if str(mem.get("hour_key") or "") != hk:
            works = 0
        if works >= WORK_CHUNKS_PER_HOUR:
            await self.db.execute(
                "UPDATE ng_business_work_jobs SET status='cancelled', completed_at=$1 WHERE id=$2",
                (iso(), jid),
            )
            return
        # mark completed first (idempotent)
        cur = await self.db.fetchrow(
            "SELECT status FROM ng_business_work_jobs WHERE id=$1", (jid,)
        )
        if not cur or str(cur.get("status")) != "active":
            return
        await self.db.execute(
            """
            UPDATE ng_business_work_jobs
            SET status='done', completed_at=$1
            WHERE id=$2 AND status='active'
            """,
            (iso(), jid),
        )
        chunk = min(reward, cap / float(WORK_CHUNKS_PER_HOUR)) if cap > 0 else 0
        new_fund = float(mem.get("salary_fund") or 0) + chunk
        await self.db.execute(
            """
            UPDATE ng_business_members
            SET salary_fund=$1, hour_key=$2, works_in_hour=$3
            WHERE business_id=$4 AND player_id=$5
            """,
            (new_fund, hk, works + 1, bid, pid),
        )
        await self._tx(bid, pid, "work_reward", chunk, f"job={jid}")
        b = await self.get(bid)
        try:
            bot = getattr(self.g, "bot", None) or getattr(self.g, "_bot_ref", None)
            if bot and hasattr(bot, "send_message"):
                await bot.send_message(
                    pid,
                    f"✅ کار شما با موفقیت به پایان رسید!\n\n"
                    f"🏢 کسب‌وکار: {b.get('name')}\n"
                    f"💵 مبلغ افزوده‌شده به صندوق: {fmt_money(chunk)}\n"
                    f"💰 موجودی فعلی صندوق: {fmt_money(new_fund)}\n\n"
                    f"حقوق شما به صندوق حقوق منتقل شد.\n"
                    f"📌 امکان برداشت در بازه زمانی تعیین‌شده وجود دارد.",
                )
        except Exception:
            log.exception("notify work done")

    # ── Salary withdraw ─────────────────────────────────────────────────
    async def withdraw_salary(self, player_id: int) -> str:
        mem = await self.player_membership(player_id)
        if not mem:
            raise BusinessError("عضو هیچ کسب‌وکاری نیستید.")
        fund = float(mem.get("salary_fund") or 0)
        if fund <= 0:
            raise BusinessError("صندوق حقوق شما خالی است.")
        bid = int(mem["business_id"])
        full = withdraw_is_full_rate()
        if full:
            tax = 0.0
            net = fund
        else:
            tax = fund * 0.30
            net = fund * 0.70
        if net <= 0:
            raise BusinessError("مبلغ قابل برداشت صفر است.")

        # Claim fund: only the UPDATE that matches current fund may credit
        status = await self.db.execute(
            """
            UPDATE ng_business_members SET salary_fund=0
            WHERE business_id=$1 AND player_id=$2 AND ABS(salary_fund - $3) < 0.01
            """,
            (bid, int(player_id), fund),
        )
        # asyncpg: "UPDATE 1" / "UPDATE 0"
        matched = False
        try:
            matched = str(status or "").strip().upper() in ("UPDATE 1", "UPDATE 1") or str(
                status or ""
            ).endswith(" 1")
            if not matched and str(status or "").upper().startswith("UPDATE"):
                # parse "UPDATE N"
                parts = str(status).split()
                matched = len(parts) >= 2 and int(float(parts[-1])) >= 1
        except Exception:
            matched = False
        if not matched:
            # verify: if already zero, someone else claimed
            check = await self.get_member(bid, player_id)
            left = float((check or {}).get("salary_fund") or 0)
            if left <= 1e-6:
                raise BusinessError("این حقوق قبلاً برداشت شده است.")
            raise BusinessError("لطفاً دوباره تلاش کنید.")

        try:
            await self.credit_player_money(
                int(player_id), net, reason=f"biz_salary:{bid}"
            )
        except Exception as e:
            try:
                await self.db.execute(
                    """
                    UPDATE ng_business_members SET salary_fund=$1
                    WHERE business_id=$2 AND player_id=$3 AND salary_fund=0
                    """,
                    (fund, bid, int(player_id)),
                )
            except Exception:
                log.exception("restore salary_fund after failed credit")
            raise BusinessError(f"واریز ناموفق بود: {e}")
        await self._tx(bid, player_id, "salary_withdraw", net, f"tax={tax:.0f}")
        b = await self.get(bid)
        return (
            f"✅ برداشت حقوق انجام شد!\n\n"
            f"🏢 کسب‌وکار: {b.get('name')}\n"
            f"💵 مبلغ اولیه: {fmt_money(fund)}\n"
            f"🏛 مالیات: {fmt_money(tax)}\n"
            f"💰 دریافتی نهایی: {fmt_money(net)}\n\n"
            f"واریز به حساب (خزانه کشور) شما با موفقیت انجام شد."
        )

    # ── Owner hourly payout ─────────────────────────────────────────────
    def _period_key(self, when: datetime | None = None) -> str:
        t = when or now_utc()
        # floor to hour UTC for stable unique key
        return t.astimezone(timezone.utc).strftime("%Y-%m-%d-%H")

    async def process_owner_payouts(self) -> int:
        """Pay owners once per hour period. Returns number of payouts."""
        businesses = await self.list_businesses(active_only=True)
        period = self._period_key()
        n = 0
        for b in businesses:
            owner = b.get("owner_player_id")
            if not owner:
                continue
            bid = int(b["id"])
            # already paid this period?
            exists = await self.db.fetchrow(
                """
                SELECT id FROM ng_business_owner_payouts
                WHERE business_id=$1 AND period_key=$2
                """,
                (bid, period),
            )
            if exists:
                continue
            # require at least ~55 min since last payout if any (avoid burst on first boot within same hour is ok via unique)
            members = await self.member_count(bid)
            amount = await self.owner_hourly_income(bid)
            if amount <= 0:
                continue
            now = iso()
            try:
                await self.db.execute(
                    """
                    INSERT INTO ng_business_owner_payouts
                    (business_id, owner_player_id, members_count, amount, period_key, created_at)
                    VALUES ($1,$2,$3,$4,$5,$6)
                    """,
                    (bid, int(owner), members, amount, period, now),
                )
            except Exception:
                # unique conflict or need id
                try:
                    pid_row = await self._next_id("ng_business_owner_payouts")
                    await self.db.execute(
                        """
                        INSERT INTO ng_business_owner_payouts
                        (id, business_id, owner_player_id, members_count, amount, period_key, created_at)
                        VALUES ($1,$2,$3,$4,$5,$6,$7)
                        """,
                        (pid_row, bid, int(owner), members, amount, period, now),
                    )
                except Exception:
                    continue  # already paid
            # Credit country treasury (visible balance) — not cash-only
            try:
                await self.credit_player_money(
                    int(owner), amount, reason=f"biz_owner_income:{bid}:{period}"
                )
            except Exception:
                log.exception("owner income credit failed bid=%s owner=%s", bid, owner)
                # do not remove payout row — prevents spam retries same hour; log for manual fix
            await self.db.execute(
                "UPDATE ng_businesses SET last_owner_payout_at=$1 WHERE id=$2",
                (now, bid),
            )
            await self._tx(bid, int(owner), "owner_income", amount, f"members={members}")
            try:
                bot = getattr(self.g, "bot", None) or getattr(self.g, "_bot_ref", None)
                if bot and hasattr(bot, "send_message"):
                    await bot.send_message(
                        int(owner),
                        f"💰 درآمد کسب‌وکار شما واریز شد!\n\n"
                        f"🏢 کسب‌وکار: {b.get('name')}\n"
                        f"👥 تعداد اعضا: {members}\n"
                        f"💵 مبلغ واریزی: {fmt_money(amount)}\n\n"
                        f"✅ این مبلغ به خزانه کشور / حساب شما اضافه شد.",
                    )
            except Exception:
                log.exception("notify owner income")
            n += 1
        return n

    # ── Helpers ─────────────────────────────────────────────────────────
    async def _player_country_code(self, pid: int) -> str | None:
        """Live owned country code for a player (preferred over stale cache)."""
        pid = int(pid)
        try:
            if hasattr(self.g, "resolve_country_for_player"):
                code = await self.g.resolve_country_for_player(pid)
                if code:
                    return str(code)
        except Exception:
            log.exception("resolve_country_for_player %s", pid)
        try:
            row = await self.db.fetchrow(
                """
                SELECT country_code FROM ng_countries
                WHERE owner_player_id=$1 AND COALESCE(is_destroyed,0)=0
                ORDER BY country_code LIMIT 1
                """,
                (pid,),
            )
            if row and row.get("country_code"):
                return str(row["country_code"])
        except Exception:
            log.exception("lookup country for pid %s", pid)
        return None

    async def credit_player_money(
        self, pid: int, amount: float, *, reason: str = "business"
    ) -> None:
        """Credit money where the player actually sees it: country treasury (+ cash sync).

        World War UI shows country treasury, not ng_players.cash alone.
        If the player has no country, fall back to persistent cash only.
        """
        amount = float(amount)
        if amount <= 0:
            return
        pid = int(pid)
        code = await self._player_country_code(pid)
        if code and hasattr(self.g, "adjust_treasury"):
            try:
                await self.g.adjust_treasury(
                    code, amount, actor=pid, reason=reason, allow_negative=False
                )
                return
            except Exception:
                log.exception("adjust_treasury credit pid=%s code=%s amt=%s", pid, code, amount)
        # fallback: cash only (no country / adjust failed)
        try:
            cash = await self.g.get_player_cash(pid)
            await self.g.set_player_cash(pid, float(cash) + amount)
        except Exception:
            log.exception("cash credit fallback pid=%s amt=%s", pid, amount)

    async def debit_player_money(
        self, pid: int, amount: float, *, reason: str = "business"
    ) -> None:
        """Debit from country treasury (preferred) or cash."""
        amount = float(amount)
        if amount <= 0:
            return
        pid = int(pid)
        code = await self._player_country_code(pid)
        if code and hasattr(self.g, "adjust_treasury"):
            try:
                await self.g.adjust_treasury(
                    code, -amount, actor=pid, reason=reason, allow_negative=False
                )
                return
            except Exception as e:
                # try cash if treasury insufficient
                log.warning("treasury debit failed pid=%s: %s — trying cash", pid, e)
        cash = await self.g.get_player_cash(pid)
        if cash + 1e-6 < amount:
            raise BusinessError(
                f"❌ موجودی کافی نیست.\n💰 لازم: {fmt_money(amount)}\n💳 موجودی: {fmt_money(cash)}"
            )
        await self.g.set_player_cash(pid, float(cash) - amount)

    async def player_balance(self, pid: int) -> float:
        """Best visible balance: max(treasury, cash) like shop does."""
        pid = int(pid)
        bal = 0.0
        try:
            cash = float(await self.g.get_player_cash(pid) or 0)
            bal = max(bal, cash)
        except Exception:
            pass
        code = await self._player_country_code(pid)
        if code:
            try:
                row = await self.db.fetchrow(
                    "SELECT treasury FROM ng_countries WHERE country_code=$1",
                    (code,),
                )
                if row:
                    bal = max(bal, float(row.get("treasury") or 0))
            except Exception:
                pass
        return bal

    async def _tx(
        self, business_id: int, player_id: int | None, kind: str, amount: float, meta: str = ""
    ) -> None:
        try:
            await self.db.execute(
                """
                INSERT INTO ng_business_tx
                (business_id, player_id, kind, amount, meta, created_at)
                VALUES ($1,$2,$3,$4,$5,$6)
                """,
                (int(business_id), int(player_id) if player_id else None, kind, float(amount), meta[:300], iso()),
            )
        except Exception:
            try:
                tid = await self._next_id("ng_business_tx")
                await self.db.execute(
                    """
                    INSERT INTO ng_business_tx
                    (id, business_id, player_id, kind, amount, meta, created_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7)
                    """,
                    (tid, int(business_id), int(player_id) if player_id else None, kind, float(amount), meta[:300], iso()),
                )
            except Exception:
                log.exception("biz tx")

    async def _player_name(self, pid: int) -> str:
        try:
            p = await self.db.fetchrow(
                "SELECT display_name, username FROM ng_players WHERE player_id=$1",
                (int(pid),),
            )
            if p:
                return str(p.get("display_name") or p.get("username") or pid)
        except Exception:
            pass
        return str(pid)

    async def _assert_owner_or_admin(
        self, actor_id: int, business_id: int, manage: bool = False
    ) -> None:
        b = await self.get(business_id)
        if not b:
            raise BusinessError("کسب‌وکار یافت نشد.")
        owner = b.get("owner_player_id")
        if owner is not None and int(owner) == int(actor_id):
            return
        if await self.actor_is_biz_admin(actor_id):
            return
        raise BusinessError("مجوز این عملیات را ندارید.")

    async def actor_is_biz_admin(self, pid: int) -> bool:
        g = self.g
        try:
            if hasattr(g, "is_primary_owner") and g.is_primary_owner(int(pid)):
                return True
        except Exception:
            pass
        adm = getattr(g, "admin_sys", None)
        if not adm:
            return False
        try:
            rk = await adm.get_rank(int(pid))
            if rk and str(rk).lower() in BIZ_ADMIN_RANKS:
                return True
            # founder/owner aliases
            if rk and str(rk).lower() in ("creator", "manager", "director", "country_manager"):
                return True
        except Exception:
            pass
        return False

    async def list_members_page(
        self, business_id: int, page: int = 0, per_page: int = 8
    ) -> tuple[list[dict], int]:
        page = max(0, int(page))
        per_page = max(1, min(20, int(per_page)))
        try:
            total_row = await self.db.fetchrow(
                "SELECT COUNT(*) AS c FROM ng_business_members WHERE business_id=$1",
                (int(business_id),),
            )
            total = int((total_row or {}).get("c") or 0)
            rows = await self.db.fetch(
                """
                SELECT m.*, p.display_name, p.username, p.country_code
                FROM ng_business_members m
                LEFT JOIN ng_players p ON p.player_id = m.player_id
                WHERE m.business_id=$1
                ORDER BY m.joined_at
                LIMIT $2 OFFSET $3
                """,
                (int(business_id), per_page, page * per_page),
            )
            return [dict(r) for r in (rows or [])], total
        except Exception:
            log.exception("list_members_page")
            return [], 0
