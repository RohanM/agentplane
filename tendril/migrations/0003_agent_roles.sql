CREATE UNIQUE INDEX goals_gardener ON goals (gardener) WHERE gardener IS NOT NULL;
CREATE UNIQUE INDEX tasks_running_agent ON tasks (state ->> '$.agent') WHERE state_kind = 'Running';
