"""Reserve space for generated stems before accepting uploads."""
from alembic import op
import sqlalchemy as sa

revision = "20261223_01"
down_revision = "20261014_01"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("audio_files", sa.Column(
        "reserved_stem_bytes", sa.BigInteger(), nullable=False, server_default="0",
    ))
    op.create_check_constraint("ck_reserved_stem_bytes_nonnegative", "audio_files", "reserved_stem_bytes >= 0")


def downgrade():
    op.drop_constraint("ck_reserved_stem_bytes_nonnegative", "audio_files", type_="check")
    op.drop_column("audio_files", "reserved_stem_bytes")
