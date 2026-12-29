"""Persistent booking proposals, cancellation fees, and reschedules (Part C: the patient API).

Drafted with `alembic revision --autogenerate`, then reviewed and corrected by hand:
- named the new unique and foreign-key constraints (autogenerate left them unnamed, so the downgrade couldn't
  drop them). The names are the ones PostgreSQL itself would choose;
- added the two CHECK rules on appointments (autogenerate doesn't detect new CHECK constraints on existing tables).

Existing cancelled appointments keep cancellation_fee_usd = NULL ("not recorded"): their fee was never stored.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-29 13:06:26.847921
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('booking_proposals',
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('proposed_by_patient_id', sa.String(length=10), nullable=False),
    sa.Column('patient_id', sa.String(length=10), nullable=False),
    sa.Column('doctor_id', sa.String(length=50), nullable=False),
    sa.Column('appointment_type', sa.String(length=50), nullable=False),
    sa.Column('duration_minutes', sa.SmallInteger(), nullable=False),
    sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('mode', sa.String(length=20), nullable=False),
    sa.Column('replaces_appointment_id', sa.String(length=12), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("mode IN ('in_person', 'telehealth')", name='valid_proposal_mode'),
    sa.ForeignKeyConstraint(['doctor_id'], ['doctors.id'], ),
    sa.ForeignKeyConstraint(['patient_id'], ['patients.id'], ),
    sa.ForeignKeyConstraint(['proposed_by_patient_id'], ['patients.id'], ),
    sa.ForeignKeyConstraint(['replaces_appointment_id'], ['appointments.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_booking_proposals_expires_at'), 'booking_proposals', ['expires_at'], unique=False)
    op.add_column('appointments', sa.Column('cancellation_fee_usd', sa.SmallInteger(), nullable=True))
    op.add_column('appointments', sa.Column('rescheduled_from_id', sa.String(length=12), nullable=True))
    op.create_unique_constraint('appointments_rescheduled_from_id_key', 'appointments', ['rescheduled_from_id'])
    op.create_foreign_key('appointments_rescheduled_from_id_fkey', 'appointments', 'appointments',
                          ['rescheduled_from_id'], ['id'])
    op.create_check_constraint('fee_is_not_negative', 'appointments', 'cancellation_fee_usd >= 0')
    op.create_check_constraint('fee_only_when_cancelled', 'appointments',
                               "cancellation_fee_usd IS NULL OR status = 'cancelled'")


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint('fee_only_when_cancelled', 'appointments', type_='check')
    op.drop_constraint('fee_is_not_negative', 'appointments', type_='check')
    op.drop_constraint('appointments_rescheduled_from_id_fkey', 'appointments', type_='foreignkey')
    op.drop_constraint('appointments_rescheduled_from_id_key', 'appointments', type_='unique')
    op.drop_column('appointments', 'rescheduled_from_id')
    op.drop_column('appointments', 'cancellation_fee_usd')
    op.drop_index(op.f('ix_booking_proposals_expires_at'), table_name='booking_proposals')
    op.drop_table('booking_proposals')
