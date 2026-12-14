"""One connection and one cleanup task per application process."""

import asyncio
import logging
from contextlib import asynccontextmanager, closing, suppress

from .cleanup import cleanup_expired
from .db import connect
from .instances import check_instance


async def _cleanup(database):
    while True:
        await asyncio.sleep(6 * 3600)
        try:
            cleanup_expired(database)
        except Exception:
            logging.getLogger(__name__).exception('Cleanup failed')


@asynccontextmanager
async def learning_lifespan(app):
    settings = app.state.settings
    check_instance(settings)
    with closing(connect(settings.database)) as database:
        app.state.db = database
        cleanup_expired(database)
        task = asyncio.create_task(_cleanup(database))
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
