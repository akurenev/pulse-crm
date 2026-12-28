import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MailAccount } from "../../types/mail";
import { demoMailAccount } from "./demo";
import { MailAccountEditor } from "./MailDialogs";

const account = { ...demoMailAccount, has_credentials: true };
const mode = vi.hoisted(() => ({ remote: true }));
vi.mock("../../lib/api", async (original) => ({
  ...await original<typeof import("../../lib/api")>(),
  get remoteEnabled() { return mode.remote; },
}));

function openEditor(initial?: MailAccount) {
  const onSaved = vi.fn().mockResolvedValue(undefined);
  render(<MailAccountEditor account={initial} onSaved={onSaved} onConflict={vi.fn()} onClose={vi.fn()} />);
  return onSaved;
}

function connection(protocol: "IMAP" | "SMTP") {
  return screen.getByRole("combobox", { name: `Порт и защита ${protocol}` });
}

afterEach(() => { cleanup(); mode.remote = true; });

describe("mail server settings", () => {
  it("offers only compatible encrypted pairs when connecting a new mailbox", async () => {
    const user = userEvent.setup();
    const onSaved = openEditor();
    expect(screen.getByLabelText("Пароль ящика")).toBeRequired();
    await user.type(screen.getByLabelText("Адрес почты"), account.email);
    await user.type(screen.getByLabelText("Пароль ящика"), "example-only");
    await user.click(screen.getByText(/Серверы IMAP и SMTP/));
    expect(connection("IMAP")).toHaveDisplayValue("SSL/TLS · 993");
    expect(connection("SMTP")).toHaveDisplayValue("STARTTLS · 587");
    expect(within(connection("IMAP")).getAllByRole("option")).toHaveLength(2);
    expect(within(connection("SMTP")).getAllByRole("option")).toHaveLength(2);
    await user.selectOptions(connection("IMAP"), "143");
    await user.selectOptions(connection("SMTP"), "465");
    expect(connection("IMAP")).toHaveDisplayValue("STARTTLS · 143");
    expect(connection("SMTP")).toHaveDisplayValue("SSL/TLS · 465");
    await user.click(screen.getByRole("button", { name: "Подключить ящик" }));
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({
      username: account.email, imap_port: 143, imap_security: "starttls", smtp_port: 465, smtp_security: "ssl",
    }));
  });

  it("does not ask for or accept credentials in demo mode", async () => {
    mode.remote = false;
    const user = userEvent.setup();
    const onSaved = openEditor();
    const password = screen.getByLabelText("Пароль ящика");
    expect(password).toBeDisabled();
    expect(password).not.toBeRequired();
    await user.type(screen.getByLabelText("Адрес почты"), account.email);
    await user.click(screen.getByRole("button", { name: "Подключить ящик" }));
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ password: "" }));
  });

  it("lets an existing user change both pairs without changing hosts, login or password", async () => {
    const user = userEvent.setup();
    const onSaved = openEditor(account);
    await user.click(screen.getByText(/Серверы IMAP и SMTP/));
    for (const label of [/^Логин/, "Адрес почты", "Сервер IMAP", "Сервер SMTP"]) {
      expect(screen.getByLabelText(label)).toBeDisabled();
    }
    await user.selectOptions(connection("IMAP"), "143");
    await user.selectOptions(connection("SMTP"), "465");
    await user.click(screen.getByRole("button", { name: "Сохранить настройки" }));
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({
      username: account.username, imap_host: account.imap_host, smtp_host: account.smtp_host, password: "",
      imap_port: 143, imap_security: "starttls", smtp_port: 465, smtp_security: "ssl",
    }));
  });

  it("requires explicit confirmation of a compatible pair for a legacy SMTP mismatch", async () => {
    const user = userEvent.setup();
    const onSaved = openEditor({ ...account, smtp_port: 587, smtp_security: "ssl" });
    const save = screen.getByRole("button", { name: "Сохранить настройки" });
    expect(screen.getByRole("alert")).toHaveTextContent("SMTP 587 · SSL/TLS");
    expect(connection("SMTP").closest("details")).toHaveAttribute("open");
    expect(connection("SMTP")).toHaveValue("");
    expect(connection("SMTP")).toHaveAccessibleDescription(/Выберите подходящий вариант/);
    expect(connection("IMAP")).toHaveValue("993");
    expect(save).toBeDisabled();
    fireEvent.submit(save.closest("form")!);
    expect(onSaved).not.toHaveBeenCalled();
    await user.selectOptions(connection("SMTP"), "587");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(save).toBeEnabled();
    await user.click(save);
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({
      imap_port: 993, imap_security: "ssl", smtp_port: 587, smtp_security: "starttls",
    }));
  });

  it("requires both incompatible settings to be resolved", async () => {
    const user = userEvent.setup();
    openEditor({ ...account, imap_port: 143, smtp_port: 465 });
    const save = screen.getByRole("button", { name: "Сохранить настройки" });
    expect(connection("IMAP")).toHaveValue("");
    expect(connection("SMTP")).toHaveValue("");
    await user.selectOptions(connection("IMAP"), "993");
    expect(save).toBeDisabled();
    expect(screen.getByRole("alert")).not.toHaveTextContent("IMAP");
    await user.selectOptions(connection("SMTP"), "465");
    expect(save).toBeEnabled();
  });
});
