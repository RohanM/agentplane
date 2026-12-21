import { expect, test } from "@playwright/test";
import type { Goal, NewGoal } from "../src/api";

test.use({ baseURL: process.env.TENDRIL_DISPATCH_URL });

test("a gardener plans its goal, its task runs, and it answers a comment", async ({ page, request }) => {
  const goal = (await (
    await request.post("/api/goals", {
      data: {
        title: "Let the gardener plan",
        charter: "PLAN-WITH-TOOLS: find the answer.",
        gardener_profile: "gardener",
      } satisfies NewGoal,
    })
  ).json()) as Goal;

  await page.goto(`/goals/${goal.id}`);
  const node = page.locator(".react-flow__node");
  await expect(node).toHaveCount(1);
  await expect(node).toContainText("Answer it");
  await expect(page.getByRole("region", { name: "Journal" })).toContainText("Planned one task to find the answer.");
  await expect(node).toContainText("Done");

  await page.getByPlaceholder("Write a comment").fill("How is it going?");
  await page.getByRole("button", { name: "Comment", exact: true }).click();
  const comments = page.getByRole("region", { name: "Comments" });
  await expect(comments).toContainText("The task is done: the answer is 42.");
  await expect(comments).toContainText(/td-g\d+/);
});
