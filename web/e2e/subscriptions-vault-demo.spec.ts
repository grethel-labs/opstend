// The password manager's card against the demo server itself, no answers set up by the test (#538).
// Made-up lab credentials only. The demo has no Vaultwarden, so both sign-ins are refused with the
// server's sentence before any job is made; nothing is stored and the test can run again.
import { expect, test } from "@playwright/test";

test.use({ serviceWorkers: "block" });

test("the demo's password manager: its state, and the server's refusals with the secrets emptied", async ({ page }) => {
  await page.goto("/#/subscriptions");
  const card = page.getByTestId("sub-vault-card");
  await expect(page.getByTestId("sub-vault-state")).toHaveText("Not connected");
  const fill = async (id: string) => {
    await card.getByLabel("Client ID").fill(id);
    await card.getByLabel("Client secret", { exact: true }).fill("made-up-lab-secret");
    await card.getByLabel("Master password", { exact: true }).fill("made-up-lab-password");
    await card.getByRole("button", { name: "Connect as a job" }).click();
  };
  await fill("not-a-client-id");
  const refused = page.getByRole("dialog", { name: "That did not work" });
  await expect(refused).toContainText("Give the personal API key of OpsTend's own account and its master password.");
  await refused.getByRole("button", { name: "Cancel" }).click();
  await expect(card.getByLabel("Client secret", { exact: true })).toHaveValue("");
  await expect(card.getByLabel("Master password", { exact: true })).toHaveValue("");
  // A well-formed sign-in: the demo has no Vaultwarden, so the server refuses before any job.
  await fill("user.made-up-lab-id");
  await expect(refused).toContainText("Install Vaultwarden first, and keep it running.");
  await expect(card.getByLabel("Client secret", { exact: true })).toHaveValue("");
  await expect(card.getByLabel("Master password", { exact: true })).toHaveValue("");
  await refused.getByRole("button", { name: "Cancel" }).click();
  await page.goto("/#/subscriptions");
  await expect(page.getByTestId("sub-vault-state")).toHaveText("Not connected");
});
