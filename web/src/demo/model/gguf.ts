// Checks the layout of a GGUF file before it is handed to the engine: every count and
// length stays inside the file, tensors do not overlap, and the file ends where the
// data of its last tensor ends (plus alignment padding of zeros). Bytes appended after
// the last tensor are refused, as are types this check does not know.

/** Reads `length` bytes at `offset`; may return fewer at the end of the file. */
export type Read = (offset: number, length: number) => Promise<Uint8Array>;

export class GgufError extends Error {}

// ggml types: [elements per block, bytes per block].
const TYPES: Record<number, [number, number]> = {
  0: [1, 4], // F32
  1: [1, 2], // F16
  2: [32, 18], // Q4_0
  3: [32, 20], // Q4_1
  6: [32, 22], // Q5_0
  7: [32, 24], // Q5_1
  8: [32, 34], // Q8_0
  9: [32, 36], // Q8_1
  10: [256, 84], // Q2_K
  11: [256, 110], // Q3_K
  12: [256, 144], // Q4_K
  13: [256, 176], // Q5_K
  14: [256, 210], // Q6_K
  15: [256, 292], // Q8_K
  24: [1, 1], // I8
  25: [1, 2], // I16
  26: [1, 4], // I32
  27: [1, 8], // I64
  28: [1, 8], // F64
  30: [1, 2], // BF16
};
// Fixed sizes of the metadata value types; 8 = string and 9 = array are read apart.
const VALUE_SIZE: Record<number, number> = { 0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8 };
const LIMIT = { tensors: 100_000, keys: 100_000, dims: 4, header: 64 * 1024 * 1024 };

export type Layout = { version: number; tensors: number; keys: number; dataStart: number; dataEnd: number; alignment: number };

class Cursor {
  private buf: Uint8Array = new Uint8Array(0);
  private start = 0;
  pos = 0;
  constructor(private read: Read, private size: number) {}

  private async need(n: number) {
    if (n < 0 || this.pos + n > this.size) throw new GgufError("a length points past the end of the file");
    if (this.pos + n > LIMIT.header) throw new GgufError("the header is larger than any model this demo uses");
    if (this.pos >= this.start && this.pos + n <= this.start + this.buf.length) return;
    const want = Math.min(Math.max(n, 1 << 20), this.size - this.pos);
    this.buf = await this.read(this.pos, want);
    this.start = this.pos;
    if (this.buf.length < n) throw new GgufError("the file is shorter than it says");
  }
  async bytes(n: number): Promise<Uint8Array> {
    await this.need(n);
    const out = this.buf.subarray(this.pos - this.start, this.pos - this.start + n);
    this.pos += n;
    return out;
  }
  private async view(n: number) {
    const b = await this.bytes(n);
    return new DataView(b.buffer, b.byteOffset, n);
  }
  async u32() {
    return (await this.view(4)).getUint32(0, true);
  }
  async u64() {
    const v = (await this.view(8)).getBigUint64(0, true);
    if (v > BigInt(Number.MAX_SAFE_INTEGER)) throw new GgufError("a number in the header is too large");
    return Number(v);
  }
  async skip(n: number) {
    await this.need(0);
    if (n < 0 || this.pos + n > this.size) throw new GgufError("a length points past the end of the file");
    this.pos += n;
  }
  async string(): Promise<string> {
    return new TextDecoder().decode(await this.bytes(await this.u64()));
  }
}

async function skipValue(c: Cursor, type: number, depth = 0): Promise<void> {
  if (type in VALUE_SIZE) return c.skip(VALUE_SIZE[type]);
  if (type === 8) return c.skip(await c.u64());
  if (type === 9 && depth < 2) {
    const inner = await c.u32();
    const count = await c.u64();
    if (inner in VALUE_SIZE) return c.skip(count * VALUE_SIZE[inner]);
    for (let i = 0; i < count; i++) await skipValue(c, inner, depth + 1);
    return;
  }
  throw new GgufError(`unknown metadata type ${type}`);
}

/** Reads the header and tensor table and checks that nothing follows the tensor data. */
export async function checkGguf(read: Read, size: number): Promise<Layout> {
  const c = new Cursor(read, size);
  if (new TextDecoder().decode(await c.bytes(4)) !== "GGUF") throw new GgufError("not a GGUF file");
  const version = await c.u32();
  if (version !== 2 && version !== 3) throw new GgufError(`unsupported GGUF version ${version}`);
  const tensors = await c.u64();
  const keys = await c.u64();
  if (tensors < 1 || tensors > LIMIT.tensors || keys > LIMIT.keys) throw new GgufError("implausible counts in the header");

  let alignment = 32;
  for (let i = 0; i < keys; i++) {
    const key = await c.string();
    const type = await c.u32();
    if (key === "general.alignment") {
      if (type !== 4) throw new GgufError("general.alignment has the wrong type");
      alignment = await c.u32();
      if (alignment < 1 || alignment > 1 << 20 || (alignment & (alignment - 1)) !== 0) throw new GgufError("invalid alignment");
    } else {
      await skipValue(c, type);
    }
  }

  const spans: [number, number][] = [];
  for (let i = 0; i < tensors; i++) {
    await c.string();
    const dims = await c.u32();
    if (dims < 1 || dims > LIMIT.dims) throw new GgufError("a tensor has an invalid number of dimensions");
    let elements = 1;
    for (let d = 0; d < dims; d++) {
      const n = await c.u64();
      if (n < 1) throw new GgufError("a tensor has an empty dimension");
      elements *= n;
      if (elements > size * 8) throw new GgufError("a tensor is larger than the file");
    }
    const type = await c.u32();
    const known = TYPES[type];
    if (!known) throw new GgufError(`unknown tensor type ${type}`);
    const [block, bytes] = known;
    if (elements % block !== 0) throw new GgufError("a tensor does not fill its blocks");
    const offset = await c.u64();
    if (offset % alignment !== 0) throw new GgufError("a tensor is not aligned");
    spans.push([offset, offset + (elements / block) * bytes]);
  }

  const dataStart = Math.ceil(c.pos / alignment) * alignment;
  spans.sort((a, b) => a[0] - b[0]);
  let end = 0;
  for (const [from, to] of spans) {
    if (from < end) throw new GgufError("tensors overlap");
    end = to;
  }
  const dataEnd = dataStart + end;
  const padded = Math.ceil(dataEnd / alignment) * alignment;
  if (dataEnd > size) throw new GgufError("the tensor data runs past the end of the file");
  if (size !== dataEnd && size !== padded) throw new GgufError("the file holds data after its last tensor");
  if (size > dataEnd) {
    const tail = await read(dataEnd, size - dataEnd);
    if (tail.length !== size - dataEnd || tail.some((b) => b !== 0)) throw new GgufError("the file holds data after its last tensor");
  }
  return { version, tensors, keys, dataStart, dataEnd, alignment };
}
