"""KnowledgeFile database repository for document upload metadata and lifecycle."""

import uuid
from datetime import datetime
from typing import List, Optional
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge_file import KnowledgeFile, KnowledgeFileStatus


class KnowledgeFileRepository:
    """Repository handling persistence operations for KnowledgeFile entities."""

    async def create_file(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        filename: str,
        storage_key: str,
        mime_type: str,
        size_bytes: int,
        processing_status: str = KnowledgeFileStatus.PENDING.value,
        error_message: Optional[str] = None,
        processing_token: Optional[str] = None,
        processing_started_at: Optional[datetime] = None,
        file_id: Optional[uuid.UUID] = None,
    ) -> KnowledgeFile:
        """Creates and flushes a new knowledge file record without committing."""
        kfile = KnowledgeFile(
            id=file_id or uuid.uuid4(),
            business_id=business_id,
            filename=filename.strip(),
            storage_key=storage_key.strip(),
            mime_type=mime_type.strip().lower(),
            size_bytes=size_bytes,
            processing_status=processing_status,
            error_message=error_message,
            processing_token=processing_token,
            processing_started_at=processing_started_at,
        )
        db.add(kfile)
        await db.flush()
        await db.refresh(kfile)
        return kfile

    async def get_by_id(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        file_id: uuid.UUID,
    ) -> Optional[KnowledgeFile]:
        """Fetches a knowledge file by primary key strictly scoped to the tenant."""
        stmt = select(KnowledgeFile).where(
            KnowledgeFile.id == file_id,
            KnowledgeFile.business_id == business_id,
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def list_by_business(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[KnowledgeFile]:
        """Retrieves paginated knowledge files for a business, ordered newest first."""
        stmt = (
            select(KnowledgeFile)
            .where(KnowledgeFile.business_id == business_id)
            .order_by(KnowledgeFile.created_at.desc())
        )
        if status:
            stmt = stmt.where(KnowledgeFile.processing_status == status)
        if limit > 0:
            stmt = stmt.limit(limit)
        if offset > 0:
            stmt = stmt.offset(offset)

        result = await db.execute(stmt)
        return list(result.scalars().all())

    async def count_by_business(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        status: Optional[str] = None,
    ) -> int:
        """Counts total knowledge files for a business matching optional status."""
        stmt = (
            select(func.count(KnowledgeFile.id))
            .where(KnowledgeFile.business_id == business_id)
        )
        if status:
            stmt = stmt.where(KnowledgeFile.processing_status == status)
        result = await db.execute(stmt)
        return int(result.scalar_one() or 0)

    async def update_status(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        file_id: uuid.UUID,
        status: str,
        error_message: Optional[str] = None,
        processing_token: Optional[str] = None,
        processing_started_at: Optional[datetime] = None,
    ) -> Optional[KnowledgeFile]:
        """Updates file processing status, error message, and claim token within tenant scope.

        Returns None if the file does not belong to the supplied business.
        """
        kfile = await self.get_by_id(db, business_id=business_id, file_id=file_id)
        if not kfile:
            return None

        kfile.processing_status = status
        kfile.error_message = error_message
        if processing_token is not None or status == KnowledgeFileStatus.READY.value:
            kfile.processing_token = processing_token
        if processing_started_at is not None or status == KnowledgeFileStatus.READY.value:
            kfile.processing_started_at = processing_started_at
        await db.flush()
        await db.refresh(kfile)
        return kfile

    async def delete_file(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        file_id: uuid.UUID,
    ) -> bool:
        """Deletes a file record strictly within tenant scope (cascades to chunks).

        Returns True if deleted, False if file was not found for the business.
        """
        kfile = await self.get_by_id(db, business_id=business_id, file_id=file_id)
        if not kfile:
            return False

        await db.delete(kfile)
        await db.flush()
        return True

    async def get_dashboard_counts(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> dict[str, int]:
        """Returns tenant-scoped knowledge file counts grouped by processing status."""
        from sqlalchemy import case

        stmt = select(
            func.count(KnowledgeFile.id).label("total"),
            func.coalesce(
                func.sum(
                    case(
                        (KnowledgeFile.processing_status == KnowledgeFileStatus.READY.value, 1),
                        else_=0,
                    )
                ),
                0,
            ).label("ready"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            KnowledgeFile.processing_status.in_(
                                [
                                    KnowledgeFileStatus.PENDING.value,
                                    KnowledgeFileStatus.PROCESSING.value,
                                ]
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("processing"),
            func.coalesce(
                func.sum(
                    case(
                        (KnowledgeFile.processing_status == KnowledgeFileStatus.FAILED.value, 1),
                        else_=0,
                    )
                ),
                0,
            ).label("failed"),
        ).where(KnowledgeFile.business_id == business_id)
        row = (await db.execute(stmt)).one()
        return {
            "total": int(row.total or 0),
            "ready": int(row.ready or 0),
            "processing": int(row.processing or 0),
            "failed": int(row.failed or 0),
        }


knowledge_file_repository = KnowledgeFileRepository()

