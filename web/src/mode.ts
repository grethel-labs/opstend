/** Built as the online demo (see web/scripts/online-demo.mjs). */
export const ONLINE_DEMO = import.meta.env.VITE_ONLINE_DEMO === "1";

/** A file from `public/`, wherever the app is served from. */
export const asset = (path: string) => `${import.meta.env.BASE_URL}${path}`;
