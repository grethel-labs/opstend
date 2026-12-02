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
    await page.locator(`[aria-current="step"]`).filter({ hasText: new RegExp(`^${i + 2}\\. `) }).waitFor();
  }
}

const ADAPTER_FACTS = ".content .card table";

export const services = {
  title: { de: "Einen eigenen Dienst erstellen", en: "Add your own service" },
  lead: {
    de: `Damit OpsTend eine Software betreiben kann, braucht sie einen **Adapter**: eine kleine Beschreibung mit Containern, Einstellungen, Passwörtern, Daten, Netzwerkzugriff und Prüfungen. Aus dem Adapter ergibt sich alles Weitere: Installieren, Überwachen, Sichern, Aktualisieren, Steuern.

| Weg | Wann | Was du brauchst |
| --- | --- | --- |
| **Aus dem Katalog** | Die Software ist schon dabei | nichts weiter |
| **A: Mit KI bauen** | Es gibt ein GitHub-Repository oder eine Installationsanleitung | ein [KI-Modell](settings.md#zorec-und-ki) (lokal oder extern) |
| **B: Selbst schreiben** | Du willst alles selbst festlegen oder hast keine KI | etwas YAML; eine Vorlage ist dabei |

Beide Wege enden gleich: **Entwurf → Sandbox → Prüfungen bestanden → Freigabe durch einen Administrator → Betrieb.** Vor der Freigabe läuft ein Entwurf nur in abgeschotteten Sandboxen ohne Internet und ohne echte Daten.

!!! note "Zum Ausprobieren"
    Alle Bilder stammen aus der Demo. Dort schreibt ein festes Beispiel-„Modell“ den Adapter und die Sandbox ist nachgestellt. In deinem OpsTend laufen dieselben Schritte mit deinem Modell auf deinen Hosts.`,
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
    de: `## Wenn etwas nicht klappt

| Was du siehst | Was es heißt | Was du tun kannst |
| --- | --- | --- |
| „Braucht deine Entscheidung“ mit Image-Namen | Der Entwurf nutzt ein Image, das das Projekt nirgends nennt | Das Image nachschlagen. Stimmt es, als Administrator erlauben; sonst einen Hinweis geben |
| Versuche scheitern an derselben Prüfung | Das Modell versteht die Software falsch | Einen Hinweis geben, z. B. „Die Oberfläche lauscht auf Port 9000“ |
| Ein Passwort, mit dem du dich anmelden willst, steht unter „erzeugt, nie angezeigt“ | OpsTend würde es erfinden | **Nicht freigeben.** Hinweis: „Das Admin-Passwort soll der Nutzer wählen“ |
| Prüfungen grün, aber die App ist unbrauchbar | Prüfungen zeigen nur, dass sie antwortet | In der Sandbox anmelden und ausprobieren, bevor du freigibst |
| Container startet nicht | oft: braucht Schreibrechte (\`read_only: false\`) oder eine Variable | Die letzten Log-Zeilen im Versuch ansehen |

Alle Regeln und alle Felder: [Adapter-Format](../../reference/adapter.md). Hintergründe und Grenzen: [Adapter mit KI](../../adapters.md).`,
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
      title: { de: "1. Wo du anfängst", en: "1. Where you start" },
      intro: { de: "**Anwendungen** zeigt, was läuft. Von hier führen alle Wege weiter.", en: "**Applications** shows what runs. Every way starts here." },
      marks: [
        { find: link("Install an application"), de: "Aus dem Katalog: fertige Adapter. Ist deine Software dabei, bist du hier fertig und springst zu [Schritt 8](#8-installieren-einstellungen).", en: "From the catalog: ready adapters. If your software is there, skip to [step 8](#8-install-settings)." },
        { find: link("Add any software"), de: "**Beliebige Software hinzufügen:** der Start für beide eigenen Wege.", en: "**Add any software:** where both ways of your own start." },
      ],
    },
    {
      id: "svc-add", url: "/#/apps/new",
      steps: async (page, t) => button("Load example")(page, t).click(),
      title: { de: "2. Weg A: Quelle angeben", en: "2. Way A: give the source" },
      intro: { de: "Das Modell liest die Compose- und Container-Dateien, die README und die Installationsseiten des Repositorys, alle aus demselben Stand.", en: "The model reads the repository's compose and container files, README and installation pages, all from the same revision." },
      marks: [
        { find: field("repo"), de: "Die Adresse des GitHub-Repositorys. Nur Software hinzufügen, deren Repository du vertraust.", en: "The GitHub repository. Only add software whose repository you trust." },
        { find: css(".content details summary"), de: "Kein Repository? Hier die Installationsanleitung einfügen (z. B. ein `docker run`) und einen Namen angeben.", en: "No repository? Paste the installation instructions here (for example a `docker run`) and give a name." },
        { find: css(".content form p.small"), de: "Welches Modell schreibt und wohin die Daten gehen: lokal bleibt alles bei dir, sonst gehen Projektdateien und Sandbox-Logs zum Anbieter.", en: "Which model writes and where data goes: a local one keeps everything at home; otherwise project files and sandbox logs go to the provider." },
        { find: button("Build the adapter with AI"), de: "Erstellt zuerst nur einen Auftrag. Noch passiert nichts.", en: "Creates a job first. Nothing happens yet." },
        { find: css('[data-zorec="write-adapter"]'), de: "Weg B: selbst schreiben ([Schritt 11](#11-weg-b-selbst-schreiben)).", en: "Way B: write it yourself ([step 11](#11-way-b-write-it-yourself))." },
      ],
    },
    {
      id: "svc-approve", url: "/#/apps/new",
      steps: async (page, t) => {
        await button("Load example")(page, t).click();
        await button("Build the adapter with AI")(page, t).click();
        await button("Approve and run")(page, t).waitFor();
      },
      title: { de: "3. Auftrag prüfen und freigeben", en: "3. Check and approve the job" },
      intro: { de: "Wie jede Änderung ist auch ein Bau ein Auftrag mit Vorschau.", en: "Like every change, a build is a job with a preview." },
      marks: [
        { find: css("dialog[open]"), de: "Was passieren wird: lesen, schreiben lassen, in der Sandbox probieren, verbessern, Sandbox entfernen.", en: "What will happen: read, let the model write, try in the sandbox, improve, remove the sandbox." },
        { find: button("Approve and run"), de: "Freigeben startet den Bau. Er dauert mit lokalen Modellen einige Minuten.", en: "Approving starts the build. With local models it takes a few minutes." },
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
      title: { de: "4. Versuche verfolgen", en: "4. Follow the attempts" },
      intro: { de: "Jeder Entwurf wird geprüft und in der Sandbox gestartet. Was nicht klappt, geht mit Prüfergebnissen und Logs zurück an das Modell. Hier scheiterte der erste Versuch und der zweite bestand.", en: "Every draft is checked and started in the sandbox. What fails goes back to the model with check results and logs. Here the first attempt failed and the second passed." },
      marks: [
        { find: (page, t) => page.locator("details.item", { hasText: t("Attempt {number}").replace("{number}", "2") }).locator("> summary"), de: "Der zweite Versuch hat bestanden. Das Modell sagt, was es geändert hat.", en: "The second attempt passed. The model says what it changed." },
        { find: (page, t) => page.locator("details.item", { hasText: t("Attempt {number}").replace("{number}", "1") }), de: "Der erste: welche Prüfung scheiterte, welche Container abstürzten, die letzten Log-Zeilen und der Entwurf selbst. Geheimnisse sind aus den Logs entfernt.", en: "The first: which check failed, which containers crashed, the last log lines and the draft itself. Secrets are removed from the logs." },
      ],
    },
    {
      id: "svc-review", url: "/#/apps/new", steps: buildExample,
      title: { de: "5. Vor der Freigabe prüfen", en: "5. Check before you approve" },
      intro: { de: "Ein bestandener Adapter ist erst **getestet**. Lies in Ruhe, was er bekäme.", en: "A passed adapter is only **tested**. Read calmly what it would get." },
      marks: [
        { find: css(ADAPTER_FACTS), de: "Images, offene Ports, Internet, Geräte, zu sichernde Daten, abgefragte und erzeugte Passwörter, Ressourcen, Prüfungen und spätere Befehle.", en: "Images, open ports, internet, devices, data to keep, passwords asked for and made up, resources, checks and later commands." },
        { find: link("Try it in a sandbox"), de: "Selbst ausprobieren, bevor du freigibst: anmelden, die wichtigsten Funktionen testen.", en: "Try it yourself first: sign in, test what matters." },
        { find: button("Approve the adapter"), de: "Nur Administratoren. Erst danach lässt sich die Software für den Betrieb installieren.", en: "Administrators only. Only then can the software be installed for operation." },
      ],
    },
    {
      id: "svc-hint", url: "/#/apps/new",
      steps: async (page, t) => {
        await buildExample(page, t);
        const hint = page.locator('input[name="hint"]');
        await hint.fill("Das Admin-Passwort soll der Nutzer wählen");
        // The button below the field must be in the picture too.
        await hint.evaluate((el) => el.scrollIntoView({ block: "center" }));
      },
      title: { de: "6. Nachbessern mit einem Hinweis", en: "6. Correct it with a hint" },
      intro: { de: "Bestandene Prüfungen heißen nur, dass die Software antwortet. Stimmt etwas nicht, sag es dem Modell, auch nach dem Bestehen. Es schreibt einen neuen Entwurf, der wieder geprüft wird; der alte lässt sich dann nicht mehr freigeben.", en: "Passing checks only means the software answers. If something is wrong, tell the model, even after it passed. It writes a new draft, which is tested again; the old one can no longer be approved." },
      marks: [
        { find: field("hint"), de: "Was anders sein soll, in einem Satz. Auch bei einem gescheiterten Bau hilft das.", en: "What should be different, in a sentence. It helps a failed build too." },
        { find: button("Write a different draft"), de: "Erstellt wieder einen Auftrag zur Freigabe.", en: "Creates another job to approve." },
      ],
    },
    {
      id: "svc-catalog", url: "/#/apps?tab=catalog",
      title: { de: "7. Im Katalog", en: "7. In the catalog" },
      intro: { de: "Freigegebene und eingebaute Adapter stehen im Katalog. Entwürfe sind markiert und lassen sich nur in einer Sandbox ausprobieren.", en: "Approved and built-in adapters are in the catalog. Drafts are marked and can only be tried in a sandbox." },
      marks: [
        { find: css(".app-card"), de: "Eine Karte je Software: Kategorie, Version, Netzwerkzugriff und benötigte Geräte.", en: "One card per software: category, version, network access and devices." },
        { find: (page) => page.locator(".app-card").first().getByRole("link").first(), de: "**Installieren** öffnet den Assistenten.", en: "**Install** opens the wizard." },
      ],
    },
    {
      id: "svc-wizard", url: "/#/apps/new",
      steps: async (page, t) => { await buildExample(page, t); await wizard(page, t, 0); },
      title: { de: "8. Installieren: Einstellungen", en: "8. Install: settings" },
      intro: { de: "Der Assistent hat fünf Schritte: Einstellungen, Ressourcen und Geräte, Netzwerk, Wo und wie, Prüfen. Die Felder kommen aus dem Adapter.", en: "The wizard has five steps: settings, resources and devices, network, where and how, check. The fields come from the adapter." },
      marks: [
        { find: css(".steps-bar"), de: "Wo du bist.", en: "Where you are." },
        { find: field("app-name"), de: "Der Name, wie er in der App erscheint.", en: "The name shown in the app." },
        { find: field("app-id"), de: "Kurzname für Container und Netz, muss frei sein.", en: "Short name for containers and network; must be free." },
        { find: button("Next"), de: "Weiter. Passwörter, die OpsTend erzeugen darf, kannst du leer lassen.", en: "Next. Passwords OpsTend may make up can stay empty." },
      ],
    },
    {
      id: "svc-where", url: "/#/apps/new",
      steps: async (page, t) => { await buildExample(page, t); await wizard(page, t, 3); await page.locator('input[name="host"]').first().waitFor(); },
      title: { de: "9. Wo und wie", en: "9. Where and how" },
      intro: { de: "Vorher lassen sich Grenzen für CPU und Speicher, Geräte und der Netzwerkzugriff anpassen. Dann wählst du Betriebsart und Host.", en: "Before this you can adjust CPU and memory limits, devices and network access. Then choose how and where it runs." },
      marks: [
        { find: css('label.choice:has(input[name="env"])'), de: "**Sandbox:** kein Internet, keine echten Daten, nach einigen Stunden automatisch weg.", en: "**Sandbox:** no internet, no real data, removed by itself after a few hours." },
        { find: (page) => page.locator('label.choice:has(input[name="env"])').nth(1), de: "**Für den Betrieb:** erst möglich, wenn der Adapter freigegeben ist.", en: "**For operation:** only once the adapter is approved." },
        { find: (page) => page.locator('label.item:has(input[name="host"])').first(), de: "Hosts nach freien Ressourcen und Geräten sortiert; ungeeignete nennen den Grund.", en: "Hosts ranked by free resources and devices; unsuitable ones say why." },
      ],
    },
    {
      id: "svc-check", url: "/#/apps/new",
      steps: async (page, t) => { await buildExample(page, t); await wizard(page, t, 4); await page.waitForTimeout(3000); },
      title: { de: "10. Prüfen und starten", en: "10. Check and start" },
      intro: { de: "Zuletzt siehst du die Abschottung als Bild und jeden Schritt, den OpsTend ausführen wird. Danach folgt wie immer die Freigabe.", en: "Last you see the isolation as a picture and every step OpsTend will take. Then, as always, you approve." },
      marks: [
        { find: css(".content .grid.split .card"), de: "Wer die Anwendung erreicht und wohin sie darf.", en: "Who reaches the application and where it may go." },
        { find: css(".content ol.steps"), de: "Die Schritte des Auftrags.", en: "The steps of the job." },
        { find: button("Start the sandbox"), de: "Erstellt den Auftrag zur Freigabe.", en: "Creates the job to approve." },
      ],
    },
    {
      id: "svc-write", url: "/#/apps/write",
      steps: async (page) => page.locator('[name="adapter-yaml"]').waitFor(),
      title: { de: "11. Weg B: selbst schreiben", en: "11. Way B: write it yourself" },
      intro: { de: "**Beliebige Software hinzufügen → Adapter selbst schreiben.** Die Vorlage ist vollständig, kommentiert und besteht alle Prüfungen.", en: "**Add any software → Write the adapter yourself.** The template is complete, commented and passes every check." },
      marks: [
        { find: field("adapter-start"), de: "Von der Vorlage ausgehen oder einen vorhandenen Adapter als Ausgangspunkt laden.", en: "Start from the template, or load any existing adapter as a starting point." },
        { find: field("adapter-yaml"), de: "Der Adapter. Wichtig: eine eigene `id`, Images **mit Versions-Tag**, mindestens eine Prüfung. Alle Felder: [Adapter-Format](../../reference/adapter.md).", en: "The adapter. Important: your own `id`, images **with a version tag**, at least one test. All fields: [adapter format](../../reference/adapter.md)." },
        { find: button("Check and save"), de: "Prüft und speichert als Entwurf.", en: "Checks and saves it as a draft." },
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
        await page.locator('[data-zorec="adapter-problems"]').scrollIntoViewIfNeeded();
      },
      title: { de: "12. Fehler beheben", en: "12. Fix problems" },
      intro: { de: "Für selbst geschriebene Adapter gelten dieselben Sicherheitsregeln wie für KI-Entwürfe. Hier wurden absichtlich `latest` und ein öffentlicher Port eingetragen.", en: "Your own adapters follow the same safety rules as a model's drafts. Here `latest` and a public port were entered on purpose." },
      marks: [
        { find: css('[data-zorec="adapter-problems"]'), de: "Alle Punkte auf einmal, in klaren Worten. Gespeichert wird erst, wenn keiner mehr da ist.", en: "All points at once, in plain words. Nothing is saved until none is left." },
      ],
    },
    {
      id: "svc-saved", url: "/#/apps/write",
      steps: async (page, t) => {
        await page.locator('[name="adapter-yaml"]').waitFor();
        await button("Check and save")(page, t).click();
        await page.locator('[data-zorec="adapter-saved"]').scrollIntoViewIfNeeded();
      },
      title: { de: "13. Gespeichert: ab in die Sandbox", en: "13. Saved: into the sandbox" },
      intro: { de: "Weiter geht es wie in den Schritten 8 bis 10. Bestehen die Prüfungen in der Sandbox, gilt der Adapter als **getestet**, und ein Administrator kann ihn im Katalog freigeben.", en: "Go on as in steps 8 to 10. When the checks pass in the sandbox, the adapter counts as **tested**, and an administrator can approve it in the catalog." },
      marks: [
        { find: css('[data-zorec="adapter-saved"]'), de: "Der Entwurf ist gespeichert und läuft nur in Sandboxen.", en: "The draft is saved and runs in sandboxes only." },
      ],
    },
    {
      id: "svc-running", url: "/#/apps/kuma",
      title: { de: "14. Im Betrieb", en: "14. In operation" },
      intro: { de: "Nach der Freigabe installierst du wie oben, aber **für den Betrieb**. Auf der Seite der Anwendung steht dann alles Weitere: Zustand, Backups mit Wiederherstellungstest, Updates, Befehle, Einstellungen, Umzug und was bei einem Host-Ausfall passiert.", en: "Once approved, install as above, but **for operation**. The application's page then has everything else: state, backups with restore tests, updates, commands, settings, moving and what happens when its host fails." },
      marks: [
        { find: css(".content .page-head"), de: "Zustand und die wichtigsten Aktionen.", en: "State and the main actions." },
        { find: css('[data-zorec="backup-policy"]'), de: "[Backups](../../backups.md): wann, wie viele, wie oft eine Wiederherstellung geprobt wird.", en: "[Backups](../../backups.md): when, how many, how often a restore is rehearsed." },
        { find: css('[data-zorec="move"]'), de: "Auf einen anderen Host umziehen.", en: "Move to another host." },
      ],
    },
  ],
};
