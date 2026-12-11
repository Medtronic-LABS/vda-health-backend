"""Baseline: the schema as created by the NestJS backend's 36 TypeORM migrations (reference commit bd54f35).

No operations. The schema itself is in contract/schema.sql. Any future Python-owned change starts after this one.

Revision ID: 0001_baseline
Revises:
"""

revision = "0001_baseline"
down_revision = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
