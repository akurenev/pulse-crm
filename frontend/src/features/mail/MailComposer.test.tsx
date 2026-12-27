import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MailCompose } from "../../types/mail";
import { demoDraft, demoMailAccount, demoMailMessages } from "./demo";
import { composeFromMessage } from "./helpers";
import { MailComposer } from "./MailDialogs";

function openComposer(initial: MailCompose) {
  const onSave = vi.fn(async (compose: MailCompose) => demoDraft(demoMailAccount, compose, "demo-draft"));
  render(<MailComposer account={demoMailAccount} initial={initial} onSave={onSave}
    onClose={vi.fn()} onRemoveAttachment={vi.fn()} onConflict={vi.fn()} />);
  return onSave;
}

afterEach(cleanup);

describe("mail composer", () => {
  it("starts before the quoted text and shows existing copies when replying to all", async () => {
    const user = userEvent.setup();
    const reply = composeFromMessage(demoMailMessages[1], demoMailAccount, "reply-all");
    openComposer(reply);
    const body = screen.getByRole("textbox", { name: "Текст письма" });
    expect(body).toHaveFocus();
    await user.keyboard("Ответ");
    expect(body).toHaveValue("Ответ" + reply.body_text);
    expect(screen.getByRole("textbox", { name: "Копия" })).toHaveValue(reply.cc_addresses[0]);
  });

  it("saves hidden-copy recipients with a shortcut and never sends on Enter in an address field", async () => {
    const user = userEvent.setup();
    const onSave = openComposer({ to_addresses: [], cc_addresses: [], bcc_addresses: [], subject: "", body_text: "" });
    expect(screen.getByRole("textbox", { name: "Кому" })).toHaveFocus();
    await user.keyboard("client@example.com{Enter}");
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox", { name: "Скрытая копия" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Копия" }));
    await user.type(screen.getByRole("textbox", { name: "Скрытая копия" }), "copy@example.com");
    await user.keyboard("{Control>}s{/Control}");
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({
      to_addresses: ["client@example.com"], bcc_addresses: ["copy@example.com"],
    }), [], false, undefined, expect.any(Function));
    expect(await screen.findByRole("status")).toHaveTextContent("Черновик сохранён");
  });
});
