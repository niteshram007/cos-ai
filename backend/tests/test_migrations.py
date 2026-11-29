"""Migrations must produce exactly the schema the models describe."""

import os
from pathlib import Path

from alembic import command
from alembic.config import Config


def test_models_match_migrations():
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", os.environ["DATABASE_URL"])
    command.check(cfg)  # raises if autogenerate would emit any operation
