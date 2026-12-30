import { expect, type Page, test } from "@playwright/test";

async function fitsScreen(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

test("Opening a ticket clears its incoming messages without changing the sales counter", async ({ page }) => {
  await page.goto("/support");
  const unread = page.getByRole("button", { name: "Непрочитанные сообщения" });
  await expect(unread.locator(".nav-count")).toHaveText("5");
  await unread.click();
  await expect(unread).toHaveAttribute("aria-pressed", "true");
  const ticket = page.getByRole("link", { name: /Касса не печатает/ });
  await expect(ticket.locator(".nav-count")).toHaveText("2");
  await ticket.click();
  await expect(page.getByText(/После обновления касса/)).toBeVisible();
  await page.getByRole("link", { name: "Заявки", exact: true }).click();
  await expect(unread.locator(".nav-count")).toHaveText("3");
  await expect(ticket.locator(".nav-count")).toHaveCount(0);
  await unread.click();
  await expect(ticket).toHaveCount(0);
  const more = page.getByRole("link", { name: "Ещё", exact: true });
  if (await more.isVisible()) await more.click();
  await page.getByRole("link", { name: "Диалоги", exact: true }).click();
  await expect(unread.locator(".nav-count")).toHaveText("7");
  await unread.click();
  await expect(page.locator(".mx-dialog-row").filter({ hasText: "Демо-магазин" }).locator(".nav-count")).toHaveText("3");
  await fitsScreen(page);
});

test("MAX quick replies extend the sales draft without sending it", async ({ page }) => {
  await page.goto("/dialogs?topic=sale");
  const draft = page.getByPlaceholder(/Написать сообщение в MAX/);
  await draft.fill("Добрый день!");
  const sent = page.locator("article.mx-sent");
  const before = await sent.count();
  await page.getByRole("button", { name: "Быстрые ответы" }).click();
  const library = page.getByRole("dialog", { name: "Быстрые ответы" });
  await library.getByRole("searchbox").fill("статус");
  await expect(library.getByRole("button", { name: /Вставить ·/ })).toHaveCount(1);
  await fitsScreen(page);
  await library.getByRole("button", { name: "Вставить · Номер заказа" }).click();
  await expect(draft).toHaveValue(/^Добрый день!\nПодскажите.*номер заказа/);
  await expect(sent).toHaveCount(before);
});

test("Saved MAX replies can be used in tickets but not in team notes", async ({ page }) => {
  await page.goto("/support?ticket=request-128");
  await page.getByRole("button", { name: "Взять в работу" }).click();
  const replies = page.getByRole("button", { name: "Быстрые ответы" });
  await replies.click();
  const library = page.getByRole("dialog");
  await library.getByRole("button", { name: "Добавить ответ" }).click();
  await library.getByLabel("Название").fill("Версия");
  await library.getByLabel("Текст ответа").fill("Какая версия установлена?");
  await library.getByRole("button", { name: "Сохранить", exact: true }).click();
  await library.getByRole("button", { name: "Вставить · Версия" }).click();
  const draft = page.getByPlaceholder(/Написать в MAX/);
  await expect(draft).toHaveValue("Какая версия установлена?");
  await page.getByRole("button", { name: "Заметка команды" }).click();
  await expect(replies).toBeHidden();
  await expect(page.getByPlaceholder("Написать заметку команде")).toHaveValue("");
  await page.getByRole("button", { name: "Ответ в MAX" }).click();
  await expect(draft).toHaveValue("Какая версия установлена?");
  await fitsScreen(page);
});

test("Support dispatcher can inspect the trend by period and queue, then return to tickets", async ({ page }) => {
  await page.goto("/support");
  await page.getByRole("link", { name: "Аналитика", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Аналитика поддержки" })).toBeVisible();
  const period = page.getByRole("combobox", { name: "Период" });
  const points = page.getByRole("button", { name: /поступило .*завершено/ });
  await expect(period).toHaveValue("7");
  await expect(points).toHaveCount(7);
  await points.first().click();
  await expect(points.first()).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("combobox", { name: "Очередь" }).selectOption("help");
  await period.selectOption("30");
  await expect(points).toHaveCount(6);
  await expect(page.getByText("Текущая нагрузка")).toBeVisible();
  await fitsScreen(page);
  await period.selectOption("1");
  await expect(points).toHaveCount(1);
  await page.getByRole("link", { name: "Заявки", exact: true }).click();
  await expect(page.getByRole("searchbox", { name: "Поиск по заявкам" })).toBeVisible();
});
