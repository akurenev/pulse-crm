import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.goto("/mail");
});

test("scrolls only the selected message and keeps the list position on Back", async ({ page }, testInfo) => {
  const list = page.getByRole("region", { name: "Список писем" });
  const item = list.getByRole("button", { name: /Проектная команда/ });
  await expect(item).toBeVisible();
  const offset = await list.evaluate((node) => (node.scrollTop = 110));
  await item.click();

  const body = page.getByRole("region", { name: "Содержимое письма" });
  await expect(body.getByRole("heading", { name: "План запуска проекта" })).toBeVisible();
  await expect(body).toBeFocused();
  await body.hover();
  await page.mouse.wheel(0, 650);
  await expect.poll(() => body.evaluate((node) => node.scrollTop)).toBeGreaterThan(100);
  const reply = page.getByRole("button", { name: "Ответить", exact: true });
  await expect(reply).toBeInViewport({ ratio: 1 });
  await expect(page.getByRole("button", { name: "Отметить непрочитанным" })).toBeInViewport({ ratio: 1 });
  expect(await page.evaluate(() => window.scrollY)).toBe(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
  if (testInfo.project.name === "desktop") {
    expect(await list.evaluate((node) => node.scrollTop)).toBe(offset);
    await page.getByRole("button", { name: "Развернуть письмо" }).click();
    await expect(list).toBeHidden();
    await page.keyboard.press("Escape");
    await expect(list).toBeVisible();
  } else {
    await expect(list).toBeHidden();
    await expect(page.getByRole("button", { name: "К письмам" })).toBeVisible();
  }

  await page.getByRole("button", { name: "Следующее письмо" }).click();
  await expect(body.getByRole("heading", { name: "Материалы для мастерской" })).toBeInViewport();
  expect(await body.evaluate((node) => node.scrollTop)).toBe(0);
  await page.goBack();
  await expect(list).toBeVisible();
  expect(await list.evaluate((node) => node.scrollTop)).toBe(offset);
});

test("stars without opening, combines filters with search and resets the empty state", async ({ page }) => {
  const list = page.getByRole("region", { name: "Список писем" });
  const star = list.getByRole("button", { name: "Звезда письма «Встреча по проекту»" });
  await star.click();
  await page.getByRole("button", { name: "Со звездой", exact: true }).click();
  await page.getByRole("searchbox").fill("partner@example.com");
  await expect(star).toHaveAttribute("aria-pressed", "true");
  await expect(list.getByRole("button", { name: /Тестовый клиент/ })).toHaveCount(0);
  await star.click();
  await list.getByRole("button", { name: "Сбросить поиск и фильтр" }).click();
  await expect(star).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByRole("searchbox")).toHaveValue("");
});

test("keeps the response above its quote and the composer actions in reach", async ({ page }) => {
  await page.getByRole("button", { name: /Проектная команда/ }).click();
  await page.getByRole("button", { name: "Ответить", exact: true }).click();
  const dialog = page.getByRole("dialog");
  const field = dialog.getByRole("textbox", { name: "Текст письма" });
  await expect(field).toBeFocused();
  await page.keyboard.insertText("Подтверждаю");
  await expect(field).toHaveValue(/^Подтверждаю\n\n/);
  await page.setViewportSize({ width: page.viewportSize()!.width, height: 395 });
  await dialog.locator(".mail-compose__fields").evaluate((node) => { node.scrollTop = node.scrollHeight; });
  await expect(dialog.getByRole("button", { name: "Отправить" })).toBeInViewport({ ratio: 1 });
  await expect(dialog.getByRole("button", { name: "Сохранить черновик" })).toBeInViewport({ ratio: 1 });
});
