"""Store the public download form.

Revision ID: 20261201_download_requests
Revises: 20261119_file_uploaded_by

People who are not signed in give their name, email address, organisation
and purpose before downloading a public dataset or file. Each form is spent
by one download.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261201_download_requests"
down_revision: Union[str, Sequence[str], None] = "20261119_file_uploaded_by"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "download_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "dataset_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("datasets.dataset_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "file_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("files.file_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("organisation", sa.String(length=255), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_download_requests_dataset_id", "download_requests", ["dataset_id"]
    )
    op.create_index("ix_download_requests_file_id", "download_requests", ["file_id"])


def downgrade() -> None:
    op.drop_index("ix_download_requests_file_id", table_name="download_requests")
    op.drop_index("ix_download_requests_dataset_id", table_name="download_requests")
    op.drop_table("download_requests")
