// Where a storage is and how to log in: the same fields wherever a storage is named (also
// while OpsTend is set up again from a copy).
import { Choice, Field, Text } from "../../elements";
import { useT } from "../../lib";
import { KINDS, Note, type Kind, type StorageSecrets, type Target } from "./common";

const VENDORS = ["nextcloud", "owncloud", "infinitescale", "sharepoint-ntlm", "rclone", "other"] as const;

export function StorageFields({ target, onTarget, secret, onSecret, unchanged = false, needCode = false, fixedKind = false }: {
  target: Target; onTarget: (target: Target) => void; secret: StorageSecrets; onSecret: (secret: StorageSecrets) => void; unchanged?: boolean; needCode?: boolean; fixedKind?: boolean;
}) {
  const t = useT();
  const field = (name: keyof Target, label: string, placeholder = "") => (
    <Field id={`storage/fields/${name}`} name={label} field={`storage-${name}`} placeholder={placeholder} inputMode={name === "port" ? "numeric" : undefined}
      value={String(target[name])} onChange={(v) => onTarget({ ...target, [name]: name === "port" ? Number(v) : v })} />
  );
  const hidden = (name: keyof StorageSecrets, label: string) => (
    <Field id={`storage/fields/${name}`} name={label} field={`storage-${name}`} type="password" autoComplete="off" placeholder={unchanged ? t("unchanged") : ""}
      value={secret[name]} onChange={(v) => onSecret({ ...secret, [name]: v })} />
  );
  const long = (name: "ssh_key" | "remote", label: string, placeholder: string) => (
    <Field id={`storage/fields/${name}`} name={label} field={`storage-${name}`} secret lines={5} mono placeholder={unchanged ? t("unchanged") : placeholder}
      value={secret[name]} onChange={(v) => onSecret({ ...secret, [name]: v })} />
  );
  const helper: Record<Kind, string> = {
    s3: t("Any S3 server: Amazon, Wasabi, MinIO, Backblaze and others."),
    sftp: t("A server you reach over SSH."),
    webdav: t("A WebDAV server, such as Nextcloud or ownCloud. Use an app password where the server offers one."),
    internxt: `${t("Needs an Internxt plan that allows rclone. If your account uses two-factor sign-in, OpsTend asks for a code once.")} ${t("Another way: Internxt's own WebDAV server, added from the catalog and then entered here as WebDAV. All copies then pass the machine that runs it, and its image puts the Internxt password on a command line inside its own container. This direct way stays the recommended one.")}`,
    rclone: t("Paste one remote as `rclone config show` prints it. Options that start programs or read files of the machine are refused."),
    rest: t("Safest with --append-only on the server: then nobody who takes over a machine can delete older copies."),
  };
  const vendorNames = { nextcloud: "Nextcloud", owncloud: "ownCloud", infinitescale: "ownCloud Infinite Scale", "sharepoint-ntlm": "SharePoint (NTLM)", rclone: "rclone serve webdav", other: t("Other") };
  return (
    <>
      {fixedKind
        ? <Text id="storage/fields/kind-fixed" name={t("Kind of storage")} value={KINDS.find(([k]) => k === target.kind)?.[1]}><b>{KINDS.find(([k]) => k === target.kind)?.[1]}</b></Text>
        : <Choice id="storage/fields/kind" name={t("Kind of storage")} look="chips" options={KINDS.map(([value, name]) => ({ value, name }))} value={target.kind} onChange={(k) => onTarget({ ...target, kind: k as Kind })} />}
      <Text id="storage/fields/about" name={t("About this kind")} value={helper[target.kind]} quiet>{helper[target.kind]}</Text>
      {target.kind === "s3" && (
        <>
          {field("endpoint", t("Server address"), "https://s3.example.com")}
          {field("bucket", t("Bucket"))}
          {field("prefix", t("Folder"))}
          {field("region", t("Region (only if your provider asks for one)"))}
          {hidden("access_key", t("Access key"))}
          {hidden("secret_key", t("Secret key"))}
        </>
      )}
      {target.kind === "sftp" && (
        <>
          {field("host", t("Server"))}
          {field("port", t("Port"))}
          {field("user", t("User name"))}
          {field("path", t("Folder"), "/srv/opstend")}
          {field("host_key", t("The server's host key"), "ssh-ed25519 AAAA…")}
          <Text id="storage/fields/host-key-where" name={t("Where to find the host key")} quiet>{t("On the server, `cat /etc/ssh/ssh_host_ed25519_key.pub` shows it. OpsTend connects only to a server with exactly this key.")}</Text>
          {long("ssh_key", t("Private SSH key"), "-----BEGIN OPENSSH PRIVATE KEY-----")}
        </>
      )}
      {target.kind === "webdav" && (
        <>
          {field("url", t("Server address"), "https://cloud.example.com/remote.php/dav/files/me")}
          {target.url.trim().toLowerCase().startsWith("http://") && <Note id="storage/fields/readable">{t("Without https the password travels readable.")}</Note>}
          <Choice id="storage/fields/vendor" name={t("Kind of server")} field="storage-vendor" value={target.vendor} onChange={(vendor) => onTarget({ ...target, vendor })}
            options={VENDORS.map((value) => ({ value, name: vendorNames[value] }))} />
          {field("user", t("User name"))}
          {field("path", t("Folder"), "opstend")}
          {hidden("login", t("Password"))}
        </>
      )}
      {target.kind === "internxt" && (
        <>
          {field("email", t("Internxt account (e-mail address)"))}
          {field("path", t("Folder"), "opstend")}
          {hidden("login", t("Password"))}
          {needCode && <Field id="storage/fields/code" name={t("Two-factor code")} field="storage-code" inputMode="numeric" autoComplete="one-time-code" secret value={secret.code} onChange={(code) => onSecret({ ...secret, code })} />}
        </>
      )}
      {target.kind === "rclone" && (
        <>
          {field("path", t("Folder"), "opstend")}
          {long("remote", t("The remote"), "[mine]\ntype = …")}
        </>
      )}
      {target.kind === "rest" && (
        <>
          {field("url", t("Server address"), "https://nas.example.com:8000")}
          {field("path", t("Folder"), "opstend")}
          {field("user", t("User name"))}
          {hidden("login", t("Password"))}
          <Field id="storage/fields/cacert" name={t("Certificate of the server (PEM, only if it is not from a known authority)")} field="storage-cacert" lines={5} mono
            placeholder="-----BEGIN CERTIFICATE-----" value={target.cacert} onChange={(cacert) => onTarget({ ...target, cacert })} />
        </>
      )}
    </>
  );
}
