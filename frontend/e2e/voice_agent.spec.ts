import { expect, test } from "@playwright/test";

test.describe("Voice Agent E2E (J1-J4)", () => {
  test("J1-J4 full customer call, OTP keypad, confirmation card, Back-Office & Agent Desk", async ({
    page,
  }) => {
    await page.goto("/?debug=1");

    // Global shell: Simulated banner & live providers
    await expect(page.locator(".sim-banner")).toContainText("SIMULATED INTEGRATION");
    await expect(page.locator(".provider-row")).toContainText("DB: OK");
    await expect(page.locator(".provider-row")).toContainText("LLM: OK");

    // Start Call (auto-starts mic with Chromium fake media device)
    await page.getByRole("button", { name: "Start call" }).click();
    await expect(page.getByRole("status")).toContainText("Listening");
    await expect(page.locator(".transcript-box")).toContainText("simulated banking integration", {
      timeout: 15000,
    });

    // J1: General KB / rate question
    const input = page.getByPlaceholder("Type a message instead...");
    await input.fill("What is the 1 year FD interest rate?");
    await page.getByRole("button", { name: "Send" }).click();
    await expect(page.locator(".transcript-box")).toContainText("6.75", { timeout: 25000 });
    await expect(page.getByText("Latency Debug (?debug=1)")).toBeVisible({ timeout: 20000 });

    // J2: REST-only OTP verification with Deepa Nair (9483828685)
    await page.getByRole("button", { name: "Verify OTP" }).click();
    const modal = page.getByRole("dialog", { name: "Secure Verification" });
    await expect(modal).toBeVisible();
    await modal.getByLabel("Registered Mobile Number").fill("9483828685");
    await modal.getByRole("button", { name: "Send OTP" }).click();

    const smsBox = modal.locator(".sms-box code");
    await expect(smsBox).toBeVisible({ timeout: 10000 });
    const otpCode = (await smsBox.textContent())?.trim() ?? "";
    expect(otpCode).toMatch(/^\d{6}$/);

    for (const digit of otpCode) {
      await modal.getByRole("button", { name: digit, exact: true }).click();
    }
    await modal.getByRole("button", { name: "Verify" }).click();
    await expect(modal).toBeHidden({ timeout: 10000 });
    await expect(page.locator(".badge-verified")).toContainText("Verified");

    // J2: Personalised balance read (wait specifically for the 2nd AGENT message, not CALLER text)
    await input.fill("What is my savings account balance?");
    await page.getByRole("button", { name: "Send" }).click();
    await expect(page.locator(".msg-agent").nth(1)).toContainText(/Royale|balance|₹|Rs/i, {
      timeout: 25000,
    });

    // J3: Controlled action -> ConfirmationCard -> cancel safely
    await input.fill("Enable online transactions on my debit card ending 3697");
    await page.getByRole("button", { name: "Send" }).click();
    const confirmCard = page.getByRole("alertdialog");
    await expect(confirmCard).toBeVisible({ timeout: 25000 });
    await confirmCard.getByRole("button", { name: "No, cancel" }).click();
    await expect(confirmCard).toBeHidden({ timeout: 15000 });

    // J4: Human handoff
    await input.fill("I want to speak to a human agent");
    await page.getByRole("button", { name: "Send" }).click();
    await expect(page.locator(".transcript-box")).toContainText("Transferring to", {
      timeout: 25000,
    });

    // End call & Call-Ended summary
    await page.getByRole("button", { name: "End call" }).click();
    await expect(page.getByText("Call Ended")).toBeVisible();

    // Bank Operations: Back-Office tool receipts & audit trail
    await page.getByRole("button", { name: "Back-Office" }).click();
    await expect(page.getByText("get_accounts").first()).toBeVisible({ timeout: 10000 });

    // Bank Operations: Agent Desk handoff queue
    await page.getByRole("button", { name: /Agent Desk/ }).click();
    await expect(page.locator(".data-table tbody tr").first()).toBeVisible({ timeout: 10000 });
  });
});
