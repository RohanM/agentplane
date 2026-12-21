import { expect, test, type APIRequestContext } from "@playwright/test";
import type { Goal, NewGoal, NewTask, Task, TaskCommand } from "../src/api";

test.use({ baseURL: process.env.TENDRIL_URL });

declare global {
  interface Window {
    loadedOnce?: boolean;
  }
}

async function post<T>(request: APIRequestContext, path: string, body: object): Promise<T> {
  const response = await request.post(path, { data: body });
  expect(response.ok(), `${path}: ${await response.text()}`).toBe(true);
  return (await response.json()) as T;
}

const newTask = (goal: Goal, title: string, blocked_by: Task["id"][] = []): NewTask => ({
  goal: goal.id,
  title,
  brief: `Do ${title.toLowerCase()}.`,
  profile: "sprout",
  blocked_by,
});

const command = (request: APIRequestContext, task: Task, cmd: TaskCommand) =>
  post<Task>(request, `/api/tasks/${task.id}/commands`, cmd);

test("a task change made through the API shows up without a reload", async ({ page, request }) => {
  const goal = await post<Goal>(request, "/api/goals", {
    title: "Watch the live feed",
    charter: "Changes appear in the browser as they happen.",
    gardener_profile: "gardener",
  } satisfies NewGoal);
  const t1 = await post<Task>(request, "/api/tasks", newTask(goal, "Lay the groundwork"));
  const t2 = await post<Task>(request, "/api/tasks", newTask(goal, "Build on it", [t1.id]));
  const t3 = await post<Task>(request, "/api/tasks", newTask(goal, "Check it", [t1.id]));

  await page.goto(`/goals/${goal.id}`);
  await expect(page.getByRole("status")).toHaveText("Live");
  const node = (task: Task) => page.locator(`.react-flow__node[data-id="${task.id}"]`);
  await expect(page.locator(".react-flow__node")).toHaveCount(3);
  for (const task of [t1, t2, t3]) await expect(node(task)).toContainText(task.title);
  await expect(page.locator(".react-flow__edge")).toHaveCount(2);
  await expect(node(t1)).toContainText("Open");

  await page.evaluate(() => (window.loadedOnce = true));
  await command(request, t1, { kind: "Claim", agent: "sprout-1", run: "run-1" });
  await expect(node(t1)).toContainText("Running");
  expect(await page.evaluate(() => window.loadedOnce)).toBe(true);

  const question = "Which repo should the groundwork go in?";
  await command(request, t1, { kind: "Ask", on: "Operator", question });
  await page.goto("/");
  const questions = page.getByRole("region", { name: "Questions" });
  await expect(questions).toContainText(t1.title);
  await expect(questions).toContainText(question);
  await expect(questions).toContainText(goal.title);
});
