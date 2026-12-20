// Where the shop page lives. It sits under /apps/shop until the release that also carries the
// inference adapters with a `program` block; then PREFIX becomes "" and /apps is the shop.
export const PREFIX = "/apps/shop";

/** An address of the shop: `shopPath("/program/x y")` -> "/apps/shop/program/x%20y" (ids go through encodeURIComponent). */
export const shopPath = (rest = "") => `${PREFIX}${rest}`;
export const programPath = (id: string) => shopPath(`/program/${encodeURIComponent(id)}`);
export const installPath = (id: string, variant?: string) =>
  shopPath(`/install/${encodeURIComponent(id)}${variant ? `?variant=${encodeURIComponent(variant)}` : ""}`);
