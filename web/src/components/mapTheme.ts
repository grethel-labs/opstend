// The colours of the look, handed to excaliplant as its theme. They are read from the tokens
// of the page (look/tokens.css), so there is no second list of colours.

/** The render options of a drawing in the look. */
export function mapTheme(dark: boolean) {
  const style = getComputedStyle(document.documentElement);
  const token = (name: string) => style.getPropertyValue(`--look-${name}`).trim();
  const [card, fg, muted, line, note] = ["card", "fg", "muted", "line2", "note"].map(token);
  const role = (name: string, fill: string, stroke: string, text = fg) =>
    ({ [`roles.${name}.fill`]: fill, [`roles.${name}.stroke`]: stroke, [`roles.${name}.text`]: text });
  return {
    theme: dark ? "grethel-labs-dark" : "grethel-labs-light",
    themeColors: {
      "canvas.background": card, "canvas.surface": card, "colors.ink": fg, "colors.muted": muted,
      ...role("default", card, line), ...role("node", card, fg), ...role("component", card, fg),
      ...role("cloud", card, fg), ...role("card", card, fg), ...role("package", card, line, muted),
      ...role("note", note, line),
      "roles.edge.stroke": line, "roles.edge.text": fg,
      ...role("edge-label", card, card),
    },
  };
}
