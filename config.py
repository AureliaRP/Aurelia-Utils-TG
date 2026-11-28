from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return

    for raw in path.read_text("utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip("'\""))


@dataclass(frozen=True, slots=True)
class Config:
    bot_token: str
    work_dir: Path
    db_path: Path
    log_level: str = "INFO"
    max_image_mb: int = 12
    log_chat_id: int | None = None


def load_config(require_token: bool = True) -> Config:
    here = Path(__file__).resolve().parent
    _load_dotenv(here / ".env")

    data_dir = os.getenv("DATA_DIR")
    work_dir = (here / Path(os.getenv("INFOBOX_WORK_DIR") or data_dir or ".").expanduser()).resolve()
    db_name = "cards.db" if data_dir else "infobox.db"
    db_file = os.getenv("DATABASE_PATH") or os.getenv("INFOBOX_DB_PATH") or db_name
    db_path = (work_dir / Path(db_file).expanduser()).resolve()
    token = os.getenv("BOT_TOKEN", "").strip()
    log_chat = os.getenv("INFOBOX_LOG_CHAT_ID", "").strip()

    if require_token and not token:
        raise RuntimeError("Укажи BOT_TOKEN в окружении BotHost или файле .env")

    return Config(
        bot_token=token,
        work_dir=work_dir,
        db_path=db_path,
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        max_image_mb=max(1, int(os.getenv("MAX_IMAGE_MB", "12"))),
        log_chat_id=int(log_chat) if log_chat else None,
    )
