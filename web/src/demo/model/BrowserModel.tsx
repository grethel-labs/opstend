// Zorec in the online demo, for a question nothing was recorded for: an offer to run a
// small language model in the visitor's browser. Nothing happens until the visitor asks
// for it; the file comes from Hugging Face once, is checked, and stays on the device.
import { useEffect, useRef, useState } from "react";
import { Icon } from "../../components/Icon";
import { Text } from "../../components/ZorecText";
import { Button } from "../../elements";
import { useT } from "../../lib";
import { recorded } from "../online";
import { memoryWarning } from "./context";
import { answer, cancel, prepare, remove, useBrowserModel, type Failure, type State } from "./session";
import { MODEL } from "./spec";
import "./browser-model.css";

export type ModelAnswer = { text: string; seconds: number; model: string };

const MB = (bytes: number) => Math.round(bytes / 1e6);

function phone() {
  return window.matchMedia?.("(pointer: coarse)").matches && /Mobi|Android|iPhone|iPad/i.test(navigator.userAgent);
}

function useFailureText() {
  const t = useT();
  return (failure: Failure, detail: string) => {
    if (failure === "size" || failure === "hash") return t("The downloaded file did not match the pinned size or SHA-256 checksum. It was discarded and not used.");
    if (failure === "layout") return t("The file holds more than the model, for example data after the last tensor. It was discarded and not used.");
    if (failure === "storage") return t("There is not enough storage on this device for the model (about {size} MB).", { size: MB(MODEL.size) });
    if (failure === "keep") return t("This browser did not keep the model on this device: {error}. A private window often has too little room.", { error: detail });
    if (failure === "private") return t("This browser does not allow storing the model here, for example in a private window.");
    if (failure === "network" || failure === "missing") return t("The download failed: {error}", { error: detail });
    return t("This browser could not run the model: {error}", { error: detail });
  };
}

function Progress({ id, state }: { id: string; state: State }) {
  const t = useT();
  const step = state.step;
  let label = t("Starting …");
  let value: number | undefined;
  if (step?.phase === "download") {
    label = t("Downloading the model: {done} of {total} MB", { done: MB(step.done), total: MB(step.total) });
    value = step.done / step.total;
  } else if (step?.phase === "verify") {
    label = t("Checking the file …");
    value = step.done / step.total;
  } else if (step?.phase === "load") {
    label = t("Loading the model …");
  }
  return (
    <div className="bm-progress" data-testid="browser-model-progress">
      <div className="small">{label}</div>
      <progress max={1} value={value} aria-label={label} />
      <Button id={`${id}/cancel`} name={t("Cancel")} icon="close" small look="quiet" effect="look" onPress={cancel} />
    </div>
  );
}

export default function BrowserModel(props: {
  /** Under `zorec/`: his own window, so no part of the page and nothing he presses. */
  id: string;
  question: string;
  sorry: string;
  latest: boolean;
  answer?: ModelAnswer;
  onAnswer: (answer: ModelAnswer) => void;
}) {
  const t = useT();
  const failureText = useFailureText();
  const state = useBrowserModel();
  const [wanted, setWanted] = useState(false);
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [removed, setRemoved] = useState(false);
  const running = useRef<AbortController | null>(null);
  const done = props.answer;

  async function run() {
    if (running.current) return;
    const stop = new AbortController();
    running.current = stop;
    setError(null);
    setText("");
    const started = performance.now();
    try {
      const { lang, get } = await recorded();
      const final = await answer(props.question, lang, get, setText, stop.signal);
      props.onAnswer({ text: final || t("(no answer)"), seconds: Math.round((performance.now() - started) / 100) / 10, model: MODEL.name });
    } catch (e) {
      if (!stop.signal.aborted) setError(t("The model could not answer: {error}", { error: String((e as Error).message ?? e) }));
    } finally {
      running.current = null;
      if (stop.signal.aborted) setText(null);
    }
  }

  async function start(download: boolean) {
    setWanted(true);
    setRemoved(false);
    if (await prepare(download)) await run();
    setWanted(false);
  }

  // Once the visitor has started the model in this tab, a new question goes to it directly.
  useEffect(() => {
    if (props.latest && !done && state.phase === "ready" && !wanted && text === null && !error) void run();
  }, [props.latest, state.phase]); // eslint-disable-line react-hooks/exhaustive-deps

  async function drop() {
    running.current?.abort();
    await remove();
    setRemoved(true);
  }

  const shown = done?.text ?? text;
  if (shown !== null && shown !== undefined) {
    return (
      <div className="bm-answer" data-testid="browser-model-answer">
        <div className="meta"><Icon name="spark" size={12} />{t("answered by {model} in your browser", { model: done?.model ?? MODEL.name })}{done && ` · ${done.seconds} s`}</div>
        {shown ? <Text text={shown} /> : (
          <div className="small muted bm-reading">
            <div className="typing"><span /><span /><span /></div>
            {t("The model reads the example data first. On a phone or an older computer the first answer can take a few minutes; later ones are faster.")}
          </div>
        )}
        <div className="row bm-actions">
          {!done && <Button id={`${props.id}/stop`} name={t("Stop")} icon="stop" small look="quiet" effect="look" onPress={() => running.current?.abort()} />}
          {done && !removed && state.stored && <Button id={`${props.id}/remove`} name={t("Remove the model from this device")} icon="close" small look="quiet" effect="look" by="person" onPress={drop} />}
          {removed && <span className="small muted" role="status">{t("The model was removed from this device.")}</span>}
          {state.notKept && <span className="small muted" data-testid="browser-model-not-kept">{t("This browser did not keep the model ({error}), so it runs from memory and is downloaded again next time. A private window often has too little room.", { error: state.notKept })}</span>}
        </div>
      </div>
    );
  }

  const warn = memoryWarning((navigator as Navigator & { deviceMemory?: number }).deviceMemory, phone());
  return (
    <>
      <Text text={props.sorry} />
      <div className="bm-offer" data-testid="browser-model-offer">
        {state.phase === "preparing" ? <Progress id={props.id} state={state} />
          : state.phase === "ready" ? (
            <Button id={`${props.id}/answer`} name={t("Answer with the model in your browser")} icon="spark" small look="primary" effect="look" onPress={() => void run()} />
          ) : (
            <>
              {state.phase === "failed" && state.failure && <div className="small warn-text" role="alert">{failureText(state.failure, state.detail)}</div>}
              {state.stored ? (
                <>
                  <Button id={`${props.id}/answer-stored`} name={t("Answer with the model on this device")} icon="spark" small look="primary" effect="look" onPress={() => void start(false)} />
                  <div className="small muted">{t("The model ({model}, {size} MB) is already on this device. It runs here; nothing is sent anywhere.", { model: MODEL.name, size: MB(MODEL.size) })}</div>
                </>
              ) : (
                <>
                  <Button id={`${props.id}/download`} name={t("Try Zorec with a small model in your browser")} icon="download" small look="primary" effect="look" by="person" onPress={() => void start(true)} />
                  <div className="small muted">{t("About {size} MB, downloaded once from Hugging Face. It runs on this device; nothing is sent anywhere.", { size: MB(MODEL.size) })}</div>
                </>
              )}
              {warn && <div className="small warn-text">{t("This device may not have enough memory: the model needs about 1 GB while it runs, and the page may become slow or close.")}</div>}
              {state.stored && <Button id={`${props.id}/remove-offer`} name={t("Remove the model from this device")} icon="close" small look="quiet" effect="look" by="person" onPress={drop} />}
              {(removed || state.phase === "removed") && !state.stored && <span className="small muted" role="status">{t("The model was removed from this device.")}</span>}
            </>
          )}
        {error && <div className="small warn-text" role="alert">{error}</div>}
      </div>
    </>
  );
}
