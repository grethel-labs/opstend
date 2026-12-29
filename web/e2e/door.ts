import { connect, createServer, type AddressInfo, type Socket } from "node:net";

/** The demo behind an address of its own, which can be taken away. */
export async function doorTo(server: URL) {
  const open = new Set<Socket>();
  const door = createServer((from) => {
    const to = connect(Number(server.port), server.hostname);
    for (const end of [from, to]) {
      open.add(end);
      end.on("error", () => end.destroy());
      end.on("close", () => open.delete(end));
    }
    from.pipe(to).pipe(from);
  });
  await new Promise<void>((ready) => door.listen(0, "127.0.0.1", ready));
  return {
    address: `http://127.0.0.1:${(door.address() as AddressInfo).port}`,
    close: () =>
      new Promise<void>((done) => {
        door.close(() => done());
        for (const end of open) end.destroy();
      }),
  };
}
