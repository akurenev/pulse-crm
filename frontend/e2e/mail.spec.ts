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

test("orders mailboxes and chooses an independent default without changing the sender", async ({ page }, testInfo) => {
  const manage = page.getByRole("button", { name: "Управление почтой" });
  const account = page.getByRole("combobox", { name: "Мой ящик" });
  const pageErrors: string[] = [];
  page.on("pageerror", (e) => pageErrors.push(e.name));
  page.on("console", (msg) => { if (msg.type() === "error") pageErrors.push(msg.text()); });
  await expect(page).toHaveURL(/\/mail$/);
  await expect(page).toHaveTitle(/Pulse/i);
  for (const [name, email] of [["Отдел продаж", "sales@example.com"], ["Поддержка", "help@example.com"]]) {
    await manage.click();
    await page.getByRole("menuitem", { name: "Добавить почтовый ящик" }).click();
    const editor = page.getByRole("dialog", { name: "Подключить рабочую почту" });
    await editor.getByLabel("Название").fill(name);
    await editor.getByLabel("Адрес почты", { exact: true }).fill(email);
    await editor.getByText(/Серверы IMAP и SMTP/).click();
    const smtp = editor.getByRole("combobox", { name: "Порт и защита SMTP" });
    await expect(smtp).toHaveValue("587");
    await smtp.selectOption("465");
    await expect(smtp).toHaveValue("465");
    await editor.getByRole("button", { name: "Подключить ящик" }).click();
    await expect(editor).toBeHidden();
    await expect(account.locator("option:checked")).toHaveText(email);
  }
  const openSettings = async () => {
    await manage.click();
    await page.getByRole("menuitem", { name: "Порядок и основной ящик" }).click();
  };
  await account.selectOption({label: "employee@example.com"});
  await openSettings();
  const dialog = page.getByRole("dialog", { name: "Порядок и основной ящик" });
  const [first, second, third] = ["employee@example.com", "sales@example.com", "help@example.com"];
  await dialog.getByRole("button", {name: "Переместить выше — " + second}).click();
  const choice = dialog.getByRole("radio", {name: "Основной ящик — help@example.com"});
  await choice.check();
  await expect(choice).toBeChecked();
  await expect(dialog.locator("li").first().locator("strong")).toHaveText(second);
  await expect(dialog.getByRole("button", { name: "Сохранить" })).toBeInViewport({ ratio: 1 });
  expect(await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.screenshot({path: testInfo.outputPath("mailbox-layout.png"), animations: "disabled"});
  await dialog.getByRole("button", { name: "Сохранить" }).click();
  await expect(dialog).toBeHidden();
  await expect(account.locator("option")).toHaveText([second, first, third]);
  await expect(account.locator("option:checked")).toHaveText("employee@example.com");
  await openSettings();
  await expect(choice).toBeChecked();
  await dialog.getByRole("button", { name: "Отмена" }).click();
  await expect(page.locator("vite-error-overlay")).toHaveCount(0);
  expect(pageErrors).toEqual([]);
});
