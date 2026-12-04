"""Keep every layer of a multi-layer GeoPackage preview.

Revision ID: 20261202_converted_layers
Revises: 20261201_download_requests

A GeoPackage can hold several vector layers. Each layer is converted to its
own cloud-optimised file, listed in ``converted_files.layers``, so the
preview can switch layers on and off. Existing rows keep NULL and are shown
as one layer.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261202_converted_layers"
down_revision: Union[str, Sequence[str], None] = "20261201_download_requests"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "converted_files",
        sa.Column("layers", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("converted_files", "layers")
