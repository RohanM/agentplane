import { expect, test, type APIRequestContext } from "@playwright/test";
import type { Goal, NewGoal, NewTask, Task, TaskCommand } from "../src/api";

test.use({ baseURL: process.env.TENDRIL_URL });

async function post<T>(request: APIRequestContext, path: string, body: object): Promise<T> {
  const response = await request.post(path, { data: body });
  expect(response.ok(), `${path}: ${await response.text()}`).toBe(true);
  return (await response.json()) as T;
}

const command = (request: APIRequestContext, task: Task, cmd: TaskCommand) =>
  post<Task>(request, `/api/tasks/${task.id}/commands`, cmd);

async function state(request: APIRequestContext, task: Task): Promise<string> {
  return ((await (await request.get(`/api/tasks/${task.id}`)).json()) as Task).state.kind;
}

test("the operator answers, sends back and approves from the inbox", async ({ page, request }) => {
  const goal = await post<Goal>(request, "/api/goals", {
    title: "Act from the inbox",
    charter: "Everything the operator does, from the browser.",
    gardener_profile: "gardener",
  } satisfies NewGoal);
  const task = await post<Task>(request, "/api/tasks", {
    goal: goal.id,
    title: "Pick a flag name",
    brief: "Add a flag.",
    profile: "sprout",
  } satisfies NewTask);
  await command(request, task, { kind: "Claim", agent: "sprout-a", run: "ra" });
  await command(request, task, { kind: "Ask", on: "Operator", question: "Long or short flag?" });

  await page.goto("/");
  await page.getByPlaceholder("Your answer").fill("Long: --version.");
  await page.getByRole("button", { name: "Send answer" }).click();
  await expect(page.getByText("Nothing needs you right now.")).toBeVisible();
  expect(await state(request, task)).toBe("Open");

  await command(request, task, { kind: "Claim", agent: "sprout-b", run: "rb" });
  await command(request, task, { kind: "SubmitForReview", branch: "td/g1-t1", pr: null });
  await expect(page.getByRole("button", { name: "Approve" })).toBeVisible();
  await page.getByPlaceholder("What should change").fill("Add a test for it.");
  await page.getByRole("button", { name: "Send back" }).click();
  await expect(page.getByText("Nothing needs you right now.")).toBeVisible();
  expect(await state(request, task)).toBe("Open");

  await command(request, task, { kind: "Claim", agent: "sprout-c", run: "rc" });
  await command(request, task, { kind: "SubmitForReview", branch: "td/g1-t1", pr: null });
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("Nothing needs you right now.")).toBeVisible();
  expect(await state(request, task)).toBe("Done");

  await page.goto(`/tasks/${task.id}`);
  const comments = page.getByRole("region", { name: "Comments" });
  await expect(comments).toContainText("Long: --version.");
  await expect(comments).toContainText("Add a test for it.");
});

test("the operator comments on a goal and pauses it", async ({ page, request }) => {
  const goal = await post<Goal>(request, "/api/goals", {
    title: "Talk to the gardener",
    charter: "Chat is comments on the goal.",
    gardener_profile: "gardener",
  } satisfies NewGoal);
  await page.goto(`/goals/${goal.id}`);
  await page.getByPlaceholder("Write a comment").fill("How is it going?");
  await page.getByRole("button", { name: "Comment", exact: true }).click();
  await expect(page.getByRole("region", { name: "Comments" })).toContainText("How is it going?");
  await expect(page.getByPlaceholder("Write a comment")).toHaveValue("");

  await page.getByRole("button", { name: "Pause" }).click();
  await expect(page.getByRole("button", { name: "Resume" })).toBeVisible();
  await expect(page.getByText("Paused", { exact: true })).toBeVisible();
});
