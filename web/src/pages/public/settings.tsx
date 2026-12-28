// Public access: whether there is an entry, what is published through it, and how to run one.
import { useState } from "react";
import { api, type Job } from "../../api";
import { Loading } from "../../components/Loading";
import { Pill } from "../../components/Pill";
import { useJobFlow } from "../../components/jobFlow";
import { Button, Choice, Field, Link, List, Section, type ActionResult } from "../../elements";
import { useCan, useData, useT } from "../../lib";
import { PublicEntryLine } from "./line";
import { PublishDialog } from "./publish";
import { Warning } from "./words";
import { words, type Entry, type EntryState, type PublicEntryRow, type Start } from "./types";

/** Every public entry of the fleet; shown on the network page and in the settings. */
export function PublicEntries({ manage }: { manage?: boolean }) {
  const t = useT();
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const [publishing, setPublishing] = useState(false);
  const { data: rows } = useData<PublicEntryRow[]>("/api/publications");
  const { data: state } = useData<EntryState>("/api/public-entry");
  if (!rows || !state) return <Loading />;
  return (
    <Section id="public/all" name={t("Public entries")} sub={t("What is reachable from outside under a host name, and who may open it.")} flush
      action={!manage ? <Link id="public/all/settings" name={t("Public access")} look="plain" small to="/settings?tab=entry" />
        : canAct && state.provider !== "none" && <Button id="public/all/publish" name={t("Publish")} small effect="look" data-testid="publish" onPress={() => setPublishing(true)} />}>
      {publishing && <PublishDialog managed={state.provider === "managed"} onClose={() => setPublishing(false)} start={flow.start} />}
      {state.provider === "none" && <div className="item small muted">{t("There is no public entry: nothing is published, and applications are reachable in the local network only.")}</div>}
      {(state.provider !== "none" || rows.length > 0) && (
        <List id="public/entries" name={t("Public entries")} items={rows} idOf={(p) => p.id} nameOf={(p) => p.hostname}
          empty={t("Nothing is published. Publish an application, a virtual machine, a host or an address here, or add a public entry on an application's page.")}>
          {(p) => <PublicEntryLine id={`public/entries/${p.id}`} row={p} external={state.provider === "external"} start={manage && canAct ? flow.start : undefined} />}
        </List>
      )}
      {flow.dialog}
    </Section>
  );
}

/** The slot "public access": nothing, Caddy run by OpsTend, or a reverse proxy of your own. */
export function PublicEntrySettings() {
  const t = useT();
  const isAdmin = useCan("admin");
  const canAct = useCan("operator");
  const flow = useJobFlow();
  const { data, error, reload } = useData<EntryState>("/api/public-entry");
  const [note, setNote] = useState<string | null>(null);
  if (error) return <div className="banner warn" role="alert">{error}</div>;
  if (!data) return <Loading />;
  const what = {
    none: t("Nothing is published"),
    managed: t("Caddy, run by OpsTend"),
    external: t("Your own reverse proxy"),
  }[data.provider];
  // Changing this goes over a job: the call returns after it has run, or says why not.
  async function external(enabled: boolean): Promise<ActionResult> {
    setNote(null);
    try {
      await api.put("/api/public-entry/external", { enabled });
      reload();
      return { ok: true, waits: "confirmation" };
    } catch (e) {
      const reason = String((e as Error).message);
      setNote(reason);
      return { ok: false, reason };
    }
  }
  const run = isAdmin && data.provider !== "external" && data.can_add && <RunEntry state={data} start={flow.start} />;
  return (
    <>
      <Section id="public/setting" name={t("Public access")} sub={t("How applications become reachable under a host name over HTTPS. The entry is the one place open to the outside; everything behind it stays sealed in.")}>
        <div className="stack">
          <b data-testid="entry-provider">{what}</b>
          <p className="small muted">{t("An entry is open to everyone, limited to address ranges, or asks people to sign in first at the service Users and sign-in. Without that service, the application asks for sign-in itself.")}</p>
          {data.provider === "none" && <p className="small">{t("An application with a port for the public is reachable in the local network only, until an entry exists.")}</p>}
          {data.provider === "external" && <p className="small">{t("OpsTend lists for each public entry the host name and where to send its requests, and counts those applications as reached from the internet. Certificates and routes are yours.")}</p>}
          {data.entries.length > 0 && (
            <List id="public/setting/entries" name={t("Public access")} items={data.entries} idOf={(e) => e.workload} nameOf={(e) => `${e.name} · ${e.host_name}`}
              stateOf={(e) => (e.state === "running" || e.state === "healthy" ? "ok" : undefined)}>
              {(e) => <EntryNode entry={e} isAdmin={isAdmin} start={flow.start} />}
            </List>
          )}
          {(data.lingering ?? []).map((l) => <Warning key={l.name} id={`public/setting/lingering/${l.name}`} name={t("May still be served")} testid="still-served" said={t("{name} is not published, but may still be served by {entries}. OpsTend keeps trying to take it away.", { name: l.name, entries: l.entries.join(", ") })} />)}
          {data.stale && data.provider === "managed" && <Warning id="public/setting/stale" name={t("Public access")} said={t("The entry does not serve what is stored yet. OpsTend brings it up to date by itself; you can also do it now.")} />}
          {note && <Warning id="public/setting/problem" name={t("That did not work")} said={note} alert />}
          <div className="row public-actions">
            {data.provider === "managed" && canAct && <Button id="public/setting/apply" name={t("Check and load the configuration again")} effect="change" call="POST /api/public-entry/apply" onPress={() => flow.start(() => api.post<Job>("/api/public-entry/apply"))} />}
            {data.provider === "none" && isAdmin && <Button id="public/setting/external" name={t("I run a reverse proxy myself")} effect="change" call="PUT /api/public-entry/external" onPress={() => external(true)} />}
            {data.provider === "external" && isAdmin && <Button id="public/setting/external" name={t("I no longer run a reverse proxy myself")} effect="change" call="PUT /api/public-entry/external" onPress={() => external(false)} />}
          </div>
        </div>
      </Section>
      {/* Without an entry, running one is what there is to do; with one, what is published comes first. */}
      {data.entries.length === 0 && run}
      <PublicEntries manage />
      {data.entries.length > 0 && run}
      {flow.dialog}
    </>
  );
}

/** One machine that runs the entry. */
function EntryNode({ entry: e, isAdmin, start }: { entry: Entry; isAdmin: boolean; start: Start }) {
  const t = useT();
  const id = `public/setting/entries/${e.workload}`;
  return (
    <div className="item stack small" data-testid={`entry-node-${e.host_name}`}>
      <div className="row between"><b><Link id={`${id}/application`} name={e.name} to={`/apps/${e.workload}`} /> · {e.host_name}</b><Pill state={e.state}>{t(e.state)}</Pill></div>
      <span className="muted public-name">{t("Certificates from {authority}", { authority: e.lets_encrypt ? "Let's Encrypt" : e.acme_directory })}{e.own_root ? ` · ${t("with its own root certificate")}` : ""}</span>
      <span className="muted">{t("Host names must point to {addresses}.", { addresses: e.public_addresses.length ? e.public_addresses.join(", ") : e.address })}</span>
      <span className="muted public-name" data-testid={`entry-image-${e.host_name}`}>
        Caddy {e.caddy_version} · {e.own_image ? t("your own image") : t("the image OpsTend provides")}
        {e.own_image && <> · <span className="mono">{e.image}</span></>}
      </span>
      {e.own_image && <span className="muted">{t("OpsTend offers no updates for an image of your own: a newer one is your choice.")}</span>}
      {e.never_loads && <Warning id={`${id}/never-loads`} name={t("This entry serves nothing")} testid="entry-never-loads" said={t("This entry runs as a Proxmox container, where it never loads its configuration. Move it to Podman: its certificates go with it.")} />}
      {isAdmin && (
        <div className="row public-actions">
          {e.never_loads && e.state !== "moving" && <Button id={`${id}/to-podman`} name={t("Move to Podman")} small effect="change" call="POST /api/workloads/{}/relocate" onPress={() => start(() => api.post<Job>(`/api/workloads/${e.workload}/relocate`, { runtime: "podman" }))} />}
          <EntryImage id={`${id}/image`} entry={e} start={start} />
          <Button id={`${id}/remove`} name={t("Remove this entry")} small look="danger" effect="change" call="DELETE /api/public-entry/{}" onPress={() => start(() => api.del<Job>(`/api/public-entry/${e.workload}`))} />
        </div>
      )}
    </div>
  );
}

const IMAGE_EXAMPLE = "registry.example.org/caddy@sha256:…";
const IMAGE_HELP = "Before anything changes, OpsTend checks on the entry's host that the image contains Caddy 2 and that Caddy in it accepts the configuration OpsTend writes. Updates of this image are yours.";

/** Run an entry from an image of your own, another one, or OpsTend's again. */
function EntryImage({ id, entry, start }: { id: string; entry: Entry; start: Start }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [image, setImage] = useState("");
  const use = (chosen: string) => start(() => api.put<Job>(`/api/public-entry/${entry.workload}/image`, { image: chosen }));
  if (!open) return <Button id={id} name={t("Change the image")} small effect="look" onPress={() => setOpen(true)} />;
  return (
    <form className="stack public-image" onSubmit={(e) => { e.preventDefault(); void use(image.trim()); }}>
      <Field id={`${id}/name`} name={t("Image, named by its digest")} mono field="entry-new-image" placeholder={IMAGE_EXAMPLE} value={image} onChange={setImage} required help={t(IMAGE_HELP)} />
      <div className="row public-actions">
        <Button id={`${id}/prepare`} name={t("Prepare")} look="primary" small effect="change" submit call="PUT /api/public-entry/{}/image" onPress={() => use(image.trim())} />
        {entry.own_image && <Button id={`${id}/provided`} name={t("Use the image OpsTend provides")} small effect="change" call="PUT /api/public-entry/{}/image" onPress={() => use("")} />}
        <Button id={`${id}/cancel`} name={t("Cancel")} small effect="look" onPress={() => setOpen(false)} />
      </div>
    </form>
  );
}

function RunEntry({ state, start }: { state: EntryState; start: Start }) {
  const t = useT();
  const id = "public/run";
  const second = state.entries.length > 0;
  const [host, setHost] = useState("");
  const [own, setOwn] = useState(false);
  const [directory, setDirectory] = useState("");
  const [root, setRoot] = useState("");
  const [email, setEmail] = useState("");
  const [addresses, setAddresses] = useState("");
  const [ownImage, setOwnImage] = useState(false);
  const [image, setImage] = useState("");
  const chosen = state.hosts.find((h) => h.id === (host || state.hosts[0]?.id));
  const body = () => ({
    host: chosen?.id,
    ...(!second && ownImage ? { image: image.trim() } : {}),
    ...(second ? {} : { acme_directory: own && directory ? directory.trim() : state.default_directory, acme_root: own ? root : "", acme_email: email.trim() }),
    public_addresses: words(addresses),
  });
  const run = () => start(() => api.post<Job>("/api/public-entry", body()));
  return (
    <Section id={id} name={second ? t("Run a second entry") : t("Run the public entry")}
      sub={second
        ? t("A second entry on another host serves the same names with certificates of the same authority, so one host may fail.")
        : t("OpsTend runs Caddy on a host you choose: it answers on ports 80 and 443 there, gets the certificates and sends each name to its application - one job you approve.")}>
      <form className="stack" onSubmit={(e) => { e.preventDefault(); void run(); }}>
        <Choice id={`${id}/host`} name={t("Entry host")} field="entry-host" value={chosen?.id ?? ""} onChange={setHost}
          help={t("At home: forward TCP ports 80 and 443 on your router to this host. A host with a public address elsewhere needs nothing more; it reaches your applications through OpsTend's VPN.")}
          options={state.hosts.map((h) => ({ value: h.id, name: `${h.name} (${h.address})` }))} />
        {!second && (
          <Choice id={`${id}/authority`} name={t("Who issues the certificates?")} look="list" field="entry-ca" value={own ? "other" : "le"} onChange={(v) => setOwn(v === "other")}
            options={[{ value: "le", name: "Let's Encrypt", help: t("Free certificates every browser trusts. The names must be reachable from the internet.") },
              { value: "other", name: t("Another authority that speaks ACME"), help: t("For example your own step-ca. Give the address of its ACME directory and, if devices do not know it, its root certificate.") }]} />
        )}
        {!second && own && (
          <>
            <Field id={`${id}/directory`} name={t("ACME directory")} mono field="entry-directory" placeholder="https://ca.example.org/acme/acme/directory" value={directory} onChange={setDirectory} required />
            <Field id={`${id}/root`} name={t("Root certificate (PEM)")} mono lines={4} field="entry-root" value={root} onChange={setRoot} />
          </>
        )}
        {!second && <Field id={`${id}/email`} name={t("Contact e-mail (optional)")} type="email" field="entry-email" value={email} onChange={setEmail} help={t("The authority writes to it before a certificate runs out.")} />}
        {!second && (
          <Choice id={`${id}/caddy`} name={t("Which Caddy runs?")} look="list" field="entry-image-choice" value={ownImage ? "own" : "provided"} onChange={(v) => setOwnImage(v === "own")}
            options={[{ value: "provided", name: t("The image OpsTend provides"), help: t("The official Caddy image. OpsTend keeps it up to date.") },
              { value: "own", name: t("An image of my own"), help: t("For example Caddy built with plugins, or a copy in your own registry.") }]} />
        )}
        {!second && ownImage && <Field id={`${id}/image`} name={t("Image, named by its digest")} mono field="entry-image" placeholder={IMAGE_EXAMPLE} value={image} onChange={setImage} required help={t(IMAGE_HELP)} />}
        <Field id={`${id}/addresses`} name={t("Public address of this entry (optional)")} mono field="entry-addresses" placeholder="203.0.113.7" value={addresses} onChange={setAddresses}
          help={t("The address the internet reaches this entry at, usually your router's. With it OpsTend can check that a host name points to the right place.")} />
        <div><Button id={`${id}/prepare`} name={t("Prepare")} look="primary" effect="change" submit call="POST /api/public-entry" disabled={!chosen && t("No free Linux host that OpsTend manages.")} onPress={run} /></div>
        {!state.hosts.length && <p className="small muted">{t("No free Linux host that OpsTend manages.")}</p>}
      </form>
    </Section>
  );
}
