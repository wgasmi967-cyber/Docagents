from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.engine import URL
from .config import settings
from docagent.models import Base

config = settings()
config.storage_path.mkdir(parents=True, exist_ok=True)
if config.database_url.endswith("/:memory:"):
    database_url = config.database_url
else:
    db_path = config.sqlite_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    database_url = URL.create("sqlite", database=db_path.as_posix())
engine = create_engine(database_url, connect_args={"check_same_thread": False, "timeout": 1})

@event.listens_for(engine, "connect")
def _sqlite_pragmas(connection, _record):
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=1000")
    cursor.close()

SessionLocal = sessionmaker(engine, expire_on_commit=False)
Base.metadata.create_all(engine)


def db_session():
    with SessionLocal() as db:
        yield db
