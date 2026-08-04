"""Sprint 13A default data: seeds the 20 monitored football accounts and the
transfer/competition/player/club keyword lists into the database on startup.

Mirrors the idempotent, run-every-startup pattern already used by
`app.services.token_manager.seed_initial_token_from_settings` - safe to call
on every boot, only inserts rows that don't already exist (matched by
`username` / `keyword`), and is fully additive (new tables only).
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logger import logger
from app.models.keyword import Keyword, KeywordCategory
from app.models.monitored_account import MonitoredAccount

DEFAULT_ACCOUNTS: list[tuple[str, str]] = [
    ("FabrizioRomano", "Fabrizio Romano"),
    ("DeadlineDayLive", "Deadline Day Live"),
    ("David_Ornstein", "David Ornstein"),
    ("SkySportsNews", "Sky Sports News"),
    ("BBCSport", "BBC Sport"),
    ("premierleague", "Premier League"),
    ("UEFA", "UEFA"),
    ("ChampionsLeague", "UEFA Champions League"),
    ("FIFACWC", "FIFA Club World Cup"),
    ("ESPNFC", "ESPN FC"),
    ("TheAthleticFC", "The Athletic FC"),
    ("TeleFootball", "Telegraph Football"),
    ("Matt_Law_DT", "Matt Law"),
    ("JacobsBen", "Ben Jacobs"),
    ("Plettigoal", "Plettigoal"),
    ("MiguelDelaney", "Miguel Delaney"),
    ("JamesPearceLFC", "James Pearce"),
    ("FabriceHawkins", "Fabrice Hawkins"),
    ("CFCPys", "CFCPys"),
    ("TheEuropeanLad", "The European Lad"),
]

TRANSFER_KEYWORDS: list[str] = [
    "Transfer",
    "Medical",
    "Official",
    "Done Deal",
    "Here We Go",
    "Agreement",
    "Exclusive",
    "Bid",
    "Rejected",
    "Loan",
    "Contract",
    "Extension",
    "Signing",
    "Deal",
]

COMPETITION_KEYWORDS: list[str] = [
    "Premier League",
    "Champions League",
    "Europa League",
    "Conference League",
    "FA Cup",
    "Carabao Cup",
    "UEFA EURO",
    "FIFA Club World Cup",
]

PLAYER_KEYWORDS: list[str] = [
    "Cole Palmer",
    "Jude Bellingham",
    "Erling Haaland",
    "Kylian Mbappe",
    "Vinicius Jr",
    "Lamine Yamal",
    "Pedri",
    "Florian Wirtz",
    "Bukayo Saka",
    "Declan Rice",
    "Martin Odegaard",
    "Bruno Fernandes",
    "Mason Mount",
    "Harry Kane",
    "Rodri",
    "Phil Foden",
    "Mohamed Salah",
    "Virgil van Dijk",
    "Alexander Isak",
    "Victor Osimhen",
    "Benjamin Sesko",
    "Rasmus Hojlund",
    "Jamal Musiala",
    "Nico Williams",
    "Joao Neves",
    "Xavi Simons",
    "Endrick",
    "Arda Guler",
    "Cristiano Ronaldo",
    "Lionel Messi",
]

CLUB_KEYWORDS: list[str] = [
    "Chelsea",
    "Arsenal",
    "Liverpool",
    "Manchester United",
    "Manchester City",
    "Newcastle",
    "Tottenham",
    "Barcelona",
    "Real Madrid",
    "Bayern Munich",
    "PSG",
    "Juventus",
    "Inter Milan",
    "AC Milan",
    "Borussia Dortmund",
]


def seed_monitored_accounts(db: Session) -> None:
    """Insert any of the 20 default monitored accounts that don't exist yet."""
    existing_usernames = set(db.scalars(select(MonitoredAccount.username)).all())
    inserted = 0
    for username, display_name in DEFAULT_ACCOUNTS:
        if username in existing_usernames:
            continue
        db.add(MonitoredAccount(username=username, display_name=display_name))
        inserted += 1

    if inserted:
        db.commit()
        logger.info(f"Seeded {inserted} default monitored football accounts")


def _seed_keyword_category(db: Session, keywords: list[str], category: KeywordCategory, existing: set[str]) -> int:
    inserted = 0
    for keyword in keywords:
        if keyword in existing:
            continue
        db.add(Keyword(keyword=keyword, category=category))
        existing.add(keyword)
        inserted += 1
    return inserted


def seed_keywords(db: Session) -> None:
    """Insert any of the default transfer/competition/player/club keywords that
    don't exist yet."""
    existing = set(db.scalars(select(Keyword.keyword)).all())

    inserted = 0
    inserted += _seed_keyword_category(db, TRANSFER_KEYWORDS, KeywordCategory.TRANSFER, existing)
    inserted += _seed_keyword_category(db, COMPETITION_KEYWORDS, KeywordCategory.COMPETITION, existing)
    inserted += _seed_keyword_category(db, PLAYER_KEYWORDS, KeywordCategory.PLAYER, existing)
    inserted += _seed_keyword_category(db, CLUB_KEYWORDS, KeywordCategory.CLUB, existing)

    if inserted:
        db.commit()
        logger.info(f"Seeded {inserted} default football keywords")
