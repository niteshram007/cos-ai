"""Importing this package registers the Microsoft connectors with the Connector SDK."""

from app.connectors.microsoft import (  # noqa: F401
    calendar,
    call_records,
    mail,
    teams,
    transcripts,
)
