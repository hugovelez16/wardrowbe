import asyncio
import logging
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.services.image_service import ImageService
from app.services.studio_photo import StudioPhotoError
from app.workers.db import get_db_session
from app.workers.image_job import ImagePaths, run_image_job

logger = logging.getLogger(__name__)

# How long the last studio error stays readable by the item page.
ERROR_TTL_SECONDS = 86400


def studio_photo_error_key(item_id: UUID | str) -> str:
    return f"studio_photo:error:{item_id}"


async def _record_error(db: AsyncSession, ctx: dict, item_id: str, code: str) -> None:
    """Store the error code only while this job still owns the item.

    cancel-analysis clears ai_job_id under the same row lock, so a user cancel
    either lands first (nothing is written) or waits for this write, and its
    key delete then runs after it.
    """
    owner = (
        await db.execute(
            select(ClothingItem.ai_job_id).where(ClothingItem.id == UUID(item_id)).with_for_update()
        )
    ).scalar_one_or_none()
    if owner == ctx["job_id"]:
        await ctx["redis"].set(studio_photo_error_key(item_id), code, ex=ERROR_TTL_SECONDS)
    await db.commit()


async def studio_photo_item_job(
    ctx: dict, item_id: str, *, final_status: str = ItemStatus.ready
) -> dict:
    db = get_db_session(ctx)

    async def generate(paths: ImagePaths) -> dict:
        try:
            return await asyncio.to_thread(
                ImageService().studio_photo,
                paths["image_path"],
                paths["original_image_path"],
            )
        except StudioPhotoError as e:
            logger.warning(f"Studio photo for item {item_id} stopped: {e.code}")
            await _record_error(db, ctx, item_id, e.code)
            raise
        except (Exception, asyncio.CancelledError):
            # Timeouts and shutdowns cancel the work, so they also count as "failed".
            await _record_error(db, ctx, item_id, "failed")
            raise

    return await run_image_job(
        db,
        ctx,
        item_id,
        final_status,
        "Studio photo",
        generate,
        restore_on_failure=True,
    )
