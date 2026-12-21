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

-- One row per time Tendril wakes a goal's gardener. The run's id in Trellis
-- is 'w' || id. The digest is the goal's events in (after_seq, through_seq],
-- so a wake that is retried after a restart reads the same digest, and the
-- next wake starts after through_seq.
CREATE TABLE wakes (
    id INTEGER PRIMARY KEY,
    goal_id INTEGER NOT NULL REFERENCES goals (id),
    gardener TEXT NOT NULL,
    after_seq INTEGER NOT NULL,
    through_seq INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    stage TEXT NOT NULL,
    outcome TEXT
);

CREATE INDEX wakes_goal_id ON wakes (goal_id, id);
CREATE UNIQUE INDEX wakes_live_goal ON wakes (goal_id) WHERE stage = 'Started';

-- A run's log as Trellis printed it, numbered from 1, so a reattach passes
-- the next number as --from. run is the Trellis run id, a sprout's 'r7' or a
-- gardener's 'w3'. Every line is untrusted agent output.
CREATE TABLE run_lines (
    run TEXT NOT NULL,
    line INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (run, line)
) WITHOUT ROWID;
