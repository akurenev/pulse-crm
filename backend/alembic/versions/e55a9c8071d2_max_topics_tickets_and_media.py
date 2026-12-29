"""max topics tickets and media

Revision ID: e55a9c8071d2
Revises: d44e7c29a1b5
Create Date: 2026-12-29 12:24:10.613273
"""
from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'e55a9c8071d2'
down_revision: str | None = 'd44e7c29a1b5'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _notification_targets(targets: str) -> None:
    name = op.f("ck_notification_deliveries_notification_delivery_target_pair")
    op.drop_constraint(name, "notification_deliveries", type_="check")
    op.create_check_constraint(name, "notification_deliveries",
        "(target_entity_type IS NULL AND target_entity_id IS NULL) OR "
        f"(target_entity_type IS NOT NULL AND target_entity_type IN ({targets}) "
        "AND target_entity_id IS NOT NULL)")


def upgrade() -> None:
    _notification_targets("'deal','task','ticket','topic'")
    op.create_table('support_queues',
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('sla_minutes', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('close_hours', sa.Integer(), nullable=False),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_support_queues_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_support_queues')),
    sa.UniqueConstraint('workspace_id', 'name', name=op.f('uq_support_queues_workspace_id'))
    )
    op.create_table('support_queue_members',
    sa.Column('queue_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('role', sa.String(length=12), nullable=False),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("role IN ('dispatcher','agent','duty')", name=op.f('ck_support_queue_members_role')),
    sa.ForeignKeyConstraint(['queue_id'], ['support_queues.id'], name=op.f('fk_support_queue_members_queue_id_support_queues'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_support_queue_members_user_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_support_queue_members_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_support_queue_members')),
    sa.UniqueConstraint('queue_id', 'user_id', name=op.f('uq_support_queue_members_queue_id'))
    )
    op.create_index('ix_support_user', 'support_queue_members', ['workspace_id', 'user_id'], unique=False)
    op.create_table('max_revisions',
    sa.Column('connection_id', sa.Uuid(), nullable=False),
    sa.Column('mid', sa.String(length=512), nullable=False),
    sa.Column('removed', sa.Boolean(), nullable=False),
    sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['connection_id'], ['channel_connections.id'], name=op.f('fk_max_revisions_connection_id_channel_connections'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_max_revisions_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_max_revisions')),
    sa.UniqueConstraint('connection_id', 'mid', name=op.f('uq_max_revisions_connection_id'))
    )
    op.create_table('conversation_topics',
    sa.Column('conversation_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=12), nullable=False),
    sa.Column('deal_id', sa.Uuid(), nullable=True),
    sa.Column('assignee_id', sa.Uuid(), nullable=True),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('last_message_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('transfer_count', sa.Integer(), nullable=False),
    sa.Column('previous_activity_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('archived', sa.Boolean(), nullable=False),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(kind = 'sale' AND deal_id IS NOT NULL) OR (kind IN ('review','support','menu') AND deal_id IS NULL)", name=op.f('ck_conversation_topics_target')),
    sa.ForeignKeyConstraint(['assignee_id'], ['users.id'], name=op.f('fk_conversation_topics_assignee_id_users')),
    sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], name=op.f('fk_conversation_topics_conversation_id_conversations'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['deal_id'], ['deals.id'], name=op.f('fk_conversation_topics_deal_id_deals')),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_conversation_topics_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_conversation_topics')),
    sa.UniqueConstraint('workspace_id', 'conversation_id', 'id', name='uq_topic_scope')
    )
    op.create_index('ix_topics_chat_kind', 'conversation_topics', ['conversation_id', 'kind'], unique=False)
    op.create_index('ix_topics_deal', 'conversation_topics', ['deal_id'], unique=False)
    op.create_index('ix_topics_workspace_last', 'conversation_topics', ['workspace_id', 'last_message_at', 'id'], unique=False)
    op.create_table('max_actions',
    sa.Column('conversation_id', sa.Uuid(), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('data', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['conversation_id'], ['conversations.id'], name=op.f('fk_max_actions_conversation_id_conversations'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_max_actions_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_max_actions')),
    sa.UniqueConstraint('token_hash', name=op.f('uq_max_actions_token_hash'))
    )
    op.create_index(op.f('ix_max_actions_conversation_id'), 'max_actions', ['conversation_id'], unique=False)
    op.create_index(op.f('ix_max_actions_expires_at'), 'max_actions', ['expires_at'], unique=False)
    op.create_table('support_tickets',
    sa.Column('topic_id', sa.Uuid(), nullable=False),
    sa.Column('queue_id', sa.Uuid(), nullable=False),
    sa.Column('number', sa.Integer(), nullable=False),
    sa.Column('title', sa.String(length=240), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('priority', sa.String(length=12), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('assignee_id', sa.Uuid(), nullable=True),
    sa.Column('deal_id', sa.Uuid(), nullable=True),
    sa.Column('previous_ticket_id', sa.Uuid(), nullable=True),
    sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('first_response_due_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('first_response_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('overdue_notified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('close_after', sa.DateTime(timezone=True), nullable=True),
    sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('result', sa.String(length=500), nullable=True),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('new','in_progress','waiting','resolved','closed')", name=op.f('ck_support_tickets_state')),
    sa.ForeignKeyConstraint(['assignee_id'], ['users.id'], name=op.f('fk_support_tickets_assignee_id_users')),
    sa.ForeignKeyConstraint(['deal_id'], ['deals.id'], name=op.f('fk_support_tickets_deal_id_deals'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['previous_ticket_id'], ['support_tickets.id'], name=op.f('fk_support_tickets_previous_ticket_id_support_tickets')),
    sa.ForeignKeyConstraint(['queue_id'], ['support_queues.id'], name=op.f('fk_support_tickets_queue_id_support_queues')),
    sa.ForeignKeyConstraint(['topic_id'], ['conversation_topics.id'], name=op.f('fk_support_tickets_topic_id_conversation_topics'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_support_tickets_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_support_tickets')),
    sa.UniqueConstraint('topic_id', name=op.f('uq_support_tickets_topic_id')),
    sa.UniqueConstraint('workspace_id', 'number', name=op.f('uq_support_tickets_workspace_id'))
    )
    op.create_index('ix_support_agent', 'support_tickets', ['workspace_id', 'assignee_id', 'updated_at'], unique=False)
    op.create_index('ix_support_deal', 'support_tickets', ['deal_id'], unique=False)
    op.create_index('ix_support_due', 'support_tickets', ['queue_id', 'status', 'first_response_due_at'], unique=False)
    op.create_table('topic_reads',
    sa.Column('topic_id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('read_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['topic_id'], ['conversation_topics.id'], name=op.f('fk_topic_reads_topic_id_conversation_topics'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_topic_reads_user_id_users'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_topic_reads_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_topic_reads')),
    sa.UniqueConstraint('topic_id', 'user_id', name=op.f('uq_topic_reads_topic_id'))
    )
    op.create_table('max_media',
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('message_id', sa.Uuid(), nullable=False),
    sa.Column('event_id', sa.Uuid(), nullable=True),
    sa.Column('position', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=False),
    sa.Column('filename', sa.String(length=240), nullable=False),
    sa.Column('content_type', sa.String(length=255), nullable=True),
    sa.Column('size_bytes', sa.BigInteger(), nullable=True),
    sa.Column('object_key', sa.String(length=1024), nullable=True),
    sa.Column('sha256', sa.String(length=64), nullable=True),
    sa.Column('status', sa.String(length=24), nullable=False),
    sa.Column('error', sa.String(length=255), nullable=True),
    sa.Column('duration_seconds', sa.Float(), nullable=True),
    sa.Column('asr_status', sa.String(length=24), nullable=False),
    sa.Column('asr_error', sa.String(length=255), nullable=True),
    sa.Column('model_version', sa.String(length=100), nullable=True),
    sa.Column('transcript', sa.Text(), nullable=True),
    sa.Column('revisions', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('words', sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'), nullable=False),
    sa.Column('corrected_text', sa.Text(), nullable=True),
    sa.Column('corrected_by', sa.Uuid(), nullable=True),
    sa.Column('corrected_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['corrected_by'], ['users.id'], name=op.f('fk_max_media_corrected_by_users'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['event_id'], ['inbound_events.id'], name=op.f('fk_max_media_event_id_inbound_events'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], name=op.f('fk_max_media_message_id_messages'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_max_media_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_max_media')),
    sa.UniqueConstraint('event_id', 'position', name='uq_max_media_event_position')
    )
    op.create_index('ix_max_media_message', 'max_media', ['workspace_id', 'message_id', 'position'], unique=False)
    op.create_table('support_notes',
    sa.Column('ticket_id', sa.Uuid(), nullable=False),
    sa.Column('author_id', sa.Uuid(), nullable=False),
    sa.Column('body', sa.Text(), nullable=False),
    sa.Column('workspace_id', sa.Uuid(), nullable=False),
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['author_id'], ['users.id'], name=op.f('fk_support_notes_author_id_users')),
    sa.ForeignKeyConstraint(['ticket_id'], ['support_tickets.id'], name=op.f('fk_support_notes_ticket_id_support_tickets'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], name=op.f('fk_support_notes_workspace_id_workspaces'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_support_notes'))
    )
    op.create_index(op.f('ix_support_notes_ticket_id'), 'support_notes', ['ticket_id'], unique=False)
    op.add_column('messages', sa.Column('topic_id', sa.Uuid(), nullable=True))
    op.add_column('messages', sa.Column('client_key', sa.String(length=120), nullable=True))
    op.create_index('ix_messages_topic_created', 'messages', ['topic_id', 'created_at', 'id'], unique=False)
    op.create_unique_constraint('uq_message_topic_command', 'messages', ['topic_id', 'client_key'])
    op.create_foreign_key('fk_message_topic_scope', 'messages', 'conversation_topics', ['workspace_id', 'conversation_id', 'topic_id'], ['workspace_id', 'conversation_id', 'id'])


def downgrade() -> None:
    # Downgrading after activation would expose split subjects via the old chat ACL.
    if not op.get_context().as_sql and op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM conversation_topics)")
    ):
        raise RuntimeError("Archive and reconcile MAX topics before downgrading")
    _notification_targets("'deal','task'")
    op.drop_constraint('fk_message_topic_scope', 'messages', type_='foreignkey')
    op.drop_constraint('uq_message_topic_command', 'messages', type_='unique')
    op.drop_index('ix_messages_topic_created', table_name='messages')
    op.drop_column('messages', 'client_key')
    op.drop_column('messages', 'topic_id')
    op.drop_index(op.f('ix_support_notes_ticket_id'), table_name='support_notes')
    op.drop_table('support_notes')
    op.drop_index('ix_max_media_message', table_name='max_media')
    op.drop_table('max_media')
    op.drop_table('topic_reads')
    op.drop_index('ix_support_due', table_name='support_tickets')
    op.drop_index('ix_support_deal', table_name='support_tickets')
    op.drop_index('ix_support_agent', table_name='support_tickets')
    op.drop_table('support_tickets')
    op.drop_index(op.f('ix_max_actions_expires_at'), table_name='max_actions')
    op.drop_index(op.f('ix_max_actions_conversation_id'), table_name='max_actions')
    op.drop_table('max_actions')
    op.drop_index('ix_topics_workspace_last', table_name='conversation_topics')
    op.drop_index('ix_topics_deal', table_name='conversation_topics')
    op.drop_index('ix_topics_chat_kind', table_name='conversation_topics')
    op.drop_table('conversation_topics')
    op.drop_table('max_revisions')
    op.drop_index('ix_support_user', table_name='support_queue_members')
    op.drop_table('support_queue_members')
    op.drop_table('support_queues')
