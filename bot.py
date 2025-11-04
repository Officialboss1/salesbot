# bot.py
import os
import csv
import random
import tempfile
import asyncio
from datetime import datetime, timedelta, date

import pytz
UTC = pytz.utc

from sqlalchemy import create_engine, Column, Integer, BigInteger, String, Boolean, DateTime, ForeignKey
try:
    from sqlalchemy.orm import declarative_base
except ImportError:
    from sqlalchemy.ext.declarative import declarative_base

from sqlalchemy.orm import sessionmaker, relationship

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    ConversationHandler,
    filters,
)

# ---------------- ENV ----------------
BOT_TOKEN = os.getenv("BOT_TOKEN")
DB_URL = os.getenv("DATABASE_URL")
BOT_USERNAME = os.getenv("BOT_USERNAME")
ADMIN_CHAT_ID = int(os.getenv("ADMIN_CHAT_ID", "0"))

if not BOT_TOKEN or not DB_URL or not BOT_USERNAME:
    print("BOT_TOKEN, DATABASE_URL, BOT_USERNAME must be set in environment.")
    exit(1)

# ---------------- DATABASE ----------------
Base = declarative_base()
engine = create_engine(DB_URL, echo=False, future=True)
Session = sessionmaker(bind=engine, expire_on_commit=False)

DAILY_TARGET = 30
WEEKLY_TARGET = 210
MONTHLY_TARGET = 900

# ---------------- MODELS ----------------
class User(Base):
    __tablename__ = "users"
    id = Column(BigInteger, primary_key=True)
    telegram_id = Column(BigInteger, unique=True, nullable=False)
    name = Column(String, nullable=False)
    is_admin = Column(Boolean, default=False)
    referral_code = Column(String, unique=True)
    referred_by = Column(String, nullable=True)
    joined_at = Column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    logs = relationship("SalesLog", back_populates="user", cascade="all, delete-orphan")


class DailyOrder(Base):
    __tablename__ = "daily_orders"
    id = Column(BigInteger, primary_key=True)
    customer_email = Column(String, nullable=False)
    amount_naira = Column(BigInteger, nullable=False)
    date = Column(DateTime(timezone=True), default=lambda: datetime.now(UTC))


class SalesLog(Base):
    __tablename__ = "sales_logs"
    id = Column(BigInteger, primary_key=True)
    user_id = Column(BigInteger, ForeignKey("users.id"))
    quantity = Column(BigInteger, default=0)
    date = Column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    user = relationship("User", back_populates="logs")


def create_tables():
    Base.metadata.create_all(engine)

create_tables()

# ---------------- HELPERS ----------------

def get_all_user_chat_ids():
    s = Session()
    try:
        return [u.telegram_id for u in s.query(User).all()]
    finally:
        s.close()

def generate_referral():
    return f"ENG{random.randint(10000, 99999)}"

def referral_link(code: str):
    return f"https://t.me/{BOT_USERNAME}?start={code}"

def period_bounds(period: str):
    tz = UTC
    today = datetime.now(UTC).date()

    if period == "daily":
        start = today
        end = today
    elif period == "weekly":
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=6)
    elif period == "monthly":
        start = today.replace(day=1)
        if today.month == 12:
            end = date(today.year + 1, 1, 1) - timedelta(days=1)
        else:
            end = date(today.year, today.month + 1, 1) - timedelta(days=1)
    else:
        start = today
        end = today

    start_dt = UTC.localize(datetime.combine(start, datetime.min.time()))
    end_dt = UTC.localize(datetime.combine(end, datetime.max.time().replace(microsecond=999999)))
    return start_dt, end_dt

async def db_run(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: func(*args, **kwargs))

# DB ops
def _get_user_by_telegram_id(tg_id):
    session = Session()
    try:
        return session.query(User).filter_by(telegram_id=tg_id).first()
    finally:
        session.close()

def _get_user_by_referral(code):
    session = Session()
    try:
        return session.query(User).filter_by(referral_code=code).first()
    finally:
        session.close()

def _create_user(telegram_id, name, referred_by=None, is_admin=False):
    session = Session()
    try:
        user = User(
            telegram_id=telegram_id,
            name=name,
            is_admin=is_admin,
            referral_code=generate_referral(),
            referred_by=referred_by,
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        return user
    finally:
        session.close()

def _is_admin(tg_id):
    session = Session()
    try:
        u = session.query(User).filter_by(telegram_id=tg_id).first()
        return bool(u and u.is_admin)
    finally:
        session.close()

def _log_sales(user_id, quantity):
    session = Session()
    try:
        log = SalesLog(user_id=user_id, quantity=quantity)
        session.add(log)
        session.commit()
        return log
    finally:
        session.close()

def _add_order(email, amount, when):
    session = Session()
    try:
        order = DailyOrder(customer_email=email, amount_naira=amount, date=when)
        session.add(order)
        session.commit()
        return order
    finally:
        session.close()

def _query_logs_between(start, end):
    session = Session()
    try:
        return session.query(SalesLog).filter(SalesLog.date.between(start, end)).all()
    finally:
        session.close()

def _get_all_users():
    session = Session()
    try:
        return session.query(User).all()
    finally:
        session.close()

def _get_referred_users(ref_code):
    session = Session()
    try:
        return session.query(User).filter_by(referred_by=ref_code).all()
    finally:
        session.close()

def _user_stats_counts(user_id):
    tz = UTC
    today = datetime.now(UTC).date()

    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)

    session = Session()
    try:
        d_start = UTC.localize(datetime.combine(today, datetime.min.time()))
        w_start = UTC.localize(datetime.combine(week_start, datetime.min.time()))
        m_start = UTC.localize(datetime.combine(month_start, datetime.min.time()))

        d = session.query(SalesLog).filter(SalesLog.user_id == user_id, SalesLog.date >= d_start).all()
        w = session.query(SalesLog).filter(SalesLog.user_id == user_id, SalesLog.date >= w_start).all()
        m = session.query(SalesLog).filter(SalesLog.user_id == user_id, SalesLog.date >= m_start).all()

        return sum([x.quantity for x in d]), sum([x.quantity for x in w]), sum([x.quantity for x in m])
    finally:
        session.close()

# ---------------- MESSAGES & COMMANDS ----------------
USER_COMMANDS = (
    "📌 Available commands:\n"
    "/start <referral_code?> - Register or access the welcome menu\n"
    "/log <quantity> - Log your sales\n"
    "/stats - View your sales performance\n"
    "/referrals - See your referred users\n"
    "/commands - Show this menu again\n"
)

ADMIN_COMMANDS = (
    "🛠 Admin commands:\n"
    "/set_order <email> <amount> <YYYY-MM-DD> - Add daily order\n"
    "/export <daily|weekly|monthly> - Export logs as CSV\n"
    "/admin_dashboard - View all users performance\n"
)

REF_WAIT = 1

# Start
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    args = context.args or []
    code = args[0] if args else None

    user = await db_run(_get_user_by_telegram_id, tg.id)

    if not user:
        if code:
            ref_owner = await db_run(_get_user_by_referral, code)
            if not ref_owner:
                await update.message.reply_text("❌ Invalid referral code.")
                return
            new_user = await db_run(_create_user, tg.id, tg.full_name, code, False)
            await update.message.reply_text(
                f"✅ Welcome {tg.full_name}!\n"
                f"Your referral code: {new_user.referral_code}\n"
                f"Your invite link:\n{referral_link(new_user.referral_code)}"
            )
            await update.message.reply_text(USER_COMMANDS)
            return

        await update.message.reply_text("👮‍♂️ This bot is referral-only. Send a valid referral code.")
        return REF_WAIT

    msg = (
        f"👋 Welcome back {user.name}!\n\n"
        f"Your referral code: {user.referral_code}\n"
        f"Your referral link:\n{referral_link(user.referral_code)}\n\n"
        f"{USER_COMMANDS}"
    )
    if user.is_admin:
        msg += "\n" + ADMIN_COMMANDS

    await update.message.reply_text(msg)

async def receive_referral(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    code = (update.message.text or "").strip()

    ref_owner = await db_run(_get_user_by_referral, code)
    if not ref_owner:
        await update.message.reply_text("❌ Invalid referral code. Try again.")
        return REF_WAIT

    new_user = await db_run(_create_user, tg.id, tg.full_name, code, False)
    await update.message.reply_text(
        f"✅ Referral accepted.\nWelcome {tg.full_name}!\n"
        f"Your referral code: {new_user.referral_code}\n"
        f"Your referral link:\n{referral_link(new_user.referral_code)}"
    )
    await update.message.reply_text(USER_COMMANDS)
    return ConversationHandler.END

async def cancel_referral(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Referral cancelled. Use /start to try again.")
    return ConversationHandler.END

async def show_commands(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    is_admin = await db_run(_is_admin, tg.id)
    cmds = USER_COMMANDS
    if is_admin:
        cmds += "\n" + ADMIN_COMMANDS
    await update.message.reply_text(cmds)

# -------- UPDATED set_order (broadcast + admin + warning) --------
async def set_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    if not await db_run(_is_admin, tg.id):
        await update.message.reply_text("Not admin.")
        return

    if len(context.args) < 3:
        await update.message.reply_text("Usage: /set_order <email> <amount> <YYYY-MM-DD>")
        return

    email = context.args[0]
    try:
        amount = int(context.args[1])
    except ValueError:
        await update.message.reply_text("Amount should be integer.")
        return

    try:
        when = datetime.strptime(context.args[2], "%Y-%m-%d")
        when = UTC.localize(when)
    except ValueError:
        await update.message.reply_text("Date should be YYYY-MM-DD")
        return

    order = await db_run(_add_order, email, amount, when)

    msg = (
        f"✅ New Order Submitted\n"
        f"Customer Email: {email}\n"
        f"Amount: ₦{amount:,}\n"
        f"Ordered Date: {when.strftime('%Y-%m-%d')}\n\n"
        f"⚠️ Submit order report before 10pm."
    )

    if ADMIN_CHAT_ID != 0:
        try:
            await context.bot.send_message(
                chat_id=ADMIN_CHAT_ID,
                text=msg
            )
        except:
            pass

    user_ids = await db_run(get_all_user_chat_ids)

    for uid in user_ids:
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=msg
            )
        except:
            pass

    await update.message.reply_text(f"Order added and broadcasted.")

async def log_sales(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    user = await db_run(_get_user_by_telegram_id, tg.id)
    if not user:
        await update.message.reply_text("Register with /start first.")
        return

    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /log <quantity>")
        return

    quantity = int(context.args[0])
    await db_run(_log_sales, user.id, quantity)
    await update.message.reply_text(f"✅ Logged {quantity} sales.")

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    user = await db_run(_get_user_by_telegram_id, tg.id)
    if not user:
        await update.message.reply_text("Register first using /start")
        return

    d, w, m = await db_run(_user_stats_counts, user.id)
    await update.message.reply_text(
        f"📊 Stats:\n"
        f"Today: {d}/{DAILY_TARGET}\n"
        f"Week: {w}/{WEEKLY_TARGET}\n"
        f"Month: {m}/{MONTHLY_TARGET}"
    )

async def referrals(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    user = await db_run(_get_user_by_telegram_id, tg.id)
    if not user:
        await update.message.reply_text("Register with /start first.")
        return

    referred = await db_run(_get_referred_users, user.referral_code)
    await update.message.reply_text(f"👥 You have referred {len(referred)} users.")

async def export(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    if not await db_run(_is_admin, tg.id):
        await update.message.reply_text("Not admin.")
        return

    if not context.args:
        await update.message.reply_text("Usage: /export <daily|weekly|monthly>")
        return

    period = context.args[0].lower()
    start, end = period_bounds(period)
    logs = await db_run(_query_logs_between, start, end)

    rows = []
    session = Session()
    try:
        for log_item in logs:
            u = session.query(User).get(log_item.user_id)
            rows.append({
                "name": u.name if u else "",
                "telegram_id": u.telegram_id if u else "",
                "date": log_item.date.isoformat(),
                "quantity": log_item.quantity
            })
    finally:
        session.close()

    fd, path = tempfile.mkstemp(prefix=f"export_{period}_", suffix=".csv")
    os.close(fd)
    try:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["name", "telegram_id", "date", "quantity"])
            writer.writeheader()
            writer.writerows(rows)

        await context.bot.send_document(chat_id=tg.id, document=open(path, "rb"))
        await update.message.reply_text("✅ Export complete.")
    finally:
        try:
            os.remove(path)
        except:
            pass

async def admin_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg = update.effective_user
    if not await db_run(_is_admin, tg.id):
        await update.message.reply_text("Not admin.")
        return

    users = await db_run(_get_all_users)
    lines = []
    for u in users:
        d, w, m = await db_run(_user_stats_counts, u.id)
        lines.append(f"{u.name} | Today {d}, Week {w}, Month {m}")

    chunk = []
    text_len = 0
    for line in lines:
        if text_len + len(line) + 1 > 3500:
            await update.message.reply_text("\n".join(chunk))
            chunk = []
            text_len = 0
        chunk.append(line)
        text_len += len(line) + 1
    if chunk:
        await update.message.reply_text("\n".join(chunk))

async def unknown(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Unknown command. Use /commands.")

# ---------------- MAIN ----------------
def build_app():
    from telegram.ext import ApplicationBuilder
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .build()
    )

    scheduler = AsyncIOScheduler(timezone=UTC)
    scheduler.start()

    app.job_queue.scheduler = scheduler

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            REF_WAIT: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_referral)]
        },
        fallbacks=[CommandHandler("cancel", cancel_referral)],
        allow_reentry=True,
    )

    app.add_handler(conv_handler)
    app.add_handler(CommandHandler("commands", show_commands))
    app.add_handler(CommandHandler("set_order", set_order))
    app.add_handler(CommandHandler("log", log_sales))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("referrals", referrals))
    app.add_handler(CommandHandler("export", export))
    app.add_handler(CommandHandler("admin_dashboard", admin_dashboard))
    app.add_handler(MessageHandler(filters.COMMAND, unknown))

    return app

def main():
    app = build_app()
    print("Bot started...")
    app.run_polling()

if __name__ == "__main__":
    main()
