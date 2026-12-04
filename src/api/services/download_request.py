"""The public download form.

Someone who is not signed in fills in their name, email address,
organisation and purpose before downloading a public dataset or file. The
form is stored in ``download_requests`` and its ID goes with the download
call, which spends it and copies the details into the dataset's activity log.
Signed-in users and API-key callers are already identified and skip the form.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import HTTPException, status
from models.download_request import DownloadRequest
from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

# A form must be used within this time of being filled in.
REQUEST_TTL = timedelta(minutes=30)

FORM_REQUIRED_DETAIL = "Please fill in the download form before downloading."


class DownloadRequestCreate(BaseModel):
    """``dataset_id`` may be left out when ``file_id`` is given."""

    dataset_id: Optional[UUID] = None
    file_id: Optional[UUID] = None
    name: str = Field(..., min_length=1, max_length=200)
    email: EmailStr
    organisation: str = Field(..., min_length=1, max_length=255)
    purpose: str = Field(..., min_length=1, max_length=1000)

    @field_validator("name", "organisation", "purpose", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("This field is required")
        return value


    @model_validator(mode="after")
    def _needs_a_target(self) -> "DownloadRequestCreate":
        if self.dataset_id is None and self.file_id is None:
            raise ValueError("Give a dataset_id or a file_id")
        return self


def requester_details(row: DownloadRequest) -> dict[str, str]:
    return {
        "name": row.name,
        "email": row.email,
        "organisation": row.organisation,
        "purpose": row.purpose,
    }


async def create_download_request(
    session: AsyncSession, body: DownloadRequestCreate, dataset_id: UUID
) -> DownloadRequest:
    row = DownloadRequest(
        dataset_id=dataset_id,
        file_id=body.file_id,
        name=body.name,
        email=str(body.email).strip().lower(),
        organisation=body.organisation,
        purpose=body.purpose,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def spend_download_request(
    session: AsyncSession,
    request_id: Optional[UUID],
    dataset_id: UUID,
    file_id: Optional[UUID],
    now: Optional[datetime] = None,
) -> DownloadRequest:
    """Check a form for this download and mark it used.

    ``file_id`` is None for a whole-dataset download. A form filled in for
    the whole dataset covers only that download, and a form for one file
    covers only that file. Raises 428 when the form is missing, spent, late
    or for something else.
    """
    if request_id is None:
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail=FORM_REQUIRED_DETAIL,
        )
    now = now or datetime.now(timezone.utc)
    row = await session.get(DownloadRequest, request_id)
    created = row.created_at if row is not None else None
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if (
        row is None
        or row.used_at is not None
        or row.dataset_id != dataset_id
        or row.file_id != file_id
        or created is None
        or now - created > REQUEST_TTL
    ):
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail=FORM_REQUIRED_DETAIL,
        )
    # Only one download may spend the form, even if two arrive together.
    result = await session.execute(
        update(DownloadRequest)
        .where(DownloadRequest.id == request_id)
        .where(DownloadRequest.used_at.is_(None))
        .values(used_at=now)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_428_PRECONDITION_REQUIRED,
            detail=FORM_REQUIRED_DETAIL,
        )
    await session.commit()
    row.used_at = now
    return row
