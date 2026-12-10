#!/usr/bin/env python3
"""
Oikotie Vuokra-asuntojen seurantabotti.

Seuraa päivittäin (klo 12) Oikotiellä ilmoitettujen vuokra-asuntojen määrää
koko Suomessa sekä Helsingissä, Turussa ja Tampereella.
Tallentaa historian SQLiteen ja lähettää päivittäisen raportin muutoksineen.
Käyttäjä voi pyytää graafeja eri ajanjaksoilta.
"""

from __future__ import annotations

import io
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import pytz
import requests
from dotenv import load_dotenv
from telegram import Update, InputFile
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    JobQueue,
)

load_dotenv()

# ---------- CONFIG ----------
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
TIMEZONE = pytz.timezone(os.getenv("TIMEZONE", "Europe/Helsinki"))
ALLOWED_USER_IDS = {
    int(x) for x in os.getenv("ALLOWED_USER_IDS", "").split(",") if x.strip()
}
REPORT_CHAT_IDS = {
    int(x) for x in os.getenv("REPORT_CHAT_IDS", "").split(",") if x.strip()
}

# Oikotie URLs
BASE_URL = "https://asunnot.oikotie.fi/vuokra-asunnot"
CITIES = {
    "total": {"name": "Koko Suomi", "url": BASE_URL, "key": "total"},
    "helsinki": {"name": "Helsinki", "url": f"{BASE_URL}/helsinki", "key": "helsinki"},
    "turku": {"name": "Turku", "url": f"{BASE_URL}/turku", "key": "turku"},
    "tampere": {"name": "Tampere", "url": f"{BASE_URL}/tampere", "key": "tampere"},
}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

DB_PATH = DATA_DIR / "oikotie_counts.db"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

DATA_DIR.mkdir(parents=True, exist_ok=True)


# ---------- DATABASE ----------
def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS counts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL UNIQUE,
                total INTEGER,
                helsinki INTEGER,
                turku INTEGER,
                tampere INTEGER,
                fetched_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def save_counts(date_str: str, counts: Dict[str, int]) -> None:
    now = now_local().isoformat()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO counts (date, total, helsinki, turku, tampere, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                total = excluded.total,
                helsinki = excluded.helsinki,
                turku = excluded.turku,
                tampere = excluded.tampere,
                fetched_at = excluded.fetched_at
            """,
            (
                date_str,
                counts.get("total"),
                counts.get("helsinki"),
                counts.get("turku"),
                counts.get("tampere"),
                now,
            ),
        )
        conn.commit()


def get_latest() -> Optional[sqlite3.Row]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM counts ORDER BY date DESC LIMIT 1"
        ).fetchone()
    return row


def get_previous(before_date: str) -> Optional[sqlite3.Row]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM counts WHERE date < ? ORDER BY date DESC LIMIT 1",
            (before_date,),
        ).fetchone()
    return row


def get_history(days: int, city_key: str = "total") -> List[Tuple[str, int]]:
    """Return list of (date, count) for the last `days` days."""
    if city_key not in ("total", "helsinki", "turku", "tampere"):
        city_key = "total"
    with get_db() as conn:
        rows = conn.execute(
            f"""
            SELECT date, {city_key} AS count
            FROM counts
            WHERE date >= date('now', ?)
            ORDER BY date ASC
            """,
            (f"-{days} days",),
        ).fetchall()
    return [(r["date"], r["count"]) for r in rows if r["count"] is not None]


def get_all_history() -> List[sqlite3.Row]:
    with get_db() as conn:
        return conn.execute("SELECT * FROM counts ORDER BY date ASC").fetchall()


# ---------- TIME HELPERS ----------
def now_local() -> datetime:
    return datetime.now(TIMEZONE)


def today_str() -> str:
    return now_local().strftime("%Y-%m-%d")


# ---------- SCRAPING ----------
def fetch_count(url: str) -> Optional[int]:
    """Fetch the listing count from an Oikotie search page title."""
    try:
        resp = requests.get(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "fi-FI,fi;q=0.9,en;q=0.8",
            },
            timeout=30,
        )
        resp.raise_for_status()
        # Title formats:
        # "Vuokra-asunnot: 27946 kpl - Oikotie..."
        # "Vuokra-asunnot Helsinki: 4925 kpl - Oikotie..."
        m = re.search(
            r"<title>Vuokra-asunnot[^:]*:\s*([\d\s]+)\s*kpl",
            resp.text,
            re.IGNORECASE,
        )
        if m:
            return int(m.group(1).replace(" ", "").replace("\xa0", ""))
        # Fallback: look for "X Kohdetta" or similar in body
        m2 = re.search(r"([\d\s]+)\s*Kohdetta", resp.text)
        if m2:
            return int(m2.group(1).replace(" ", "").replace("\xa0", ""))
        logger.warning(f"Could not parse count from {url}")
        return None
    except Exception as e:
        logger.error(f"Fetch failed for {url}: {e}")
        return None


def scrape_all() -> Dict[str, Optional[int]]:
    results: Dict[str, Optional[int]] = {}
    for key, info in CITIES.items():
        count = fetch_count(info["url"])
        results[key] = count
        logger.info(f"{info['name']}: {count}")
    return results


# ---------- REPORT ----------
def format_delta(current: Optional[int], previous: Optional[int]) -> str:
    if current is None:
        return "—"
    if previous is None:
        return f"{current:,}".replace(",", " ")
    delta = current - previous
    sign = "+" if delta > 0 else ""
    return f"{current:,} ({sign}{delta:,})".replace(",", " ")


def build_report_text(
    today: Dict[str, Optional[int]],
    yesterday: Optional[sqlite3.Row],
) -> str:
    lines = [
        f"🏠 *Oikotie vuokra-asunnot – {today_str()}*",
        "",
    ]
    prev = None
    if yesterday:
        prev = {
            "total": yesterday["total"],
            "helsinki": yesterday["helsinki"],
            "turku": yesterday["turku"],
            "tampere": yesterday["tampere"],
        }

    for key, info in CITIES.items():
        cur = today.get(key)
        p = prev.get(key) if prev else None
        lines.append(f"*{info['name']}*: {format_delta(cur, p)}")

    lines.append("")
    lines.append("_Muutos edelliseen mittaukseen verrattuna suluissa._")
    return "\n".join(lines)


# ---------- GRAPHS ----------
def make_graph(
    days: int,
    city_key: str = "total",
    title_suffix: str = "",
) -> Optional[io.BytesIO]:
    history = get_history(days, city_key)
    if len(history) < 2:
        return None

    dates = [datetime.strptime(d, "%Y-%m-%d") for d, _ in history]
    values = [v for _, v in history]

    city_name = CITIES.get(city_key, {}).get("name", city_key)

    fig, ax = plt.subplots(figsize=(10, 5), dpi=120)
    ax.plot(dates, values, marker="o", markersize=4, linewidth=1.8, color="#2563eb")
    ax.fill_between(dates, values, alpha=0.15, color="#2563eb")

    ax.set_title(f"Vuokra-asunnot – {city_name}{title_suffix}", fontsize=14, pad=12)
    ax.set_ylabel("Ilmoitusten määrä")
    ax.grid(True, alpha=0.3)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m."))
    if days > 40:
        ax.xaxis.set_major_locator(mdates.WeekdayLocator(interval=2))
    else:
        ax.xaxis.set_major_locator(mdates.DayLocator(interval=max(1, days // 10)))

    fig.autofmt_xdate()
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


def make_combined_graph(days: int) -> Optional[io.BytesIO]:
    """Graph with all three cities + total on secondary axis if needed."""
    histories = {}
    for key in ("helsinki", "turku", "tampere", "total"):
        h = get_history(days, key)
        if h:
            histories[key] = h

    if len(histories) < 1 or all(len(h) < 2 for h in histories.values()):
        return None

    fig, ax1 = plt.subplots(figsize=(11, 5.5), dpi=120)
    colors = {
        "helsinki": "#dc2626",
        "turku": "#16a34a",
        "tampere": "#9333ea",
        "total": "#2563eb",
    }

    for key, hist in histories.items():
        dates = [datetime.strptime(d, "%Y-%m-%d") for d, _ in hist]
        values = [v for _, v in hist]
        label = CITIES[key]["name"]
        ax1.plot(
            dates,
            values,
            marker="o",
            markersize=3.5,
            linewidth=1.6,
            color=colors.get(key, "#333"),
            label=label,
        )

    ax1.set_title(f"Vuokra-asunnot – viimeiset {days} päivää", fontsize=14, pad=12)
    ax1.set_ylabel("Ilmoitusten määrä")
    ax1.grid(True, alpha=0.3)
    ax1.legend(loc="upper left")
    ax1.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m."))
    if days > 40:
        ax1.xaxis.set_major_locator(mdates.WeekdayLocator(interval=2))
    else:
        ax1.xaxis.set_major_locator(mdates.DayLocator(interval=max(1, days // 10)))

    fig.autofmt_xdate()
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


# ---------- ACCESS CONTROL ----------
def is_allowed(user_id: int) -> bool:
    if not ALLOWED_USER_IDS:
        return True
    return user_id in ALLOWED_USER_IDS


# ---------- JOBS ----------
async def daily_scrape_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Run every day at 12:00 – scrape, store, send report."""
    logger.info("Starting daily scrape...")
    counts = scrape_all()
    if all(v is None for v in counts.values()):
        logger.error("All fetches failed – skipping save and report")
        return

    date = today_str()
    # Replace None with previous values if any, so we don't store nulls for partial failures
    latest = get_latest()
    for key in CITIES:
        if counts[key] is None and latest:
            counts[key] = latest[key]

    save_counts(date, {k: v for k, v in counts.items() if v is not None})

    yesterday = get_previous(date)
    text = build_report_text(counts, yesterday)

    # Send to configured report chats, or fall back to allowed users
    targets = REPORT_CHAT_IDS or ALLOWED_USER_IDS
    if not targets:
        logger.warning("No REPORT_CHAT_IDS or ALLOWED_USER_IDS – report not sent")
        return

    for chat_id in targets:
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="Markdown",
            )
        except Exception as e:
            logger.error(f"Failed to send report to {chat_id}: {e}")


# ---------- COMMAND HANDLERS ----------
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text("Ei käyttöoikeutta.")
        return
    await update.message.reply_text(
        "Hei! Seuraan Oikotien vuokra-asuntoilmoitusten määrää.\n\n"
        "Komennot:\n"
        "/status – viimeisin mittaus + muutos\n"
        "/report – sama kuin status (raportti)\n"
        "/scrape – pakota uusi mittaus nyt\n"
        "/graph [viikko|kk|6kk] [helsinki|turku|tampere]\n"
        "/graphall [viikko|kk|6kk] – kaikki kaupungit samassa kuvassa\n"
        "/help – tämä viesti"
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start_cmd(update, context)


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text("Ei käyttöoikeutta.")
        return

    latest = get_latest()
    if not latest:
        await update.message.reply_text(
            "Ei vielä dataa. Odota seuraavaa automaattista mittausta (klo 12) "
            "tai aja /scrape."
        )
        return

    prev = get_previous(latest["date"])
    counts = {
        "total": latest["total"],
        "helsinki": latest["helsinki"],
        "turku": latest["turku"],
        "tampere": latest["tampere"],
    }
    # Temporarily override today_str for the header
    text = (
        f"🏠 *Oikotie vuokra-asunnot – {latest['date']}*\n\n"
        + "\n".join(
            f"*{CITIES[k]['name']}*: {format_delta(counts[k], prev[k] if prev else None)}"
            for k in CITIES
        )
        + "\n\n_Muutos edelliseen mittaukseen verrattuna suluissa._"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def scrape_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text("Ei käyttöoikeutta.")
        return

    await update.message.reply_text("Haetaan lukuja Oikotiestä…")
    counts = scrape_all()
    if all(v is None for v in counts.values()):
        await update.message.reply_text("Haku epäonnistui. Yritä myöhemmin.")
        return

    date = today_str()
    latest = get_latest()
    for key in CITIES:
        if counts[key] is None and latest:
            counts[key] = latest[key]

    save_counts(date, {k: v for k, v in counts.items() if v is not None})
    prev = get_previous(date)
    text = build_report_text(counts, prev)
    await update.message.reply_text(text, parse_mode="Markdown")


def parse_period(args: List[str]) -> Tuple[int, str]:
    """Return (days, city_key). Defaults: 30 days, total."""
    days = 30
    city = "total"
    for a in args:
        a = a.lower().strip()
        if a in ("viikko", "week", "7", "7d", "v"):
            days = 7
        elif a in ("kk", "kuukausi", "month", "30", "30d", "m"):
            days = 30
        elif a in ("6kk", "puolivuotta", "6m", "180", "180d"):
            days = 180
        elif a in ("vuosi", "year", "365", "365d"):
            days = 365
        elif a in ("helsinki", "hki", "hel"):
            city = "helsinki"
        elif a in ("turku", "tku"):
            city = "turku"
        elif a in ("tampere", "tre"):
            city = "tampere"
        elif a in ("total", "kaikki", "suomi"):
            city = "total"
    return days, city


async def graph_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text("Ei käyttöoikeutta.")
        return

    days, city = parse_period(context.args or [])
    buf = make_graph(days, city)
    if buf is None:
        await update.message.reply_text(
            "Ei tarpeeksi dataa graafiin (tarvitaan vähintään 2 mittauspistettä)."
        )
        return

    city_name = CITIES[city]["name"]
    caption = f"{city_name} – viimeiset {days} päivää"
    await update.message.reply_photo(
        photo=InputFile(buf, filename="graph.png"),
        caption=caption,
    )


async def graphall_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_allowed(update.effective_user.id):
        await update.message.reply_text("Ei käyttöoikeutta.")
        return

    days, _ = parse_period(context.args or [])
    buf = make_combined_graph(days)
    if buf is None:
        await update.message.reply_text(
            "Ei tarpeeksi dataa graafiin (tarvitaan vähintään 2 mittauspistettä)."
        )
        return

    await update.message.reply_photo(
        photo=InputFile(buf, filename="graph_all.png"),
        caption=f"Kaikki kaupungit – viimeiset {days} päivää",
    )


# ---------- MAIN ----------
def main() -> None:
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is required")

    init_db()

    app = (
        Application.builder()
        .token(TOKEN)
        .job_queue(JobQueue())
        .build()
    )

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("report", status_cmd))
    app.add_handler(CommandHandler("scrape", scrape_cmd))
    app.add_handler(CommandHandler("graph", graph_cmd))
    app.add_handler(CommandHandler("graphall", graphall_cmd))

    # Daily job at 12:00 local time
    jq: JobQueue = app.job_queue
    jq.run_daily(
        daily_scrape_job,
        time=datetime.strptime("12:00", "%H:%M").time().replace(tzinfo=TIMEZONE),
        name="daily_oikotie_scrape",
    )

    logger.info("Bot starting…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
