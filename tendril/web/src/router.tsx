import { createRootRoute, createRoute, createRouter, notFound } from "@tanstack/react-router";
import { Layout, NotFound } from "./components/Layout";
import { GoalPage } from "./pages/Goal";
import { GoalsPage } from "./pages/Goals";
import { InboxPage } from "./pages/Inbox";
import { TaskPage } from "./pages/Task";
import { parseGoalId, parseTaskId } from "./queries";

const rootRoute = createRootRoute({ component: Layout, notFoundComponent: NotFound });

const inboxRoute = createRoute({ getParentRoute: () => rootRoute, path: "/", component: InboxPage });

const goalsRoute = createRoute({ getParentRoute: () => rootRoute, path: "/goals", component: GoalsPage });

const goalRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/goals/$id",
  params: {
    parse: ({ id }) => ({ id: parseGoalId(id) ?? throwNotFound() }),
    stringify: ({ id }) => ({ id }),
  },
  component: function GoalRoute() {
    return <GoalPage id={goalRoute.useParams().id} />;
  },
});

const taskRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/tasks/$id",
  params: {
    parse: ({ id }) => ({ id: parseTaskId(id) ?? throwNotFound() }),
    stringify: ({ id }) => ({ id }),
  },
  component: function TaskRoute() {
    return <TaskPage id={taskRoute.useParams().id} />;
  },
});

function throwNotFound(): never {
  throw notFound();
}

export const router = createRouter({
  routeTree: rootRoute.addChildren([inboxRoute, goalsRoute, goalRoute, taskRoute]),
  defaultPreload: "intent",
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
