import type { Host } from "../api";

/** Why a host's list of updates may be incomplete, in words. */
export function updateProblem(t: (text: string) => string, host: Host): string {
  if (host.update_problem === "tools") return t("A program for looking for updates is missing. On Arch Linux, install pacman-contrib and fakeroot.");
  if (host.update_problem === "refresh") return t("The package lists cannot be fetched. Check the network and the package sources of this machine.");
  if (host.update_problem === "list") return t("The package manager did not answer. Look at its log on this machine.");
  if (host.update_problem === "sandbox") return t("pacman's download sandbox does not work in this container. Add the line DisableSandbox to the [options] section of /etc/pacman.conf.");
  if (host.update_problem === "fetching") return t("The package lists are being fetched for the first time; the updates show once they are there.");
  return "";
}
