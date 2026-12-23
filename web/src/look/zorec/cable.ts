// The cable from Zorec's port is his one arm: it waves, points, holds the note, plugs in. Its
// ways are drawn in the units of the figure (Figure.tsx), starting at the port.

/** What is at the end of the cable, as SVG. `z-fill`, `z-glass`, `z-ink` are coloured in zorec.css. */
export const ENDS = {
  hand: '<circle cx="66" cy="24" r="3.4" class="z-fill"/><circle cx="66" cy="24" r="3.4"/>',
  lens: '<circle cx="61" cy="29" r="7.5" class="z-glass"/><circle cx="61" cy="29" r="7.5"/>',
  arrow: '<path d="M62 46l6-7 5 8"/>',
  socket: '<rect x="68" y="49" width="7" height="12" rx="2" class="z-ink"/>',
  plug: '<path class="z-fill" d="M57 44h7v6h-7z"/><path d="M57 44h7v6h-7zm2 0v-3.5m3 3.5v-3.5"/>',
} as const;

export interface Cable {
  way: string;
  end?: keyof typeof ENDS;
}

export const CABLES = {
  waves: { way: "M46 48C60 58 72 44 66 26", end: "hand" },
  looks: { way: "M46 48C56 62 73 52 65 37", end: "lens" },
  points: { way: "M46 48C48 61 67 60 68 41", end: "arrow" },
  holds: { way: "M46 48C64 62 76 26 61 -3" },
  plugged: { way: "M46 48C46 59 59 50 63 55h5", end: "socket" },
  hangs: { way: "M46 48C46 59 58 56 60 50", end: "plug" },
  knotted: { way: "M46 48c0 8 11 9 12 2s-9-4-5 2 10 3 13-1" },
} as const satisfies Record<string, Cable>;
