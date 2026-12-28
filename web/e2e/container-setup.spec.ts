import { expect, test } from "@playwright/test";

// A Proxmox server that is not ready for containers (#1006). The demo has none, so the server's
// answers are put in.

test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

const SETTINGS = {
  net: { bridge: "vmbr0", prefix: 24, gateway: "192.0.2.1", first: "192.0.2.235", last: "192.0.2.254", nameservers: ["192.0.2.1"] },
  storage: "local-lvm", template_storage: "local", host_address: "192.0.2.2",
};

test("the installation offers the settings for containers, a person corrects them, and a job is asked for", async ({ page }) => {
  await page.route("**/api/workloads/preview", async (route) => {
    const answer = await route.fetch();
    await route.fulfill({ json: { ...(await answer.json()), containers: { settings: true, firewall: true }, runtimes: { podman: "", "proxmox-lxc": "Not set up yet." } } });
  });
  await page.route("**/containers/suggest", (route) => route.fulfill({ json: { settings: SETTINGS, missing: [] } }));
  let sent: unknown;
  await page.route("**/containers/jobs", (route) => {
    sent = route.request().postDataJSON();
    return route.fulfill({ status: 409, json: { detail: "Not on the demo." } });
  });
  await page.goto("/#/apps/install/media-library");
  await page.locator('[name="app-id"]').fill(`ct-check-${Date.now() % 100000}`);
  await page.locator('[name="setting-admin_email"]').fill("lab@example.invalid");
  await page.getByLabel("Password of the mail account").fill("made-up-lab-password");
  await page.getByRole("button", { name: "Next" }).click();

  // Podman is chosen: only one quiet line, which opens on a press.
  const setup = page.getByTestId("container-setup");
  await expect(setup.getByText("The Proxmox firewall of this server is off.")).toBeHidden({ timeout: 15_000 });
  await setup.getByText("Set up Proxmox containers").click();
  await expect(setup).toContainText("The Proxmox firewall of this server is off.", { timeout: 15_000 });
  await setup.getByRole("button", { name: "Suggest settings" }).click();
  await expect(setup.locator('[name="ct-first"]')).toHaveValue("192.0.2.235");
  await expect(setup).toContainText("Your router must not hand them out itself");
  await setup.locator('[name="ct-first"]').fill("192.0.2.240");
  await setup.getByRole("button", { name: "Set up containers" }).click();
  await expect(page.getByRole("dialog")).toContainText("Not on the demo.");
  expect(sent).toEqual({ ...SETTINGS, net: { ...SETTINGS.net, first: "192.0.2.240" } });
});
