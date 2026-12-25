import { expect, test } from "@playwright/test";

import { CONTACT_EMAIL } from "../lib/contact";

/** Anyone can complain about a comment, so the address has to show signed out. */
for (const route of [
  "/en/comment-rules",
  "/es/comment-rules",
  "/hi/comment-rules",
  "/en/privacy",
]) {
  test(`${route} says where to write`, async ({ page }) => {
    await page.goto(route);
    const link = page.getByRole("main").getByRole("link", { name: CONTACT_EMAIL });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("href", `mailto:${CONTACT_EMAIL}`);
  });
}
