/** Names for the parts of one answer: the model may say the same title, link or command twice,
 *  and each needs a key and an element id of its own. The first keeps its name, later ones get
 *  `~2`, `~3`. An answer does not change, so the names stay the same between drawings. */
export function named<T>(items: readonly T[], name: (item: T) => string): [string, T][] {
  const taken = new Set<string>();
  return items.map((item) => {
    const wanted = name(item);
    let found = wanted;
    for (let n = 2; taken.has(found); n++) found = `${wanted}~${n}`;
    taken.add(found);
    return [found, item];
  });
}
