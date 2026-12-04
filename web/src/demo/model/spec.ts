// The one model the online demo can run in the visitor's browser. The same file as the
// entry `qwen3-0.6b` of grethel-labs/inference's model table: pinned by revision, size
// and SHA-256, and refused if any of them differs.

export type ModelSpec = {
  /** Shown next to every answer. */
  name: string;
  /** The pinned download: a fixed revision, never a branch. */
  url: string;
  size: number;
  sha256: string;
  license: string;
  /** Tokens the model reads at once: the prompt and the answer together. */
  context: number;
};

const REPO = "unsloth/Qwen3-0.6B-GGUF";
const REVISION = "50968a4468ef4233ed78cd7c3de230dd1d61a56b";
const FILE = "Qwen3-0.6B-Q4_K_M.gguf";

export const MODEL: ModelSpec = {
  name: "Qwen3 0.6B",
  url: `https://huggingface.co/${REPO}/resolve/${REVISION}/${FILE}`,
  size: 396705472,
  sha256: "ac2d97712095a558e31573f62f466a3f9d93990898b0ec79d7c974c1780d524a",
  license: "apache-2.0",
  context: 4096,
};

/** Where the checked file is kept between visits (Cache Storage of this site). */
export const CACHE = "opstend-demo-model";
