// A test page of the demo at #/demo/zorec: his ten moods with their grounds and his sixteen
// poses. Like the other test pages it is not in the navigation and not translated.
import type { MoodName } from "../components/mascot/art";
import { Section } from "../elements";
import { Figure, OnGround } from "../look/zorec/Figure";
import { MOODS } from "../look/zorec/moods";
import { POSES, type PoseName } from "../look/zorec/poses";
import "./elements-demo.css";

export function ZorecDemo() {
  return (
    <main id="main" className="ed ed-parts">
      <h1>Zorec: moods and poses</h1>
      <Section id="moods" name="Moods">
        <div className="ed-zorec">
          {(Object.keys(MOODS) as MoodName[]).map((mood) => (
            <figure key={mood}><OnGround mood={mood} size={96} /><figcaption>{MOODS[mood].name}</figcaption></figure>
          ))}
        </div>
      </Section>
      <Section id="poses" name="Poses">
        <div className="ed-zorec">
          {(Object.keys(POSES) as PoseName[]).map((pose) => (
            <figure key={pose}><Figure pose={pose} size={96} /><figcaption>{pose}</figcaption></figure>
          ))}
        </div>
      </Section>
    </main>
  );
}
