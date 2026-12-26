// One certificate authority for the web app of every computer: turn it on, and trust it once.
import { useState } from "react";
import { api, type Job } from "../api";
import { Button, Choice, Section, State, Switch, Text, Waits } from "../elements";
import { useData, useT } from "../lib";
import { Copy } from "./Copy";
import { useJobFlow } from "./jobFlow";

type Overview = {
  authority: { pem: string; fingerprint: string; until: string; permitted: string[]; scope: string } | null;
  using: string[];
  nodes: string[];
  permitted: string[];
  uncovered: string[];
  expiring: boolean;
  confirm: string[];
  behind: string[];
  left: { node: string; why: "old" | "own" | "none" }[];
};

export function WebAuthority() {
  const t = useT();
  const [scope, setScope] = useState("fleet");
  const [extra, setExtra] = useState<string[]>([]);
  const { data, waiting: unanswered } = useData<Overview>(`/api/web-certificate/authority?scope=${scope}`, [scope]);
  const flow = useJobFlow();
  // Where no computer serves a certificate of its own (the demo), there is nothing to do here.
  if (!data || (!data.authority && !data.nodes.length && !data.left.some((n) => n.why !== "none"))) return <Waits on={unanswered} />;
  const { authority } = data;
  const why = {
    old: t("runs an older OpsTend; update it first"),
    own: t("uses a certificate of its own"),
    none: t("has not said yet what certificate it serves"),
  };
  const scopes = {
    fleet: t("It may vouch for the networks and names your computers use now. A new computer in the same network needs no new confirmation."),
    private: t("It may vouch for every private network. That is convenient when you grow, but whoever steals its key can pose as any device in any private network you are in."),
    exact: t("It may vouch for your computers as they are now. Every new computer or address needs a new authority, which everybody has to trust again."),
  };
  const prepare = (replace: boolean) => flow.start(() => api.post<Job>("/api/web-certificate/authority", { scope: authority?.scope ?? scope, extra, replace }));
  const save = () => {
    if (!authority) return;
    Object.assign(document.createElement("a"), { download: "opstend-authority.crt", href: `data:application/x-pem-file;charset=utf-8,${encodeURIComponent(authority.pem)}` }).click();
  };
  // A short name of letters only could be the ending of web addresses: only a person says yes.
  const switches = (names: string[]) => names.map((name) => (
    <div key={name}>
      <Switch id={`api/web-certificate/name/${name}`} name={t("Also vouch for {name}", { name })} on={extra.includes(name)}
        onChange={(on) => setExtra(on ? [...extra, name] : extra.filter((x) => x !== name))} />
      <p className="muted">{t("A short name of letters only: the authority could then also vouch for every web address ending in .{name}, if such addresses exist. Without it, open OpsTend by another of its names or its address.", { name })}</p>
    </div>
  ));
  // Only such a name can be asked for; the others stay out, whatever a person says.
  const short = (name: string) => /^[a-z]+$/i.test(name);
  const waiting = data.nodes.filter((n) => !data.using.includes(n));
  return (
    <Section id="api/web-certificate" name={t("Certificate of the web app")} sub={t("Browsers and programs can trust one certificate authority of OpsTend once, instead of the certificate of every computer again and again.")}>
      <div className="stack small" data-testid="web-authority">
        {authority && data.expiring && <div className="banner warn" data-testid="web-authority-ending">
          <div>
            <p>{t("The authority ends on {date}. From then on browsers refuse the certificates of your computers. Make a new one in time; every device then has to trust it once.", { date: authority.until })}</p>
            <Button id="api/web-certificate/renew-authority" name={t("Replace the authority")} small effect="change" by="person" call="POST /api/web-certificate/authority" onPress={() => prepare(true)} />
          </div>
        </div>}
        {authority && data.confirm.length > 0 && <div className="banner warn" data-testid="web-authority-moved">
          <div>
            <p>{t("These computers have a new address that their certificate does not name, and it is not renewed until you confirm it: {nodes}", { nodes: data.confirm.join(", ") })}</p>
            <Button id="api/web-certificate/confirm" name={t("Confirm the new address")} small effect="change" by="person" call="POST /api/web-certificate/authority" onPress={() => prepare(false)} />
          </div>
        </div>}
        {authority && data.behind.length > 0 && <div className="banner warn" data-testid="web-authority-behind">
          <div>
            <p>{t("Not switched yet: these computers still have a certificate of the earlier authority: {nodes}", { nodes: data.behind.join(", ") })}</p>
            <Button id="api/web-certificate/switch" name={t("Switch them now")} small effect="change" by="person" call="POST /api/web-certificate/authority" onPress={() => prepare(false)} />
          </div>
        </div>}
        {authority && <>
          <p><State tone="ok">{t("Authority in use")}</State> {t("Valid until {date}.", { date: authority.until })} {data.using.join(", ")}</p>
          <div className="settings-more"><Button id="api/web-certificate/download" name={t("Download the authority's certificate")} effect="look" look="primary" onPress={save} /></div>
          <p>{t("Fingerprint")}: <span className="mono" style={{ wordBreak: "break-all" }}>{authority.fingerprint}</span></p>
          <p>{t("Before you trust it, compare the fingerprint with what this command shows on a computer that runs OpsTend:")}</p>
          <Copy value="sudo opstend web-certificate" label={t("Command")} />
          <p className="muted">{t("Its line \"authority\" is the one to compare.")}</p>
          <p>{t("Then add the downloaded file once:")}</p>
          <ul>
            <li>Windows: {t("open the file, choose Install certificate, then the store Trusted Root Certification Authorities.")}</li>
            <li>Firefox: {t("Settings, Privacy and security, View certificates, Authorities, Import; tick that it may identify websites.")}</li>
            <li>Linux: {t("on Debian and Ubuntu, copy it to /usr/local/share/ca-certificates/ and run sudo update-ca-certificates. Chrome on Linux has its own list under its certificate settings.")}</li>
            <li>macOS: {t("open the file in Keychain Access and set it to Always Trust.")}</li>
            <li>iPhone, iPad: {t("open the file, install the profile in Settings, then turn on full trust under General, About, Certificate Trust Settings.")}</li>
            <li>Android: {t("Settings, Security, install a certificate, CA certificate.")}</li>
          </ul>
          <p className="muted">{t("Not tried yet on macOS, iPhone, iPad and Android: whether they keep the authority to its limits.")}</p>
          <p className="muted">{t("It may vouch for: {names}", { names: authority.permitted.join(", ") })}</p>
        </>}
        {(!authority || waiting.length > 0) && <>
          {!authority && <Choice id="api/web-certificate/scope" name={t("What the authority may vouch for")} value={scope} onChange={setScope}
            options={[{ value: "fleet", name: t("What my computers use") }, { value: "private", name: t("All private networks") }, { value: "exact", name: t("Only these computers") }]} />}
          {!authority && <Text id="api/web-certificate/scope-what" name={t("What the authority may vouch for")} value={scopes[scope as keyof typeof scopes]}><p className="muted">{scopes[scope as keyof typeof scopes]}</p></Text>}
          {!authority && <p className="muted">{t("It may vouch for: {names}", { names: data.permitted.join(", ") })}</p>}
          {!authority && <p className="muted">{t("If more computers will join later: choose all private networks, or give them names ending in .internal. A new computer's short name is never covered without a new authority.")}</p>}
          {!authority && switches(data.uncovered.filter(short))}
          {!authority && data.uncovered.some((name) => !short(name)) && <p className="muted">{t("These names stay outside the authority; open OpsTend there by another name or address: {names}", { names: data.uncovered.filter((name) => !short(name)).join(", ") })}</p>}
          <p>{t("Turning it on changes the certificate of these computers: {nodes}. Browsers warn once more, and programs such as AI clients stop connecting until they are given the authority's certificate.", { nodes: waiting.join(", ") })}</p>
          <div className="settings-more">
            <Button id="api/web-certificate/turn-on" name={t("One certificate authority for all computers")} look={authority ? "plain" : "primary"} effect="change" by="person" call="POST /api/web-certificate/authority" disabled={!data.nodes.length && t("No computer can take such a certificate.")} onPress={() => prepare(false)} />
          </div>
        </>}
        {data.left.map((n) => <p className="muted" key={n.node}>{n.node}: {why[n.why]}</p>)}
        {authority && data.uncovered.length > 0 && <div className="banner warn" data-testid="web-authority-uncovered">
          <div>
            <p>{t("The authority does not cover these names, so browsers warn there: {names}. Open OpsTend by another name or the address, or make a new authority that covers them. Every device then has to trust the new one once.", { names: data.uncovered.join(", ") })}</p>
            {switches(data.uncovered.filter(short))}
            <Button id="api/web-certificate/cover" name={t("Make a new authority that covers them")} small effect="change" by="person" call="POST /api/web-certificate/authority" onPress={() => prepare(true)} />
          </div>
        </div>}
        {authority && <>
          <p className="muted">{t("To go back to the certificate a computer had before, run this on it:")}</p>
          <Copy value="sudo opstend web-certificate --own && sudo systemctl restart opstend" label={t("Command")} />
        </>}
        {authority && <>
          <p className="muted">{t("If the authority's key was lost or may have been taken, make a new one. Everybody trusts the new one again and removes the old one by hand.")}</p>
          <div className="settings-more"><Button id="api/web-certificate/replace" name={t("Replace the authority")} look="danger" small effect="change" by="person" call="POST /api/web-certificate/authority" onPress={() => prepare(true)} /></div>
        </>}
        {flow.dialog}
      </div>
    </Section>
  );
}
