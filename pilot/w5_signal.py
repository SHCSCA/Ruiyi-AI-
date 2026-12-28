"""Transaction-bound wakeup. The listener reconciles the committed head, never this payload."""
import os
import logging
import psycopg


def published(db):
    if os.getenv("RUIYI_W5_NOTIFY")!="1":
        return
    try:
        with db.transaction():
            db.execute("SELECT pg_notify('ruiyi_w5_ready','pilot')")
    except psycopg.Error:
        logging.getLogger(__name__).warning("projection signal unavailable; reconcile on next publication")
