import { useState } from "react";
import { api } from "../api";
import { Button, Dialog, Link, type ActionResult } from "../elements";
import { useT, useTn } from "../lib";
import { Copy } from "./Copy";

type Token = { token: string; command: string; valid_minutes: number; warnings?: string[] };

/** The ways to add another OpsTend node, with a fresh one-time code. */
export function ConnectNode() {
  const t = useT();
  const tn = useTn();
  const [token, setToken] = useState<Token | null>(null);
  const [error, setError] = useState<string | null>(null);
  const close = () => {
    setToken(null);
    setError(null);
  };
  async function create(): Promise<ActionResult> {
    try {
      setToken(await api.post<Token>("/api/cluster/tokens"));
      return { ok: true };
    } catch (e) {
      const reason = String((e as Error).message);
      setError(reason);
      return { ok: false, reason };
    }
  }
  return (
    <>
      <Button id="cluster/connect" name={t("Connect a node")} look="primary" icon="plus" effect="change" call="POST /api/cluster/tokens" data-zorec="connect-node" onPress={create} />
      <Dialog id="cluster/connect/dialog" name={t("Connect a node")} open={token !== null || error !== null} onClose={close}
        footer={(token !== null || error !== null) && <Button id="cluster/connect/dialog/close" name={t("Close")} effect="look" onPress={close} />}>
        {error && <div className="banner warn">{error}</div>}
        {token && (
          <div className="stack" data-testid="connect-node">
            {token.warnings?.map((w) => <div key={w} className="banner warn small">{w}</div>)}
            <p className="small muted">{tn("Each code works once, for {n} minute.", "Each code works once, for {n} minutes.", token.valid_minutes, { n: token.valid_minutes })}</p>
            <h3>{t("OpsTend is already installed there")}</h3>
            <p className="small">{t("Open its web page, choose “Connect to my existing OpsTend” and paste this connection code:")}</p>
            <Copy value={token.token} label={t("Connection code")} />
            <h3>{t("Not installed yet")}</h3>
            <p className="small">{t("Run this on the new Linux machine. It installs OpsTend and connects it:")}</p>
            <Copy value={token.command} label={t("Install command")} />
            <p className="small muted">{t("Or let OpsTend find the machine and do it for you:")} <Link id="cluster/connect/dialog/add" name={t("Add a host")} to="/infra/add" onOpen={close} /></p>
          </div>
        )}
      </Dialog>
    </>
  );
}
