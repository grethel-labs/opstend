import { useT } from "../../lib";
import { Section } from "../../elements";
import { GESTURES, MOODS, type Gesture, type MoodName } from "./art";
import { Mascot } from "./Mascot";
import "./gallery.css";

/** Every face of Zorec side by side, with when it appears. */
export function GestureGallery() {
  const t = useT();
  return (
    <Section id="ai/gestures" name={t("Zorec's gestures and moods")} sub={t("What each face means and when you see it.")}>
      <details data-testid="gesture-gallery">
        <summary>{t("Show all {count}", { count: Object.keys(GESTURES).length + Object.keys(MOODS).length })}</summary>
        <h3>{t("In the conversation")}</h3>
        <div className="gesture-grid">
          {(Object.keys(GESTURES) as Gesture[]).map((name) => (
            <div key={name} className="gesture" data-gesture-name={name}>
              <Mascot gesture={name} size={56} />
              <span><b>{t(GESTURES[name].title)}</b><span className="small muted">{t(GESTURES[name].when)}</span></span>
            </div>
          ))}
        </div>
        <h3>{t("On the button in the corner")}</h3>
        <div className="gesture-grid">
          {(Object.keys(MOODS) as MoodName[]).map((name) => (
            <div key={name} className="gesture mood-example" data-mood-name={name}>
              <Mascot gesture={name === "embarrassed" ? "embarrassed" : "neutral"} mood={name} size={56} />
              <span><b>{t(MOODS[name].title)}</b><span className="small muted">{t(MOODS[name].when)}</span></span>
            </div>
          ))}
        </div>
      </details>
    </Section>
  );
}
