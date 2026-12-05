from alembic import op

revision = "013_review_pipeline"
down_revision = "012_destination"


def upgrade() -> None:
    op.execute("ALTER TABLE reviews ADD COLUMN pipeline INTEGER NOT NULL DEFAULT 1")
    op.execute("ALTER TABLE reviews ADD COLUMN phase TEXT NOT NULL DEFAULT 'discovery'")
    op.execute("ALTER TABLE reviews ADD COLUMN snapshot_hash TEXT")
    op.execute("ALTER TABLE reviews ADD COLUMN candidates TEXT")


def downgrade() -> None:
    for column in ("snapshot_hash", "candidates", "phase", "pipeline"):
        op.drop_column("reviews", column)
