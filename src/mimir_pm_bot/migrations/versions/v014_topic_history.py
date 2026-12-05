from alembic import op

revision = "014_topic_history"
down_revision = "013_review_pipeline"


def upgrade() -> None:
    op.execute("CREATE INDEX versions_by_message ON versions(chat,message)")
    op.execute("""CREATE VIEW topic_messages AS
        WITH delivered AS (
            SELECT o.*, p.chat, p.topic,
                CASE WHEN o.kind='document' THEN
                    COALESCE(
                        json_extract(CASE WHEN json_valid(o.result) THEN o.result END,'$.message'),
                        CAST(o.result AS INTEGER)
                    )
                ELSE CAST(o.result AS INTEGER) END AS message
            FROM outputs o JOIN piles p ON p.id=o.pile
            WHERE o.state='sent' AND o.kind IN ('send','reply','document')
        )
        SELECT m.chat,m.topic,m.message,v.update_id AS version,v.speaker_kind,
            v.speaker_id,v.speaker_name,v.text,v.caption,v.sent,v.edited,v.reply_to
        FROM messages m JOIN versions v ON v.update_id=(
            SELECT latest.update_id FROM versions latest JOIN inbox i USING(update_id)
            WHERE latest.chat=m.chat AND latest.message=m.message
            ORDER BY i.arrived DESC,latest.update_id DESC LIMIT 1
        )
        UNION ALL
        SELECT d.chat,d.topic,d.message,NULL,'bot',b.bot,'Mimir',
            CASE WHEN d.kind='document' THEN
                '[document: ' || substr(d.payload,instr(d.payload,char(10))+1) || ']'
            ELSE d.payload END,NULL,NULL,NULL,target.message
        FROM delivered d CROSS JOIN binding b
        LEFT JOIN versions target ON target.update_id=d.target_version
        WHERE d.message > 0 AND NOT EXISTS (
            SELECT 1 FROM messages m WHERE m.chat=d.chat AND m.message=d.message
        )""")


def downgrade() -> None:
    op.execute("DROP VIEW topic_messages")
    op.drop_index("versions_by_message", table_name="versions")
