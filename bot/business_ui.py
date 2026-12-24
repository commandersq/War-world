"""UI handlers for Business (کسب‌وکار) system — player + admin."""
from __future__ import annotations

import logging
import re

from modules.ng.businesses import (
    BusinessError,
    fmt_money,
    JOIN_FEE_MIN,
    JOIN_FEE_MAX,
    is_no_work_rank,
    withdraw_is_full_rate,
)

log = logging.getLogger(__name__)


def _ik(rows):
    from bot.ng_ui import ik
    return ik(rows)


def _cancel():
    from bot.ng_ui import cancel_row
    return cancel_row()


async def _biz(game):
    b = getattr(game, "businesses", None)
    if b is None:
        from modules.ng.businesses import BusinessService
        game.businesses = BusinessService(game)
        await game.businesses.ensure_schema()
        b = game.businesses
    return b


async def _player_label(game, pid: int) -> str:
    try:
        p = await game.db.fetchrow(
            "SELECT display_name, username FROM ng_players WHERE player_id=$1",
            (int(pid),),
        )
        if p:
            return str(p.get("display_name") or p.get("username") or pid)
    except Exception:
        pass
    return str(pid)


# ── Entry from more menu ────────────────────────────────────────────────

async def open_business_hub(game, pid: int, out) -> None:
    """Route player to owner / member / public list panel."""
    biz = await _biz(game)
    owned = await biz.owned_business(pid)
    if owned:
        await show_owner_panel(game, pid, int(owned["id"]), out)
        return
    mem = await biz.player_membership(pid)
    if mem:
        await show_member_panel(game, pid, out)
        return
    await show_public_list(game, pid, out)


async def show_public_list(game, pid: int, out) -> None:
    biz = await _biz(game)
    rows_b = await biz.list_businesses(active_only=True)
    lines = ["🏢 کسب‌وکارها\n", "فهرست کسب‌وکارهای فعال:\n"]
    btns = []
    for b in rows_b:
        oid = b.get("owner_player_id")
        if oid:
            oname = await _player_label(game, int(oid))
            owner_s = oname
        else:
            owner_s = "بدون مالک"
        n = await biz.member_count(int(b["id"]))
        free = int(b.get("join_free") or 0) == 1
        fee_s = "رایگان" if free else fmt_money(float(b.get("join_fee") or 0))
        lines.append(f"• {b.get('name')} | مالک: {owner_s} | اعضا: {n} | ورود: {fee_s}")
        btns.append([(f"{b.get('name')}", f"biz:view:{b['id']}")])
    if not rows_b:
        lines.append("هنوز کسب‌وکاری تعریف نشده است.")
    btns.append([("🏠 خانه", "ng:home")])
    await out("\n".join(lines), _ik(btns))


async def show_owner_panel(game, pid: int, business_id: int, out, admin_view: bool = False) -> None:
    biz = await _biz(game)
    b = await biz.get(business_id)
    if not b:
        await out("❌ کسب‌وکار یافت نشد.")
        return
    n = await biz.member_count(business_id)
    income = await biz.owner_hourly_income(business_id)
    free = int(b.get("join_free") or 0) == 1
    fee_s = "🆓 رایگان" if free else fmt_money(float(b.get("join_fee") or 0))
    title = "🏢 مدیریت کسب‌وکار" + (" (نظارت ادمین)" if admin_view else "")
    text = (
        f"{title}\n\n"
        f"🏷 نام: {b.get('name')}\n"
        f"👥 تعداد اعضا: {n}\n"
        f"💵 مبلغ ورودی: {fee_s}\n"
        f"⏱ درآمد ساعتی مالک: {fmt_money(income)}\n"
    )
    if admin_view:
        ow = b.get("owner_player_id")
        text += f"👑 مالک واقعی: {await _player_label(game, int(ow)) if ow else '—'}\n"
        text += f"🏷 قیمت خرید: {fmt_money(float(b.get('buy_price') or 0))}\n"
        text += f"📈 درآمد/عضو: {fmt_money(float(b.get('owner_income_per_member') or 0))}\n"
    rows = [
        [("👥 مشاهده اعضا", f"biz:members:{business_id}:0")],
        [("💰 تنظیم مبلغ ورود", f"biz:feemenu:{business_id}")],
    ]
    if admin_view:
        rows.append([("👑 تنظیم مالک جدید", f"biz:setowner:{business_id}")])
        rows.append([("🗑 حذف مالک فعلی", f"biz:adm:clearowner:{business_id}")])
        rows.append([("🚫 اخراج همه اعضا", f"biz:adm:kickall:{business_id}")])
        rows.append([("🏷 تنظیم مبلغ خرید", f"biz:adm:buyprice:{business_id}")])
        rows.append([("🎖 تنظیم رنک‌ها / حقوق", f"biz:adm:ranks:{business_id}")])
        rows.append([("⏱ درآمد ساعتی هر عضو", f"biz:adm:income:{business_id}")])
        rows.append([("↩️ لیست کسب‌وکارها", "ad:biz")])
    else:
        rows.append([("🏠 خانه", "ng:home")])
    await out(text, _ik(rows))


async def show_member_panel(game, pid: int, out) -> None:
    biz = await _biz(game)
    mem = await biz.player_membership(pid)
    if not mem:
        await show_public_list(game, pid, out)
        return
    bid = int(mem["business_id"])
    ranks = await biz.ranks_for(bid)
    rl = biz.rank_label(ranks, str(mem.get("rank_code") or ""))
    info = await biz.rank_info(bid, str(mem.get("rank_code") or ""))
    cap = float((info or {}).get("hourly_salary_cap") or 0)
    fund = float(mem.get("salary_fund") or 0)
    text = (
        f"🏢 کسب‌وکار شما\n\n"
        f"🏷 نام: {mem.get('business_name')}\n"
        f"🎖 رنک شما: {rl}\n"
        f"💰 صندوق حقوق: {fmt_money(fund)}\n"
        f"📊 حداکثر حقوق ساعتی رنک: {fmt_money(cap)}\n"
    )
    rows = [
        [("💼 کار کردن", "biz:work")],
        [("💰 صندوق حقوق", "biz:fund")],
        [("🏠 خانه", "ng:home")],
    ]
    await out(text, _ik(rows))


# ── Callback router ─────────────────────────────────────────────────────

async def handle_business_callback(game, bot, cq, pid, data, out) -> bool:
    if not data or not str(data).startswith("biz:"):
        return False
    data = str(data).strip()
    biz = await _biz(game)
    parts = data.split(":")

    if data == "biz:hub":
        await open_business_hub(game, pid, out)
        return True

    if data.startswith("biz:view:"):
        bid = int(parts[-1])
        b = await biz.get(bid)
        if not b:
            await out("❌ یافت نشد.")
            return True
        n = await biz.member_count(bid)
        free = int(b.get("join_free") or 0) == 1
        fee_s = "رایگان" if free else fmt_money(float(b.get("join_fee") or 0))
        ow = b.get("owner_player_id")
        text = (
            f"{b.get('name')}\n\n"
            f"{b.get('description') or ''}\n\n"
            f"👑 مالک: {await _player_label(game, int(ow)) if ow else 'بدون مالک'}\n"
            f"👥 اعضا: {n}\n"
            f"💵 ورود: {fee_s}\n"
            f"🏷 قیمت اسمی: {fmt_money(float(b.get('buy_price') or 0))}\n"
        )
        rows = []
        if ow and int(ow) == int(pid):
            rows.append([("🛠 پنل مالک", f"biz:owner:{bid}")])
        elif await biz.get_member(bid, pid):
            rows.append([("🛠 پنل عضویت", "biz:hub")])
        elif ow:
            rows.append([("✅ درخواست عضویت / ورود", f"biz:join:{bid}")])
        else:
            rows.append([("ℹ️ بدون مالک — از ادمین درخواست مالکیت کنید", "biz:hub")])
        rows.append([("↩️ لیست", "biz:hub"), ("🏠 خانه", "ng:home")])
        await out(text, _ik(rows))
        return True

    if data.startswith("biz:owner:") or data.startswith("biz:adm:panel:"):
        bid = int(parts[-1])
        b = await biz.get(bid)
        if not b:
            await out("❌ یافت نشد.")
            return True
        is_owner = b.get("owner_player_id") is not None and int(b["owner_player_id"]) == int(pid)
        is_adm = await biz.actor_is_biz_admin(pid)
        force_admin = data.startswith("biz:adm:panel:")
        if force_admin and not is_adm:
            await out("❌ فقط مدیران مجاز.")
            return True
        if not is_owner and not is_adm:
            await out("❌ فقط مالک یا ادمین مجاز.")
            return True
        # From /aduty list always show admin tools; also if staff has biz access
        await show_owner_panel(
            game, pid, bid, out, admin_view=bool(is_adm or force_admin)
        )
        return True

    if data.startswith("biz:join:"):
        bid = int(parts[-1])
        try:
            msg = await biz.join(pid, bid)
        except BusinessError as e:
            await out(str(e))
            return True
        except Exception as e:
            log.exception("join")
            await out(f"❌ {e}")
            return True
        await out(msg, _ik([[("🏢 کسب‌وکار من", "biz:hub"), ("🏠 خانه", "ng:home")]]))
        return True

    if data.startswith("biz:feemenu:"):
        bid = int(parts[-1])
        try:
            await biz._assert_owner_or_admin(pid, bid, manage=True)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(
            "💰 تنظیم مبلغ ورود\n\n"
            "🆓 رایگان کردن ورود یا تعیین مبلغ بین "
            f"{fmt_money(JOIN_FEE_MIN)} تا {fmt_money(JOIN_FEE_MAX)}",
            _ik([
                [("🆓 رایگان کردن ورود", f"biz:feefree:{bid}")],
                [("💵 تعیین مبلغ", f"biz:feeset:{bid}")],
                [("↩️ بازگشت", f"biz:owner:{bid}")],
            ]),
        )
        return True

    if data.startswith("biz:feefree:"):
        bid = int(parts[-1])
        try:
            msg = await biz.set_join_free(pid, bid)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(msg, _ik([[("↩️", f"biz:owner:{bid}")]]))
        return True

    if data.startswith("biz:feeset:"):
        bid = int(parts[-1])
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_set_fee", business_id=bid)
        await out(
            f"مبلغ ورود را به عدد بفرستید ({fmt_money(JOIN_FEE_MIN)} تا {fmt_money(JOIN_FEE_MAX)}):",
            _ik([_cancel()]),
        )
        return True

    if data.startswith("biz:members:"):
        # biz:members:{bid}:{page}
        bid = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 0
        try:
            await biz._assert_owner_or_admin(pid, bid, manage=True)
        except BusinessError as e:
            await out(str(e))
            return True
        members, total = await biz.list_members_page(bid, page, 8)
        ranks = await biz.ranks_for(bid)
        if not members:
            await out(
                "هنوز عضوی در این کسب‌وکار نیست.",
                _ik([[("↩️", f"biz:owner:{bid}")]]),
            )
            return True
        pages = max(1, (total + 7) // 8)
        btns = []
        for m in members:
            name = m.get("display_name") or m.get("username") or str(m.get("player_id"))
            rl = biz.rank_label(ranks, str(m.get("rank_code") or ""))
            btns.append([(f"{name} | {rl}"[:60], f"biz:mem:{bid}:{m['player_id']}")])
        nav = []
        if page > 0:
            nav.append(("⬅️ قبل", f"biz:members:{bid}:{page-1}"))
        if page + 1 < pages:
            nav.append(("➡️ بعد", f"biz:members:{bid}:{page+1}"))
        if nav:
            btns.append(nav)
        btns.append([("↩️ بازگشت", f"biz:owner:{bid}")])
        await out(f"👥 اعضا — صفحه {page+1}/{pages} (کل: {total})", _ik(btns))
        return True

    if data.startswith("biz:mem:") and data.count(":") == 3:
        _, _, bid_s, tid_s = parts
        bid, tid = int(bid_s), int(tid_s)
        try:
            await biz._assert_owner_or_admin(pid, bid, manage=True)
        except BusinessError as e:
            await out(str(e))
            return True
        mem = await biz.get_member(bid, tid)
        if not mem:
            await out("عضو یافت نشد.", _ik([[("↩️", f"biz:members:{bid}:0")]]))
            return True
        ranks = await biz.ranks_for(bid)
        rl = biz.rank_label(ranks, str(mem.get("rank_code") or ""))
        info = await biz.rank_info(bid, str(mem.get("rank_code") or ""))
        cap = float((info or {}).get("hourly_salary_cap") or 0)
        fund = float(mem.get("salary_fund") or 0)
        p = await game.db.fetchrow(
            "SELECT display_name, username, country_code FROM ng_players WHERE player_id=$1",
            (tid,),
        )
        un = (p or {}).get("username")
        ident = f"@{un}" if un else str(tid)
        cname = "—"
        cc = (p or {}).get("country_code")
        if cc:
            try:
                crow = await game.db.fetchrow(
                    "SELECT name_fa, flag FROM ng_countries WHERE country_code=$1", (cc,)
                )
                if crow:
                    cname = f"{crow.get('flag') or ''} {crow.get('name_fa') or cc}".strip()
            except Exception:
                cname = str(cc)
        warns = await biz.active_warning_count(bid, tid)
        text = (
            f"👤 اطلاعات عضو\n\n"
            f"• نام: {(p or {}).get('display_name') or ident}\n"
            f"• رنک: {rl}\n"
            f"• صندوق حقوق: {fmt_money(fund)} / سقف ساعتی {fmt_money(cap)}\n"
            f"• شناسه: {ident}\n"
            f"• کشور: {cname}\n"
            f"• اخطارهای فعال: {warns}\n"
        )
        rows = [
            [("🚫 اخراج از کسب‌وکار", f"biz:kickask:{bid}:{tid}")],
            [("🎖 تغییر رنک", f"biz:rankmenu:{bid}:{tid}")],
            [("⚠️ دادن اخطار", f"biz:warn:{bid}:{tid}")],
            [("🗑 حذف یک اخطار", f"biz:warnlist:{bid}:{tid}")],
            [("🧹 حذف تمام اخطارها", f"biz:warnclear:{bid}:{tid}")],
            [("↩️ اعضا", f"biz:members:{bid}:0")],
        ]
        await out(text, _ik(rows))
        return True

    if data.startswith("biz:kickask:"):
        bid, tid = int(parts[2]), int(parts[3])
        name = await _player_label(game, tid)
        b = await biz.get(bid)
        await out(
            f"⚠️ آیا از اخراج این عضو اطمینان دارید؟\n\n"
            f"👤 عضو: {name}\n🏢 کسب‌وکار: {b.get('name')}\n\n"
            f"در صورت تأیید، عضویت او پایان می‌یابد.",
            _ik([
                [("✅ تأیید اخراج", f"biz:kickgo:{bid}:{tid}")],
                [("❌ انصراف", f"biz:mem:{bid}:{tid}")],
            ]),
        )
        return True

    if data.startswith("biz:kickgo:"):
        bid, tid = int(parts[2]), int(parts[3])
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_kick_cd", business_id=bid, target=tid)
        await out(
            "⏳ چه مدت برای عضویت مجدد این بازیکن محدودیت اعمال شود؟\n\n"
            "عدد را بین ۰ تا ۱۰۰ دقیقه وارد کنید.",
            _ik([_cancel()]),
        )
        return True

    if data.startswith("biz:rankmenu:"):
        bid, tid = int(parts[2]), int(parts[3])
        ranks = await biz.ranks_for(bid)
        btns = []
        for r in ranks:
            btns.append([(
                f"{r.get('rank_label')} ({fmt_money(r.get('hourly_salary_cap') or 0)})",
                f"biz:setrank:{bid}:{tid}:{r.get('rank_code')}",
            )])
        btns.append([("↩️", f"biz:mem:{bid}:{tid}")])
        await out("🎖 رنک جدید را انتخاب کنید:", _ik(btns))
        return True

    if data.startswith("biz:setrank:"):
        bid, tid, rc = int(parts[2]), int(parts[3]), parts[4]
        try:
            msg = await biz.set_member_rank(pid, bid, tid, rc)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(msg, _ik([[("↩️", f"biz:mem:{bid}:{tid}")]]))
        return True

    if data.startswith("biz:warn:") and data.count(":") == 3:
        bid, tid = int(parts[2]), int(parts[3])
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_warn", business_id=bid, target=tid)
        await out(
            "⚠️ دلیل اخطار را وارد کنید:\n\nلطفاً دلیل را به‌صورت واضح بنویسید.",
            _ik([_cancel()]),
        )
        return True

    if data.startswith("biz:warnlist:"):
        bid, tid = int(parts[2]), int(parts[3])
        warns = await biz.active_warnings(bid, tid)
        if not warns:
            await out("اخطار فعالی نیست.", _ik([[("↩️", f"biz:mem:{bid}:{tid}")]]))
            return True
        btns = []
        for w in warns:
            lab = f"#{w['id']} | {(w.get('reason') or '')[:40]}"
            btns.append([(lab, f"biz:warndel:{w['id']}:{bid}:{tid}")])
        btns.append([("↩️", f"biz:mem:{bid}:{tid}")])
        await out("اخطار فعال برای حذف:", _ik(btns))
        return True

    if data.startswith("biz:warndel:"):
        wid, bid, tid = int(parts[2]), int(parts[3]), int(parts[4])
        try:
            msg = await biz.deactivate_warning(pid, wid)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(msg, _ik([[("↩️", f"biz:mem:{bid}:{tid}")]]))
        return True

    if data.startswith("biz:warnclear:"):
        bid, tid = int(parts[2]), int(parts[3])
        await out(
            "آیا همه اخطارهای فعال این عضو حذف شوند؟",
            _ik([
                [("✅ بله", f"biz:warnclearok:{bid}:{tid}")],
                [("❌ خیر", f"biz:mem:{bid}:{tid}")],
            ]),
        )
        return True

    if data.startswith("biz:warnclearok:"):
        bid, tid = int(parts[2]), int(parts[3])
        try:
            msg = await biz.deactivate_all_warnings(pid, bid, tid)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(msg, _ik([[("↩️", f"biz:mem:{bid}:{tid}")]]))
        return True

    if data == "biz:work":
        try:
            msg = await biz.start_work(pid)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(msg, _ik([[("🏢 پنل", "biz:hub")]]))
        return True

    if data == "biz:fund":
        mem = await biz.player_membership(pid)
        if not mem:
            await out("عضو نیستید.")
            return True
        fund = float(mem.get("salary_fund") or 0)
        info = await biz.rank_info(int(mem["business_id"]), str(mem.get("rank_code") or ""))
        cap = float((info or {}).get("hourly_salary_cap") or 0)
        rate = "۱۰۰٪ (ساعت مجاز)" if withdraw_is_full_rate() else "۷۰٪ + ۳۰٪ مالیات"
        text = (
            f"💰 صندوق حقوق شما\n\n"
            f"🏢 کسب‌وکار: {mem.get('business_name')}\n\n"
            f"💵 حقوق جمع‌شده:\n{fmt_money(fund)} / سقف ساعتی {fmt_money(cap)}\n\n"
            f"🕒 زمان برداشت حقوق:\n"
            f"از ساعت ۱۸:۰۰ تا ۰۰:۰۰ می‌توانید ۱۰۰٪ حقوق را دریافت کنید.\n"
            f"در سایر ساعات فقط ۷۰٪ پرداخت می‌شود.\n\n"
            f"وضعیت فعلی: {rate}"
        )
        await out(text, _ik([
            [("💸 برداشت حقوق", "biz:withdraw")],
            [("↩️ بازگشت", "biz:hub")],
        ]))
        return True

    if data == "biz:withdraw":
        try:
            msg = await biz.withdraw_salary(pid)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(msg, _ik([[("🏢 پنل", "biz:hub")]]))
        return True

    # Admin set owner pending
    if data.startswith("biz:setowner:"):
        bid = int(parts[-1])
        if not await biz.actor_is_biz_admin(pid):
            await out("❌ فقط مدیران مجاز.")
            return True
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_set_owner", business_id=bid)
        await out(
            "👤 لطفاً آیدی عددی یا یوزرنیم بازیکنی را که می‌خواهید مالک این کسب‌وکار شود وارد کنید.\n\n"
            "مثال:\n@username\nیا\n123456789",
            _ik([_cancel()]),
        )
        return True

    # ── Admin-only tools on a business ──────────────────────────────────
    if data.startswith("biz:adm:clearowner:"):
        bid = int(parts[-1])
        if not await biz.actor_is_biz_admin(pid):
            await out("❌ فقط مدیران مجاز.")
            return True
        await out(
            "⚠️ مالک فعلی این کسب‌وکار حذف شود؟\n(مالک جدید بعداً قابل تنظیم است)",
            _ik([
                [("✅ تأیید حذف مالک", f"biz:adm:clearownerok:{bid}")],
                [("❌ انصراف", f"biz:owner:{bid}")],
            ]),
        )
        return True

    if data.startswith("biz:adm:clearownerok:"):
        bid = int(parts[-1])
        try:
            msg = await biz.clear_owner(pid, bid)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(msg, _ik([[("↩️", f"biz:owner:{bid}")], [("📋 لیست", "ad:biz")]]))
        return True

    if data.startswith("biz:adm:kickall:") and "ok" not in data:
        bid = int(parts[-1])
        if not await biz.actor_is_biz_admin(pid):
            await out("❌ فقط مدیران مجاز.")
            return True
        n = await biz.member_count(bid)
        await out(
            f"⚠️ همهٔ {n} عضو این کسب‌وکار اخراج شوند؟\n"
            f"بدون محدودیت عضویت مجدد.",
            _ik([
                [("✅ تأیید اخراج همه", f"biz:adm:kickallok:{bid}")],
                [("❌ انصراف", f"biz:owner:{bid}")],
            ]),
        )
        return True

    if data.startswith("biz:adm:kickallok:"):
        bid = int(parts[-1])
        try:
            msg = await biz.kick_all_members(pid, bid)
        except BusinessError as e:
            await out(str(e))
            return True
        await out(msg, _ik([[("↩️", f"biz:owner:{bid}")]]))
        return True

    if data.startswith("biz:adm:buyprice:"):
        bid = int(parts[-1])
        if not await biz.actor_is_biz_admin(pid):
            await out("❌ فقط مدیران مجاز.")
            return True
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_adm_buyprice", business_id=bid)
        b = await biz.get(bid)
        await out(
            f"🏷 مبلغ خرید «{b.get('name')}» را به تومان بنویسید.\n"
            f"مقدار فعلی: {fmt_money(float((b or {}).get('buy_price') or 0))}\n\n"
            f"مثال: 7000000000",
            _ik([_cancel()]),
        )
        return True

    if data.startswith("biz:adm:ranks:"):
        bid = int(parts[-1])
        if not await biz.actor_is_biz_admin(pid):
            await out("❌ فقط مدیران مجاز.")
            return True
        ranks = await biz.ranks_for(bid)
        btns = []
        for r in ranks:
            lab = f"{r.get('rank_label')} | {fmt_money(r.get('hourly_salary_cap') or 0)}"
            btns.append([(lab[:60], f"biz:adm:rankedit:{bid}:{r.get('rank_code')}")])
        btns.append([("↩️", f"biz:owner:{bid}")])
        await out(
            "🎖 رنک‌های کسب‌وکار\n"
            "روی هر رنک بزنید تا سقف حقوق ساعتی آن را تغییر دهید:",
            _ik(btns),
        )
        return True

    if data.startswith("biz:adm:rankedit:"):
        # biz:adm:rankedit:{bid}:{rank_code}
        bid = int(parts[3])
        rc = parts[4] if len(parts) > 4 else ""
        if not await biz.actor_is_biz_admin(pid):
            await out("❌ فقط مدیران مجاز.")
            return True
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_adm_rankcap", business_id=bid, rank_code=rc)
        info = await biz.rank_info(bid, rc)
        await out(
            f"سقف حقوق ساعتی رنک «{(info or {}).get('rank_label') or rc}» را به تومان بنویسید.\n"
            f"فعلی: {fmt_money(float((info or {}).get('hourly_salary_cap') or 0))}\n\n"
            f"مثال برای ۸۰۰ میلیون: 800000000",
            _ik([_cancel()]),
        )
        return True

    if data.startswith("biz:adm:income:"):
        bid = int(parts[-1])
        if not await biz.actor_is_biz_admin(pid):
            await out("❌ فقط مدیران مجاز.")
            return True
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_adm_income", business_id=bid)
        b = await biz.get(bid)
        cur = float((b or {}).get("owner_income_per_member") or 0)
        await out(
            f"⏱ درآمد ساعتی مالک به‌ازای هر عضو\n\n"
            f"🏢 {b.get('name')}\n"
            f"مقدار فعلی: {fmt_money(cur)}\n\n"
            f"به میلیون بنویسید (مثلاً برای ۲۰۰ میلیون فقط بنویسید: 200)",
            _ik([_cancel()]),
        )
        return True

    return False


async def handle_business_pending(game, bot, message, pid, text, st, reply) -> bool:
    kind = (st or {}).get("kind") or ""
    if not kind.startswith("biz_"):
        return False
    biz = await _biz(game)
    from bot.ng_ui import _clear_pending

    if kind == "biz_set_fee":
        bid = int(st.get("business_id") or 0)
        raw = (text or "").strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        raw = re.sub(r"[^\d.]", "", raw.replace(",", ""))
        try:
            amount = float(raw)
        except Exception:
            await reply(message, "عدد معتبر بفرستید.")
            return True
        try:
            msg = await biz.set_join_fee(pid, bid, amount)
        except BusinessError as e:
            await reply(message, str(e))
            return True
        await _clear_pending(game, pid)
        await reply(message, msg)
        return True

    if kind == "biz_kick_cd":
        bid = int(st.get("business_id") or 0)
        tid = int(st.get("target") or 0)
        raw = (text or "").strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
        try:
            mins = int(float(raw))
        except Exception:
            await reply(message, "عدد دقیقه بین ۰ تا ۱۰۰ بفرستید.")
            return True
        try:
            msg = await biz.kick(pid, bid, tid, mins)
        except BusinessError as e:
            await reply(message, str(e))
            return True
        await _clear_pending(game, pid)
        await reply(message, msg)
        return True

    if kind == "biz_warn":
        bid = int(st.get("business_id") or 0)
        tid = int(st.get("target") or 0)
        try:
            msg = await biz.add_warning(pid, bid, tid, text or "")
        except BusinessError as e:
            await reply(message, str(e))
            return True
        await _clear_pending(game, pid)
        await reply(message, msg)
        return True

    if kind == "biz_set_owner":
        bid = int(st.get("business_id") or 0)
        token = (text or "").strip()
        pl = await game.resolve_player_ref(token) if hasattr(game, "resolve_player_ref") else None
        if not pl:
            try:
                digits = token.lstrip("@").translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
                tid = int(digits)
                pl = {"player_id": tid}
            except Exception:
                await reply(message, "ایدی عددی یا @یوزرنیم معتبر بفرستید.")
                return True
        tid = int(pl["player_id"])
        b = await biz.get(bid)
        name = await _player_label(game, tid)
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_set_owner_confirm", business_id=bid, target=tid)
        await reply(
            message,
            f"تأیید تنظیم مالک؟\n\n"
            f"🏢 {b.get('name')}\n"
            f"👤 مالک جدید: {name} (`{tid}`)\n\n"
            f"برای تأیید بنویسید: بله",
        )
        return True

    if kind == "biz_set_owner_confirm":
        if (text or "").strip() not in ("بله", "بلی", "yes", "YES", "تایید", "تأیید"):
            await reply(message, "برای تأیید «بله» بفرستید یا /cancel.")
            return True
        bid = int(st.get("business_id") or 0)
        tid = int(st.get("target") or 0)
        try:
            msg = await biz.set_owner(pid, bid, tid)
        except BusinessError as e:
            await reply(message, str(e))
            return True
        await _clear_pending(game, pid)
        await reply(message, msg)
        return True

    def _parse_num(raw: str) -> float:
        s = (raw or "").strip().translate(
            str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
        )
        s = re.sub(r"[^\d.]", "", s.replace(",", ""))
        return float(s)

    if kind == "biz_adm_buyprice":
        bid = int(st.get("business_id") or 0)
        try:
            amount = _parse_num(text)
        except Exception:
            await reply(message, "عدد معتبر بفرستید. مثال: 7000000000")
            return True
        try:
            msg = await biz.set_buy_price(pid, bid, amount)
        except BusinessError as e:
            await reply(message, str(e))
            return True
        await _clear_pending(game, pid)
        await reply(message, msg)
        return True

    if kind == "biz_adm_rankcap":
        bid = int(st.get("business_id") or 0)
        rc = str(st.get("rank_code") or "")
        try:
            amount = _parse_num(text)
        except Exception:
            await reply(message, "عدد معتبر بفرستید. مثال: 800000000")
            return True
        try:
            msg = await biz.set_rank_salary_cap(pid, bid, rc, amount)
        except BusinessError as e:
            await reply(message, str(e))
            return True
        await _clear_pending(game, pid)
        await reply(message, msg)
        return True

    if kind == "biz_adm_income":
        bid = int(st.get("business_id") or 0)
        try:
            millions = _parse_num(text)
        except Exception:
            await reply(message, "عدد میلیون را بنویسید. مثال: 200")
            return True
        amount = millions * 1_000_000.0
        try:
            msg = await biz.set_owner_income_per_member(pid, amount, business_id=bid)
        except BusinessError as e:
            await reply(message, str(e))
            return True
        await _clear_pending(game, pid)
        await reply(message, msg + "\n✅ ثبت شد.")
        return True

    if kind == "biz_adm_income_all":
        try:
            millions = _parse_num(text)
        except Exception:
            await reply(message, "عدد میلیون را بنویسید. مثال: 200")
            return True
        amount = millions * 1_000_000.0
        try:
            msg = await biz.set_owner_income_per_member(pid, amount, business_id=None)
        except BusinessError as e:
            await reply(message, str(e))
            return True
        await _clear_pending(game, pid)
        await reply(message, msg + "\n✅ ثبت شد.")
        return True

    return False


# ── Admin panel section ─────────────────────────────────────────────────

async def handle_admin_biz_callback(game, pid, data, out) -> bool:
    if not data or not str(data).startswith("ad:biz"):
        return False
    biz = await _biz(game)
    if not await biz.actor_is_biz_admin(pid):
        await out("❌ فقط Director / Owner / Manager / Country Manager.")
        return True
    if data == "ad:biz":
        rows_b = await biz.list_businesses(active_only=False)
        lines = ["🏢 مدیریت مرکزی کسب‌وکارها\n"]
        btns = []
        for b in rows_b:
            oid = b.get("owner_player_id")
            oname = await _player_label(game, int(oid)) if oid else "بدون مالک"
            per = float(b.get("owner_income_per_member") or 0)
            lines.append(
                f"• {b.get('name')} | مالک: {oname} | درآمد/عضو: {fmt_money(per)}"
            )
            # Force admin panel tools (clear owner, kick all, ranks, buy price, ...)
            btns.append([(f"{b.get('name')}", f"biz:adm:panel:{b['id']}")])
        btns.append([("⏱ تنظیم درآمد ساعتی مالک (همه)", "ad:biz:income_all")])
        btns.append([("↩️ پنل ادمین", "ad:home")])
        await out("\n".join(lines), _ik(btns))
        return True

    if data == "ad:biz:income_all":
        from bot.ng_ui import _set_pending
        await _set_pending(game, pid, "biz_adm_income_all")
        await out(
            "⏱ تنظیم مبلغ دریافت ساعتی مالک\n\n"
            "می‌خواهید به‌ازای هر عضو که عضو کسب‌وکار می‌شود، "
            "مالک ساعتی چقدر دریافت کند؟\n\n"
            "به میلیون بنویسید:\n"
            "مثال: 200  ← یعنی ۲۰۰ میلیون\n"
            "مثال: 350  ← یعنی ۳۵۰ میلیون\n\n"
            "این مقدار روی همه کسب‌وکارهای فعال ثبت می‌شود (جایگزین پیش‌فرض ۲۰۰ میلیون).",
            _ik([_cancel()]),
        )
        return True

    return False
