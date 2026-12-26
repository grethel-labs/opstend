// How far OpsTend lags behind its own releases, in one sentence without alarm; nothing
// once it is current. A source that cannot be asked is said, never read as current.
import { Link, Text } from "../elements";
import { useT, useTn } from "../lib";

export type Lag = { behind: boolean; releases: number | null; days: number | null; unknown: boolean; too_old: string[]; lost: string[] };

export function useLagSentence(lag: Lag | null | undefined): string {
  const t = useT();
  const tn = useTn();
  if (!lag) return "";
  const said: string[] = [];
  if (lag.behind && lag.releases) {
    const releases = tn("{count} release", "{count} releases", lag.releases);
    said.push(lag.days
      ? t("OpsTend is {releases} behind ({days}).", { releases, days: tn("{count} day", "{count} days", lag.days) })
      : t("OpsTend is {releases} behind (less than a day).", { releases }));
  } else if (lag.behind) said.push(t("A newer release of OpsTend is out."));
  if (lag.unknown) said.push(t("OpsTend could not look whether a newer release exists."));
  if (lag.behind && lag.too_old.length) said.push(t("{names} must be updated once with the installer.", { names: lag.too_old.join(", ") }));
  if (lag.lost.length) said.push(t("After going back to an earlier version, this is no longer kept:"), ...lag.lost);
  return said.join(" ");
}

export function OwnLag({ lag }: { lag: Lag | null | undefined }) {
  const t = useT();
  const said = useLagSentence(lag);
  if (!said) return null;
  return (
    <Text id="ops/own-update" name={t("Releases of OpsTend")} value={said}>
      <div className="banner" role="status"><span>{said}</span><Link id="ops/own-update/open" name={t("Updates")} to="/updates" look="plain" small /></div>
    </Text>
  );
}
