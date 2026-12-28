// The calls that only ask or test and change nothing lasting (group `ask` of
// e2e/changing-calls.json): a person's press sends them at once, Zorec's opens a confirmation
// first (docs/design-element-system.md). The sentence says what is asked and where; a control
// that knows the host or the service says it itself (`asks`).
import { t } from "./words";

export const ASKING: Record<string, string> = {
  "POST /api/catalog/draft": t("OpsTend reads the repository to draft an adapter."),
  "POST /api/catalog/published/look": t("OpsTend asks the sources for new versions. Nothing is installed."),
  "POST /api/guests/{}/host-key": t("OpsTend asks this guest for its key."),
  "POST /api/hosts/{}/containers/check": t("OpsTend asks this server what it offers for containers."),
  "POST /api/hosts/{}/containers/suggest": t("OpsTend looks at this server's network and storages."),
  "POST /api/hosts/{}/read": t("OpsTend reads the hosts again."),
  "POST /api/images/{}/licenses": t("OpsTend reads the licenses in this image."),
  "POST /api/model-table/refresh": t("OpsTend asks the model repositories what is new."),
  "POST /api/network/sources/certificate": t("OpsTend asks this address for its certificate."),
  "POST /api/notifications/test": t("OpsTend sends a test message."),
  "POST /api/onboarding/fingerprint": t("OpsTend asks this host for its key."),
  "POST /api/onboarding/scan": t("OpsTend searches the network for hosts."),
  "POST /api/proxmox/firewall/{}/check": t("OpsTend checks who could still get in."),
  "POST /api/proxmox/preflight": t("OpsTend checks whether these hosts can form a cluster."),
  "POST /api/push/test": t("OpsTend sends a test message to this browser."),
  "POST /api/security/scan": t("OpsTend looks for vulnerabilities on your systems."),
  "POST /api/storage/locations/{}/check": t("OpsTend tries to reach the storage."),
  "POST /api/updates/check": t("OpsTend asks for new versions of OpsTend."),
  "POST /api/vulnerability-data/test": t("OpsTend asks the service for vulnerability data."),
  "POST /api/workloads/{}/check-updates": t("OpsTend asks for new versions of this application."),
  "POST /api/zorec/providers/test": t("OpsTend asks the model service."),
};
