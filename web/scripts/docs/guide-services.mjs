// The guide to adding your own service, from nothing to running in operation.
// Every picture is made by really doing the steps in the demo.

const button = (name) => (page, t) => page.getByRole("button", { name: t(name), exact: true });
const link = (name) => (page, t) => page.getByRole("link", { name: t(name), exact: true });
const css = (selector) => (page) => page.locator(selector);
const field = (name) => (page) => page.locator(`[name="${name}"]`);

/** Let the demo's scripted model build the example adapter, and wait for the result. */
async function buildExample(page, t) {
  await button("Load example")(page, t).click();
  await button("Build the adapter with AI")(page, t).click();
  await button("Approve and run")(page, t).click();
  await page.getByText(t("Check before you approve"), { exact: true }).waitFor({ timeout: 60_000 });
}

/** From a build or a saved draft into the install wizard, `steps` pages in. */
async function wizard(page, t, steps) {
  await link("Try it in a sandbox")(page, t).first().click();
  // Views share one demo, so every sandbox gets its own short name.
  await page.locator('input[name="app-id"]').fill(`probe-${Date.now() % 1_000_000}`);
  for (let i = 0; i < steps; i++) {
    await button("Next")(page, t).click();
    await page.locator(`[aria-current="step"]`).filter({ hasText: new RegExp(`^\\D+ ${i + 2}\\b`) }).waitFor();
  }
}

const ADAPTER_FACTS = '[data-el$="/adapter"] .facts-list';

export const services = {
  title: { en: "Add your own service" },
  lead: {
    en: `To run a piece of software, OpsTend needs an **adapter**: a small description of its containers, settings, passwords, data, network access and checks. Everything else follows from it: installing, watching, backing up, updating, controlling.

| Way | When | What you need |
| --- | --- | --- |
| **From the catalog** | The software is included | nothing else |
| **A: Built with AI** | There is a GitHub repository or installation instructions | an [AI model](settings.md#zorec-and-ai) (local or external) |
| **B: Write it yourself** | You want to decide everything, or have no AI | some YAML; a template is included |

Both end the same way: **draft → sandbox → checks passed → approved by an administrator → operation.** Before approval a draft runs only in sealed sandboxes without internet or real data.

!!! note "To try it"
    All pictures come from the demo. There a scripted example "model" writes the adapter and the sandbox is pretended. In your OpsTend the same steps run with your model on your hosts.`,
  },
  tail: {
    en: `## When something does not work

| What you see | What it means | What to do |
| --- | --- | --- |
| "Needs your decision" with image names | The draft uses an image the project names nowhere | Look the image up. If it is right, allow it as administrator; otherwise give a hint |
| Attempts fail on the same check | The model misunderstands the software | Give a hint, e.g. "the web interface listens on port 9000" |
| A password you want to sign in with is listed as "made up, never shown" | OpsTend would invent it | **Do not approve.** Hint: "the user chooses the admin password" |
| Checks pass but the application is useless | Checks only prove that it answers | Sign in and try it in the sandbox before approving |
| A container does not start | often: needs to write (\`read_only: false\`) or a variable | Read the last log lines of the attempt |

All rules and fields: [adapter format](../../reference/adapter.md). Background and limits: [adapters built with AI](../../adapters.md).`,
  },
  views: [
    {
      id: "svc-start", url: "/#/apps",
      title: { en: "1. Where you start" },
      intro: { en: "**Applications** shows what runs. Every way starts here." },
      marks: [
        { find: css('[data-testid="section-available"] h2'), en: "From the catalog: ready adapters. If your software is there, skip to [step 8](#8-install-settings)." },
        { find: link("Add any software"), en: "**Add any software:** where both ways of your own start." },
      ],
    },
    {
      id: "svc-add", url: "/#/apps/new",
      steps: async (page, t) => button("Load example")(page, t).click(),
      title: { en: "2. Way A: give the source" },
      intro: { en: "The model reads the repository's compose and container files, README and installation pages, all from the same revision." },
      marks: [
        { find: field("repo"), en: "The GitHub repository. Only add software whose repository you trust." },
        { find: css('[data-el="new/from"] details summary'), en: "No repository? Paste the installation instructions here (for example a `docker run`) and give a name." },
        { find: css('[data-el="new/from"] p.small'), en: "Which model writes and where data goes: a local one keeps everything at home; otherwise project files and sandbox logs go to the provider." },
        { find: button("Build the adapter with AI"), en: "Creates a job first. Nothing happens yet." },
        { find: css('[data-el="new/write"]'), en: "Way B: write it yourself ([step 11](#11-way-b-write-it-yourself))." },
      ],
    },
    {
      id: "svc-approve", url: "/#/apps/new",
      steps: async (page, t) => {
        await button("Load example")(page, t).click();
        await button("Build the adapter with AI")(page, t).click();
        await button("Approve and run")(page, t).waitFor();
      },
      title: { en: "3. Check and approve the job" },
      intro: { en: "Like every change, a build is a job with a preview." },
      marks: [
        { find: css("dialog[open]"), en: "What will happen: read, let the model write, try in the sandbox, improve, remove the sandbox." },
        { find: button("Approve and run"), en: "Approving starts the build. With local models it takes a few minutes." },
      ],
    },
    {
      id: "svc-attempts", url: "/#/apps/new",
      steps: async (page, t) => {
        await buildExample(page, t);
        const first = page.locator("details.item", { hasText: t("Attempt {number}").replace("{number}", "1") });
        await first.locator("> summary").click();
        await first.scrollIntoViewIfNeeded();
      },
      title: { en: "4. Follow the attempts" },
      intro: { en: "Every draft is checked and started in the sandbox. What fails goes back to the model with check results and logs. Here the first attempt failed and the second passed." },
      marks: [
        { find: (page, t) => page.locator("details.item", { hasText: t("Attempt {number}").replace("{number}", "2") }).locator("> summary"), en: "The second attempt passed. The model says what it changed." },
        { find: (page, t) => page.locator("details.item", { hasText: t("Attempt {number}").replace("{number}", "1") }), en: "The first: which check failed, which containers crashed, the last log lines and the draft itself. Secrets are removed from the logs." },
      ],
    },
    {
      id: "svc-review", url: "/#/apps/new", steps: buildExample,
      title: { en: "5. Check before you approve" },
      intro: { en: "A passed adapter is only **tested**. Read calmly what it would get." },
      marks: [
        { find: css(ADAPTER_FACTS), en: "Images, open ports, internet, devices, data to keep, passwords asked for and made up, resources, checks and later commands." },
        { find: link("Try it in a sandbox"), en: "Try it yourself first: sign in, test what matters." },
        { find: button("Approve the adapter"), en: "Administrators only. Only then can the software be installed for operation." },
      ],
    },
    {
      id: "svc-hint", url: "/#/apps/new",
      steps: async (page, t) => {
        await buildExample(page, t);
        const hint = page.locator('input[name="hint"]');
        await hint.fill("The user chooses the admin password");
        // The button below the field must be in the picture too.
        await hint.evaluate((el) => el.scrollIntoView({ block: "center" }));
      },
      title: { en: "6. Correct it with a hint" },
      intro: { en: "Passing checks only means the software answers. If something is wrong, tell the model, even after it passed. It writes a new draft, which is tested again; the old one can no longer be approved." },
      marks: [
        { find: field("hint"), en: "What should be different, in a sentence. It helps a failed build too." },
        { find: button("Write a different draft"), en: "Creates another job to approve." },
      ],
    },
    {
      id: "svc-catalog", url: "/#/apps?filter=available",
      title: { en: "7. In the catalog" },
      intro: { en: "Approved and built-in adapters are in the catalog. Drafts are marked and can only be tried in a sandbox." },
      marks: [
        { find: css('[data-testid="program-tile"]'), en: "One card per software: category, version, network access and devices." },
        { find: css('[data-testid="program-tile"] a.btn.primary'), en: "**Install** opens the wizard." },
      ],
    },
    {
      id: "svc-wizard", url: "/#/apps/new",
      steps: async (page, t) => { await buildExample(page, t); await wizard(page, t, 0); },
      title: { en: "8. Install: settings" },
      intro: { en: "The wizard has three steps: settings, where and how, check. The fields come from the adapter; resources, devices and network are under **Advanced**." },
      marks: [
        { find: css(".app-way"), en: "Where you are." },
        { find: field("app-name"), en: "The name shown in the app." },
        { find: field("app-id"), en: "Short name for containers and network; must be free." },
        { find: button("Next"), en: "Next. Passwords OpsTend may make up can stay empty." },
      ],
    },
    {
      id: "svc-where", url: "/#/apps/new",
      steps: async (page, t) => { await buildExample(page, t); await wizard(page, t, 1); await page.locator('input[name="host"]').first().waitFor(); },
      title: { en: "9. Where and how" },
      intro: { en: "CPU and memory limits, devices and network access are under **Advanced** on the first step. Here you choose how and where it runs." },
      marks: [
        { find: css('label.choice:has(input[name="env"])'), en: "**Sandbox:** no internet, no real data, removed by itself after a few hours." },
        { find: (page) => page.locator('label.choice:has(input[name="env"])').nth(1), en: "**For operation:** only once the adapter is approved." },
        { find: (page) => page.locator('label.choice:has(input[name="host"])').first(), en: "Hosts ranked by what is not yet promised to applications, and by devices; unsuitable ones say why." },
      ],
    },
    {
      id: "svc-check", url: "/#/apps/new",
      steps: async (page, t) => { await buildExample(page, t); await wizard(page, t, 2); await page.waitForTimeout(3000); },
      title: { en: "10. Check and start" },
      intro: { en: "Last you see the isolation as a picture and every step OpsTend will take. Then, as always, you approve." },
      marks: [
        { find: css(`[data-el="install/flows"]`), en: "Who reaches the application and where it may go." },
        { find: css(".content ol.steps"), en: "The steps of the job." },
        { find: button("Start the sandbox"), en: "Creates the job to approve." },
      ],
    },
    {
      id: "svc-write", url: "/#/apps/write",
      steps: async (page) => page.locator('[name="adapter-yaml"]').waitFor(),
      title: { en: "11. Way B: write it yourself" },
      intro: { en: "**Add any software → Write the adapter yourself.** The template is complete, commented and passes every check." },
      marks: [
        { find: field("adapter-start"), en: "Start from the template, or load any existing adapter as a starting point." },
        { find: field("adapter-yaml"), en: "The adapter. Important: your own `id`, images **with a version tag**, at least one test. All fields: [adapter format](../../reference/adapter.md)." },
        { find: button("Check and save"), en: "Checks and saves it as a draft." },
      ],
    },
    {
      id: "svc-problems", url: "/#/apps/write",
      steps: async (page, t) => {
        const area = page.locator('[name="adapter-yaml"]');
        await area.waitFor();
        const text = await area.inputValue();
        await area.fill(text.replace(":1.27-alpine", ":latest").replace("exposure: lan", "exposure: public"));
        await button("Check and save")(page, t).click();
        await page.locator('[data-el="write-adapter/form/problems"]').scrollIntoViewIfNeeded();
      },
      title: { en: "12. Fix problems" },
      intro: { en: "Your own adapters follow the same safety rules as a model's drafts. Here `latest` and a public port were entered on purpose." },
      marks: [
        { find: css('[data-el="write-adapter/form/problems"]'), en: "All points at once, in plain words. Nothing is saved until none is left." },
      ],
    },
    {
      id: "svc-saved", url: "/#/apps/write",
      steps: async (page, t) => {
        await page.locator('[name="adapter-yaml"]').waitFor();
        await button("Check and save")(page, t).click();
        await page.locator('[data-el="write-adapter/form/saved"]').scrollIntoViewIfNeeded();
      },
      title: { en: "13. Saved: into the sandbox" },
      intro: { en: "Go on as in steps 8 to 10. When the checks pass in the sandbox, the adapter counts as **tested**, and an administrator can approve it in the catalog." },
      marks: [
        { find: css('[data-el="write-adapter/form/saved"]'), en: "The draft is saved and runs in sandboxes only." },
      ],
    },
    {
      id: "svc-running", url: "/#/apps/kuma",
      title: { en: "14. In operation" },
      intro: { en: "Once approved, install as above, but **for operation**. The application's page then has everything else: state, backups with restore tests, updates, commands, settings, moving and what happens when its host fails." },
      marks: [
        { find: css(".content .page-head"), en: "State and the main actions." },
        { find: css('.app-rule'), en: "[Backups](../../backups.md): when, how many, how often a restore is rehearsed." },
        { find: css('[data-testid="app-actions"] summary'), en: "Move to another host." },
      ],
    },
  ],
};
