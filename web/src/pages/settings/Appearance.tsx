// What concerns only this person's view: how the app looks, which language it speaks, and
// signing out.
import { useState } from "react";
import { api, type Session } from "../../api";
import { Button, Choice, Dialog, Section, type ActionResult } from "../../elements";
import { LANGUAGES } from "../../languages";
import { useLang, useSession, useT, type Theme } from "../../lib";

export function Appearance({ theme, setTheme }: { theme: Theme; setTheme: (t: Theme) => void }) {
  const t = useT();
  const lang = useLang();
  const { refresh } = useSession();
  // Zorec asks for a language; only a person changes what the app speaks.
  const [asked, setAsked] = useState<string | null>(null);
  const speak = (code: string) => api.put<Session>("/api/session/lang", { lang: code }).then(refresh);
  const name = (code: string) => LANGUAGES.find((l) => l.code === code)?.name ?? code;
  return (
    <Section id="appearance" name={t("Appearance and language")}>
      <div className="stack">
        <Choice id="appearance/theme" name={t("Theme")} look="chips" effect="look" value={theme} onChange={(v) => setTheme(v as Theme)}
          options={[{ value: "system", name: t("System") }, { value: "light", name: t("Light") }, { value: "dark", name: t("Dark") }]} />
        {/* A list, not buttons: five names do not fit side by side on a phone. */}
        <Choice id="appearance/language" name={t("Language")} field="language" value={lang} onChange={speak}
          ask={async (code): Promise<ActionResult> => { setAsked(code); return { ok: true, waits: "confirmation" }; }}
          options={LANGUAGES.map((l) => ({ value: l.code, name: l.name }))} />
        <div><Button id="appearance/sign-out" name={t("Sign out")} action="sign-out" effect="change" by="person" call="DELETE /api/session" look="quiet"
          onPress={async () => { await api.del("/api/session").then(refresh); return { ok: true }; }} /></div>
      </div>
      <Dialog id="appearance/language-ask" name={t("Change the language?")} open={asked !== null} onClose={() => setAsked(null)}
        footer={asked !== null && <>
          <Button id="appearance/language-ask/cancel" name={t("Cancel")} effect="look" onPress={() => setAsked(null)} />
          <Button id="appearance/language-ask/yes" name={t("Change")} look="primary" effect="change" by="person"
            onPress={async () => { await speak(asked); setAsked(null); return { ok: true }; }} />
        </>}>
        <p>{asked !== null && t("OpsTend then speaks {language} for you.", { language: name(asked) })}</p>
      </Dialog>
    </Section>
  );
}
