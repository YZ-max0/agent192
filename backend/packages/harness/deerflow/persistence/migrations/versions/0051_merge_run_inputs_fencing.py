"""Join Run input and producer-fencing histories without rewriting either."""

revision = "0051_merge_run_inputs_fencing"
# 本地补丁 alembic-head-renumber：上游 0049_run_inputs 已在本仓顺延为
# 0050_run_inputs（0049_message_queue 占位，已上生产库 alembic_version）。
down_revision = ("0050_run_inputs", "0050_history_seed_authority")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
