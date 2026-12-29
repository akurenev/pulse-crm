import { expect, test } from "@playwright/test";

test("MAX navigation leads from the workspace to the review inbox and support queue", async ({ page }) => {
  await page.goto("/deals");
  await page.locator(".app-shell").waitFor();
  const more = page.getByRole("link", { name: "Ещё", exact: true });
  if (await more.isVisible()) await more.click();
  await page.getByRole("link", { name: /^Диалоги/ }).click();
  await expect(page.getByRole("searchbox", { name: "Поиск по диалогам" })).toBeVisible();
  await page.locator(".mx-page").getByRole("link", { name: "Поддержка" }).click();
  await expect(page.getByRole("searchbox", { name: "Поиск по заявкам" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
});

test("Support queue filters fit the panel and keep the selection across widths", async ({ page }) => {
  await page.goto("/support");
  const table = page.locator(".mx-table");
  const picker = page.getByRole("combobox", { name: "Фильтр заявок" });
  const checkWidth = async () => {
    for (const element of [table, table.locator(".mx-tabs")]) {
      expect(await element.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    }
  };
  await page.setViewportSize({ width: 320, height: 640 });
  await expect(picker).toHaveValue("open");
  await expect(picker.locator("option")).toHaveCount(6);
  await picker.selectOption("closed");
  await expect(table.getByText("Заявок нет")).toBeVisible();
  await expect(picker.locator("option:checked")).toHaveText("Закрытые 0");
  await checkWidth();

  await page.getByRole("searchbox", { name: "Поиск по заявкам" }).fill("Касса не печатает");
  await picker.selectOption("unassigned");
  await expect(picker.locator("option:checked")).toHaveText("Без исполнителя 1");
  await expect(table.getByRole("link", { name: /Касса не печатает/ })).toBeVisible();
  await checkWidth();

  await page.setViewportSize({ width: 1440, height: 960 });
  await expect(picker).toBeHidden();
  await expect(table.getByRole("button", { name: "Без исполнителя 1" })).toHaveAttribute("aria-pressed", "true");
  await table.getByRole("button", { name: "Мои" }).click();
  await expect(table.getByText("Заявок нет")).toBeVisible();
  await page.setViewportSize({ width: 721, height: 900 });
  await expect(picker).toHaveValue("mine");
  await expect(page.getByRole("searchbox", { name: "Поиск по заявкам" })).toHaveValue("Касса не печатает");
  await picker.selectOption("open");
  await expect(table.getByRole("link", { name: /Касса не печатает/ })).toBeVisible();
  await checkWidth();
});

test("MAX channel selects the queue and limits local recognition to 30 minutes", async ({ page }) => {
  await page.goto("/settings");
  await page.getByRole("tab", { name: "Каналы" }).click();
  await expect(page.getByRole("button", { name: "Изменить канал MAX" })).toHaveCount(0);
  await page.getByRole("button", { name: "MAX в интеграциях" }).click();
  await expect(page.getByRole("tab", { name: "Интеграции" })).toHaveAttribute("aria-selected", "true");
  await page.getByRole("button", { name: "Настроить бота MAX · MAX" }).click();
  await expect(page.getByLabel("Тип канала")).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  const editor = page.getByRole("region", { name: "Настройки канала MAX" });
  await editor.getByRole("button", { name: "Маршруты и аудио" }).click();
  await expect(editor.getByLabel("Очередь поддержки")).toHaveValue("help");
  await expect(editor.getByLabel("Распознавание входящего аудио")).toBeChecked();
  const minutes = editor.getByLabel("Максимальная длительность, мин");
  await minutes.fill("31");
  await editor.getByRole("button", { name: "Сохранить канал" }).click();
  await expect(minutes).toBeVisible();
  await minutes.fill("15");
  await editor.getByRole("button", { name: "Сохранить канал" }).click();
  await expect(editor.getByText(/Канал сохранён/)).toBeVisible();
  await page.getByRole("tab", { name: "Очереди поддержки" }).click();
  await page.getByRole("button", { name: /Техподдержка/ }).click();
  await expect(page.getByLabel("Срочный, мин")).toHaveValue("10");
  await expect(page.getByLabel("Закрывать решённые заявки без ответа через, ч")).toHaveValue("48");
});

test("MAX review binds the selected topic, then shows a reply field", async ({ page }) => {
  await page.goto("/dialogs?topic=review");
  await expect(page.getByText(/Нужна ещё одна касса/)).toBeVisible();
  await expect(page.getByPlaceholder(/Написать сообщение в MAX/)).toHaveCount(0);
  if (page.viewportSize()!.width <= 1050) await page.getByRole("button", { name: "Связи", exact: true }).click();
  await page.getByRole("button", { name: "Привязать к сделке" }).click();
  const modal = page.getByRole("dialog");
  await modal.getByRole("radio").first().check();
  await modal.getByRole("button", { name: "Привязать к сделке" }).click();
  await expect(page.getByPlaceholder(/Написать сообщение в MAX/)).toBeVisible();
});

test("MAX ticket keeps a private note and a public reply separate", async ({ page }) => {
  await page.goto("/support");
  await page.getByRole("link", { name: /Касса не печатает/ }).click();
  await page.getByRole("button", { name: "Взять в работу" }).click();
  await page.getByPlaceholder(/Написать в MAX/).fill("Вопрос клиенту");
  await page.getByRole("button", { name: "Заметка команды" }).click();
  await page.getByPlaceholder("Написать заметку команде").fill("Проверить версию");
  await page.getByRole("button", { name: "Сохранить заметку" }).click();
  await expect(page.locator("article.mx-note")).toContainText("Проверить версию");
  await page.getByRole("button", { name: "Ответ в MAX" }).click();
  await expect(page.getByPlaceholder(/Написать в MAX/)).toHaveValue("Вопрос клиенту");
  await page.getByRole("button", { name: "Отправить", exact: true }).click();
  await expect(page.locator("article.mx-sent")).toHaveText(/Вопрос клиенту/);
  await page.getByRole("button", { name: "Решить", exact: true }).click();
  await page.getByLabel("Ответ клиенту в MAX").fill("Проверьте печать");
  await page.getByLabel("Результат для команды").fill("Исправлена настройка");
  await page.getByRole("button", { name: "Отправить и решить" }).click();
  await expect(page.locator(".mx-chat-head")).toContainText("Решена");
});

test("MAX deal transfers selected messages without sharing other files", async ({ page }) => {
  await page.goto("/deals?deal=deal-sloy");
  await page.getByRole("tab", { name: "Переписка" }).click();
  await page.getByRole("button", { name: "В поддержку" }).click();
  const dialog = page.getByRole("dialog", { name: "Новая заявка в поддержку" });
  await dialog.getByRole("checkbox", { name: /Ошибка.png/ }).check();
  await dialog.getByLabel("Тема заявки").fill("Ошибка при печати");
  await dialog.getByRole("button", { name: "Создать и передать" }).click();
  await expect(page.getByText(/Передано сообщений в поддержку/)).toBeVisible();
  await expect(page.getByText("Ошибка.png")).toHaveCount(0);
  await expect(page.getByText("Спецификация.pdf")).toBeVisible();
});
