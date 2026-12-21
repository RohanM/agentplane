import { expect, test } from "@playwright/test";
import type { Goal, NewGoal, NewTask, Task } from "../src/api";

test.use({ baseURL: process.env.TENDRIL_DISPATCH_URL });

declare global {
  interface Window {
    loadedOnce?: boolean;
  }
}

test("a sprout's transcript fills in while it runs, and the task ends Done", async ({ page, request }) => {
  const goal = (await (
    await request.post("/api/goals", {
      data: { title: "Answer a question", charter: "Find the answer.", gardener_profile: "gardener" } satisfies NewGoal,
    })
  ).json()) as Goal;
  const task = (await (
    await request.post("/api/tasks", {
      data: { goal: goal.id, title: "Find the answer", brief: "What is the answer?", profile: "sprout" } satisfies NewTask,
    })
  ).json()) as Task;

  await page.goto(`/tasks/${task.id}`);
  await page.evaluate(() => (window.loadedOnce = true));
  const transcript = page.getByRole("log");
  await expect(transcript).toContainText("Looking around first.");
  await expect(transcript).toContainText("→ bash");
  await expect(transcript).toContainText("<img src=x onerror=alert(1)>");
  await expect(transcript).not.toContainText("The answer is 42.");
  await expect(page.getByText("Running…")).toBeVisible();

  await expect(transcript).toContainText("The answer is 42.");
  await expect(transcript).toContainText("pi exited.");
  await expect(page.getByText("Done", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("destroyed the sprout")).toBeVisible();
  expect(await page.evaluate(() => window.loadedOnce)).toBe(true);

  // The gardener woke for the new goal, and again when the task ended.
  await page.goto(`/goals/${goal.id}`);
  const gardener = page.getByRole("region", { name: "Gardener" });
  await expect(gardener).toContainText("td-g1");
  await expect(gardener.getByRole("button", { name: "w2" })).toBeVisible();
  await expect(gardener.getByRole("log")).toContainText("Nothing to do.");
});
