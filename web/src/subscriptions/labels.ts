import { useT } from "../lib";

/** Names of the categories and fields of the services list, by their ids. */
export function useCategoryLabel() {
  const t = useT();
  const names: Record<string, string> = {
    video: t("Video"), anime: t("Anime"), music: t("Music"), "audiobooks-podcasts": t("Audiobooks and podcasts"),
    "books-reading": t("Books and reading"), sport: t("Sport"), "live-tv": t("Live TV"), games: t("Games"),
    accounts: t("Accounts for several services"), "media-data": t("Media data and APIs"), other: t("Other"),
  };
  return (id: string) => names[id] ?? id;
}

export function useFieldLabel() {
  const t = useT();
  const names: Record<string, string> = {
    username: t("User name"), password: t("Password"), api_key: t("API key"), client_id: t("Client ID"),
    client_secret: t("Client secret"), token: t("Token"), totp: t("Key for one-time codes (TOTP)"), profile: t("Profile"),
  };
  return (id: string) => names[id] ?? id;
}
