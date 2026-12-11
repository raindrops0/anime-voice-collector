import { expect, test, type Page } from "@playwright/test";

/* What a person does most, checked in a real browser: the top bar fits, the views switch, a line can be labeled
   and the label undone, and the dialogs open and close. The tests share one workspace, so the ones that label
   undo what they did. */

const open = async (page: Page, lang: "en" | "zh" = "en", hash = "view=scene&ep=ep01") => {
  await page.addInitScript((lang) => {
    localStorage.setItem("lang", lang);
    localStorage.setItem("guide-seen", "1");
  }, lang);
  await page.goto(`/#${hash}`);
  await expect(page.getByText("おはようございます").first()).toBeVisible();
};

for (const lang of ["en", "zh"] as const) {
  test(`the top bar fits from 800 to 1400 pixels wide (${lang})`, async ({ page }) => {
    await open(page, lang);
    for (const width of [800, 1000, 1200, 1400]) {
      await page.setViewportSize({ width, height: 800 });
      const header = page.locator("header");
      /* Nothing runs off the right edge, and no text shown in it is cut short. */
      const overflow = await header.evaluate((h) => h.scrollWidth - h.clientWidth);
      expect(overflow, `overflow at ${width}px`).toBeLessThanOrEqual(0);
      const clipped = await header.evaluate((h) =>
        [...h.querySelectorAll<HTMLElement>("*")]
          .filter(
            (e) => e.offsetParent !== null && e.children.length === 0 && e.textContent?.trim(),
          )
          .filter((e) => e.scrollWidth > e.clientWidth + 1)
          .map((e) => e.textContent),
      );
      expect(clipped, `text cut short at ${width}px`).toEqual([]);
    }
  });
}

test("the views switch with the tabs and the shortcut keys", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: "Characters" }).click();
  await expect(page).toHaveURL(/view=roles/);
  await page.keyboard.press("e");
  await expect(page).toHaveURL(/view=export/);
  await page.keyboard.press("g");
  await expect(page).toHaveURL(/view=groups/);
  await page.keyboard.press("s");
  await expect(page).toHaveURL(/view=scene/);
});

test("Q labels the line Other, and Z undoes it", async ({ page }) => {
  await open(page);
  const confirmed = page.getByRole("checkbox", { name: /^Confirmed \d+$/ });
  await expect(confirmed).toHaveAccessibleName("Confirmed 0");
  await page.keyboard.press("q");
  await expect(confirmed).toHaveAccessibleName("Confirmed 1");
  await page.keyboard.press("z");
  await expect(confirmed).toHaveAccessibleName("Confirmed 0");
});

test("a new character is named in the app's own dialog, not the browser's", async ({ page }) => {
  await open(page);
  page.on("dialog", (d) => {
    throw new Error(`the browser's own ${d.type()} box opened`);
  });
  await page.keyboard.press("n");
  await page.getByRole("dialog").getByRole("button", { name: /Save/ }).click();
  await page.keyboard.press("o");
  await page.getByRole("button", { name: "Name", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText('Name "Character 1"')).toBeVisible();
  await dialog.getByRole("textbox").fill("Alice");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/role=Alice/);
  await page.keyboard.press("z");
  await expect(page).toHaveURL(/role=Character(%20|\+)1/);
  await page.keyboard.press("z");
  await expect(page.getByRole("button", { name: "Name", exact: true })).toHaveCount(0);
});

test("the episode menu switches episodes", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: "ep01" }).click();
  await page.getByRole("menuitemradio", { name: "ep02" }).click();
  await expect(page).toHaveURL(/ep=ep02/);
  await expect(page.getByRole("menu")).toBeHidden();
});

test("the add dialog opens from the episode menu and closes with Escape", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: "ep01" }).click();
  await page.getByRole("menuitem", { name: "Add an episode…" }).click();
  await expect(page.getByText("Video file")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByText("Video file")).toBeHidden();
});

test("the shortcuts popover opens near its button with ? and closes with Escape", async ({
  page,
}) => {
  await open(page);
  const trigger = page.getByRole("button", { name: "All shortcuts" });
  const triggerBox = await trigger.boundingBox();
  await page.keyboard.press("?");
  const title = page.getByText("Keyboard shortcuts", { exact: true });
  await expect(title).toBeVisible();
  const popup = page.locator("[data-slot=popover-content]").last();
  const popupBox = await popup.boundingBox();
  expect(triggerBox).not.toBeNull();
  expect(popupBox).not.toBeNull();
  if (triggerBox && popupBox) {
    /* Anchored just below the top-right ? button, aligned to its right edge. */
    expect(popupBox.y).toBeGreaterThanOrEqual(triggerBox.y + triggerBox.height);
    expect(popupBox.y).toBeLessThan(triggerBox.y + triggerBox.height + 24);
    expect(Math.abs(popupBox.x + popupBox.width - (triggerBox.x + triggerBox.width))).toBeLessThan(
      24,
    );
  }
  await page.keyboard.press("Escape");
  await expect(title).toBeHidden();
});

test("the workspace switcher popover opens near its top-left button", async ({ page }) => {
  await open(page);
  const trigger = page.getByRole("button", { name: /Switch workspace/ });
  const triggerBox = await trigger.boundingBox();
  await trigger.click();
  const title = page.getByText("Switch workspace", { exact: true });
  await expect(title).toBeVisible();
  const popup = page.locator("[data-slot=popover-content]").last();
  const popupBox = await popup.boundingBox();
  expect(triggerBox).not.toBeNull();
  expect(popupBox).not.toBeNull();
  if (triggerBox && popupBox) {
    expect(popupBox.y).toBeGreaterThanOrEqual(triggerBox.y + triggerBox.height);
    expect(popupBox.y).toBeLessThan(triggerBox.y + triggerBox.height + 24);
    expect(Math.abs(popupBox.x - triggerBox.x)).toBeLessThan(24);
  }
  await page.keyboard.press("Escape");
  await expect(title).toBeHidden();
});

test("dark colors are kept after a reload", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: /dark colors/i }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.reload();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.getByRole("button", { name: /light colors/i }).click();
  await expect(page.locator("html")).not.toHaveClass(/dark/);
});

test("the language button switches the page to Chinese and back", async ({ page }) => {
  await open(page);
  await page.getByRole("button", { name: "切换到中文" }).click();
  await expect(page.getByRole("button", { name: "角色", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Switch to English" }).click();
  await expect(page.getByRole("button", { name: "Characters", exact: true })).toBeVisible();
});

test("an export keeps running and shows its result after a page refresh", async ({ page }) => {
  await open(page);
  const clips = await (await page.request.get("/api/clips?episode=ep01")).json();
  const labeled = await page.request.post("/api/label", {
    data: { clips: [clips[0].id], label: "Browser export" },
  });
  expect(labeled.ok()).toBe(true);
  await page.goto("/#view=export&ep=ep01");
  await expect(page.getByRole("heading", { name: "Export training data" })).toBeVisible();
  let accepted: (job: { id: string }) => void = () => {};
  const firstAccepted = new Promise<{ id: string }>((resolve) => {
    accepted = resolve;
  });
  let first = true;
  await page.route("**/api/commands", async (route) => {
    if (!first) {
      await route.continue();
      return;
    }
    first = false;
    const response = await route.fetch();
    accepted(await response.json());
    // The server accepted the command, but the page is refreshed before receiving its reply.
    await new Promise((resolve) => setTimeout(resolve, 1000));
    await route.fulfill({ response }).catch(() => {});
  });
  await page.getByRole("button", { name: /^Export \d+ characters?$/ }).click();
  const job = await firstAccepted;
  expect(job.id).toBeTruthy();
  await page.reload();
  await expect(page.getByText("Exported:", { exact: true })).toBeVisible({ timeout: 20000 });
  const result = await (await page.request.get(`/api/jobs/${job.id}`)).json();
  expect(result.state).toBe("done");
  expect(result.result.files).toBeGreaterThan(0);
  const jobs = await (await page.request.get("/api/agent/jobs")).json();
  expect(jobs.filter((j: { kind: string }) => j.kind === "export")).toHaveLength(1);
  await page.request.post("/api/undo");
});
