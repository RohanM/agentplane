CREATE TABLE goals (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    charter TEXT NOT NULL,
    journal TEXT NOT NULL DEFAULT '',
    gardener_profile TEXT NOT NULL,
    gardener TEXT,
    schedule TEXT,
    state TEXT NOT NULL,
    state_kind TEXT GENERATED ALWAYS AS (json_extract(state, '$.kind')) STORED
);

CREATE TABLE tasks (
    id INTEGER PRIMARY KEY,
    goal_id INTEGER REFERENCES goals (id),
    title TEXT NOT NULL,
    brief TEXT NOT NULL,
    profile TEXT NOT NULL,
    repo TEXT,
    discovered_from INTEGER REFERENCES tasks (id),
    state TEXT NOT NULL,
    state_kind TEXT GENERATED ALWAYS AS (json_extract(state, '$.kind')) STORED
);

CREATE INDEX tasks_goal_id ON tasks (goal_id);
CREATE INDEX tasks_state_kind ON tasks (state_kind);

CREATE TABLE task_blockers (
    task_id INTEGER NOT NULL REFERENCES tasks (id),
    blocker_id INTEGER NOT NULL REFERENCES tasks (id),
    PRIMARY KEY (task_id, blocker_id)
);

CREATE VIEW ready_tasks AS
SELECT t.id
FROM tasks t
LEFT JOIN goals g ON g.id = t.goal_id
WHERE t.state_kind = 'Open'
  AND (t.goal_id IS NULL OR g.state_kind = 'Active')
  AND NOT EXISTS (
    SELECT 1
    FROM task_blockers b
    JOIN tasks blocker ON blocker.id = b.blocker_id
    WHERE b.task_id = t.id AND blocker.state_kind != 'Done'
  );

CREATE TABLE comments (
    id INTEGER PRIMARY KEY,
    item TEXT NOT NULL,
    actor TEXT NOT NULL,
    body TEXT NOT NULL,
    at TEXT NOT NULL
);

CREATE INDEX comments_item ON comments (item);

CREATE TABLE events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    item TEXT NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL
);
