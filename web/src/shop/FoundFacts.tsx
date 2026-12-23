import { State, type Tone } from "../elements";
import { useData, useT } from "../lib";
import { useSignatureText } from "./ProgramTile";
import type { FoundDetail } from "./types";

/** What a found service says about itself, from `GET /api/catalog/published`: the signature of each
 * image (the tile sums them up in one), the exact images, notes and how it compares with the built-in version. */
export function FoundFacts({ id }: { id: string }) {
  const t = useT();
  const signatureText = useSignatureText();
  const { data } = useData<{ found: FoundDetail[] }>("/api/catalog/published", []);
  const item = data?.found.find((f) => f.key === id);
  if (!item) return null;
  const tone = { verified: "ok", unsigned: "warn", failed: "bad", not_checked: "plain" } as const satisfies Record<string, Tone>;
  return (
    <div className="stack small" data-testid="found-facts">
      {item.builtin_version && <div>{item.newer
        ? <State tone="info">{t("Newer than the built-in version {version}", { version: item.builtin_version })}</State>
        : <State tone="plain">{t("Built in as version {version}", { version: item.builtin_version })}</State>}</div>}
      <div className="row wrap">
        {item.images.map((image) => <span key={image.service} title={image.detail}><State tone={tone[image.signature]}>{image.service}: {signatureText(image.signature)}</State></span>)}
      </div>
      {item.images.map((image) => image.pinned && <span key={`${image.service}-pin`} className="muted found-pin">{image.pinned}{image.signer ? ` · ${image.detail}` : ""}</span>)}
      {item.notes.map((n) => <span key={n.text} className="muted">{n.text}</span>)}
    </div>
  );
}
