from logging.config import fileConfig

from alembic import context

from app.config import get_settings
from app.db import Base, get_engine, normalize_url
from app import models  # noqa: F401  (registers tables)

config = context.config
if config.config_file_name and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline():
    context.configure(url=normalize_url(get_settings().database_url), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    given = config.attributes.get("connection")  # tools (the MySQL -> PostgreSQL copy) pass their own connection
    if given is not None:
        context.configure(connection=given, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    with get_engine().connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
