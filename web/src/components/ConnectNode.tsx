import { useState } from "react";
import { api } from "../api";
import { href, useT, useTn } from "../lib";
import { Copy } from "./Copy";
import { Icon } from "./Icon";
import { Dialog } from "./ui";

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
  async function create() {
    try {
      setToken(await api.post<Token>("/api/cluster/tokens"));
    } catch (e) {
      setError(String((e as Error).message));
    }
  }
  return (
    <>
      <button className="btn primary" onClick={create} data-zorec="connect-node"><Icon name="plus" size={14} />{t("Connect a node")}</button>
      <Dialog open={token !== null || error !== null} onClose={close} title={t("Connect a node")}
        footer={<button className="btn" onClick={close}>{t("Close")}</button>}>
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
            <p className="small muted">{t("Or let OpsTend find the machine and do it for you:")} <a href={href("/infra/add")} onClick={close}>{t("Add a host")}</a></p>
          </div>
        )}
      </Dialog>
    </>
  );
}
