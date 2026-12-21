-- One row per sprout Tendril starts for a task. The run's id in Trellis is
-- 'r' || id. stage moves Claimed -> Spawned -> Settled -> Destroyed, and the
-- dispatcher resumes each run from its stage after a restart.
CREATE TABLE runs (
    id INTEGER PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks (id),
    gardener TEXT NOT NULL,
    sprout TEXT NOT NULL,
    stage TEXT NOT NULL
);

CREATE INDEX runs_task_id ON runs (task_id);
CREATE UNIQUE INDEX runs_live_task ON runs (task_id) WHERE stage != 'Destroyed';

-- The run's log as Trellis printed it, numbered from 1, so a reattach passes
-- the next number as --from. Every line is untrusted agent output.
CREATE TABLE run_lines (
    run_id INTEGER NOT NULL REFERENCES runs (id),
    line INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (run_id, line)
) WITHOUT ROWID;
