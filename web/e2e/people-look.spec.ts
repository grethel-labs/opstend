import { expect, test, type Page } from "@playwright/test";

// Accounts, signing in and the first start in the new look. Signing in and setting up are for a
// person, and before anybody is signed in nothing goes to a language model.
test.use({ serviceWorkers: "block" });
test.afterEach(({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

type Entry = { id: string; name: string; value?: string };
const index = async (page: Page) => {
  await page.evaluate(() => window.page!.ready());
  return (await page.evaluate(() => window.page!.index())) as Entry[];
};
const refused = async (page: Page, id: string) => (await page.evaluate((id) => window.page!.invoke(id, "press"), id)).ok === false;

const outside = { user: null, setup: false, joining: false, demo: false, version: "1.0.0" };
const asked = (page: Page) => {
  const paths: string[] = [];
  page.on("request", (r) => { const path = new URL(r.url()).pathname; if (path.startsWith("/api/") && r.method() !== "GET") paths.push(path); });
  return paths;
};

test("signing in: a person only, passwords are never told, nothing goes to Zorec", async ({ page }) => {
  const paths = asked(page);
  await page.route("**/api/session", (route) => route.fulfill(route.request().method() === "GET" ? { json: outside } : { status: 401, json: { detail: "Wrong user name or password." } }));
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Sign in" })).toHaveAttribute("title", "Still missing: User name, Password");
  await page.getByLabel("User name").fill("anna");
  await page.getByLabel("Password").fill("not-the-password");
  const found = await index(page);
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  expect(JSON.stringify(found)).not.toContain("not-the-password");
  expect(await refused(page, "login/sign-in")).toBe(true);
  expect(paths).toEqual([]);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("Wrong user name or password.")).toBeVisible();
  expect(paths).toEqual(["/api/session"]);
});

test("the first start shows where it stands; codes and passwords stay with the person", async ({ page }) => {
  const paths = asked(page);
  await page.route("**/api/session", (route) => route.fulfill({ json: { ...outside, setup: true, needs_code: true, node: { name: "pi-2", address: "10.0.0.9" } } }));
  await page.goto("/#/setup");
  await page.getByRole("button", { name: /^A new OpsTend/ }).click();
  await expect(page.getByTestId("setup-way")).toContainText("Step 2 of 2: Account");
  await page.locator('input[name="setup-code"]').fill("QRST-UVWX-YZAB");
  await page.locator('input[name="new-password"]').fill("a long enough secret");
  const found = await index(page);
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  for (const secret of ["QRST-UVWX-YZAB", "a long enough secret"]) expect(JSON.stringify(found)).not.toContain(secret);
  expect(await refused(page, "setup/new/create")).toBe(true);
  await page.getByRole("button", { name: "Back" }).click();
  await page.getByRole("button", { name: /^Connect to my existing OpsTend/ }).click();
  await expect(page.getByTestId("setup-way")).toContainText("Step 2 of 3: Connection code");
  await page.getByRole("button", { name: "Back" }).click();
  await page.getByRole("button", { name: /^Restore my OpsTend/ }).click();
  await expect(page.getByTestId("setup-way")).toContainText("Step 2 of 3: Storage");
  expect(paths).toEqual([]);
});

test("accounts are changed by a person, and each part has one id", async ({ page }) => {
  await page.goto("/#/settings?tab=users");
  await page.getByRole("button", { name: "Add an account" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  const found = await index(page);
  expect(new Set(found.map((e) => e.id)).size).toBe(found.length);
  const paths = asked(page);
  for (const id of ["users/edit/save", "users/identity/save", "users/identity/test"]) expect(await refused(page, id)).toBe(true);
  expect(paths).toEqual([]);
});

for (const path of ["/", "/#/setup"]) {
  test(`on a phone ${path} does not scroll sideways`, async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 780 });
    await page.route("**/api/session", (route) => route.fulfill({ json: { ...outside, setup: path !== "/", needs_code: true, oidc: { label: "the identity provider of this house" } } }));
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  });
}

test("on a phone an account's marks have a line of their own", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 800 });
  await page.route("**/api/users", (route) => route.fulfill({ json: [{ id: "a", name: "anna", role: "admin", second_factor: true, created_at: null, source: "local", emergency: true }] }));
  await page.goto("/#/settings?tab=users");
  const row = page.getByRole("listitem").filter({ hasText: "anna" });
  const [name, mark] = [await row.locator(".person-name").boundingBox(), await row.getByText("Emergency account").boundingBox()];
  expect(mark!.y).toBeGreaterThanOrEqual(name!.y + name!.height);
  expect(mark!.height).toBeLessThan(30);
});

const provider = async (page: Page) => {
  const asked: string[] = [];
  await page.route("**/api/session", (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: { ...outside, oidc: { label: "the house" } } });
    asked.push("local");
    return route.fulfill({ status: 401, json: { detail: "Wrong user name or password." } });
  });
  await page.route("**/api/auth/oidc/login*", (route) => {
    asked.push(`provider ${route.request().method()} ${route.request().resourceType()}`);
    return route.fulfill({ contentType: "text/html", body: "<title>provider</title>" });
  });
  await page.goto("/");
  return asked;
};

for (const [how, press] of [
  ["a click", (page: Page) => page.getByRole("button", { name: "Sign in with the house" }).click()],
  ["Enter on the button", (page: Page) => page.getByRole("button", { name: "Sign in with the house" }).press("Enter")],
] as const) {
  test(`the identity provider is reached in the same tab by ${how}`, async ({ page, context }) => {
    const asked = await provider(page);
    await press(page);
    await expect(page).toHaveTitle("provider");
    expect(asked).toEqual(["provider GET document"]);
    expect(context.pages()).toHaveLength(1);
  });
}

for (const field of ["User name", "Password"]) {
  test(`Enter in ${field} signs in locally, not at the provider`, async ({ page }) => {
    const asked = await provider(page);
    await page.getByLabel("User name").fill("anna");
    await page.getByLabel("Password").fill("not-the-password");
    await page.getByLabel(field).press("Enter");
    await expect(page.getByText("Wrong user name or password.")).toBeVisible();
    expect(asked).toEqual(["local"]);
  });
}
