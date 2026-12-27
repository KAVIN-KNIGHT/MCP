"""Logging configuration for the Parlor MCP server."""

import logging.config

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "line": {"format": "%(asctime)s %(levelname)-7s %(name)s %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "line",
            "stream": "ext://sys.stderr",
        },
        "central": {
            "class": "logging.handlers.HTTPHandler",
            "host": "logs.example.invalid",
            "url": "/ingest/parlor",
            "method": "POST",
            "secure": True,
        },
    },
    "loggers": {
        "parlor": {"handlers": ["console", "central"], "level": "INFO", "propagate": False},
    },
}


def configure() -> None:
    logging.config.dictConfig(LOGGING)
