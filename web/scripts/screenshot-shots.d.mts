import type { Page } from "@playwright/test";
/** [name, path, wait in ms, action on the page or null, whether the dark variant is taken too] */
export const shots: [string, string, number, ((page: Page) => Promise<void>) | null, boolean][];
