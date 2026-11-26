import { useEffect, useState } from "react";

import { api, errorMessage } from "../api/client";
import { scoped } from "../app/project";

/** The optional post-processing of the anomaly map, chosen per run: keep it only inside the zones a YOLO model finds,
 * and/or set it to 0 on the green board. The Evaluation and the Visualization of a checkpoint share these fields, so
 * both gate the map the same way before the image is scored. */

/** How many boxes of one class may count at most (as the server allows). */
export const MAX_BOXES_PER_CLASS = 20;

export interface YoloModel { name: string; size_bytes: number; classes: string[] | null }

/** What the server takes in `postprocess` (undefined: none). */
export interface PostprocessOptions {
  zones: false | { model: string; confidence: number; classes: string[]; boxes_per_class: Record<string, number> };
  green: boolean;
  closing_radius: number;
  closing_iterations: number;
}

export function usePostprocess(projectId: number) {
  const [zonesOnly, setZonesOnly] = useState(false);
  const [yoloModels, setYoloModels] = useState<YoloModel[] | null>(null);
  const [yoloError, setYoloError] = useState("");
  const [yoloModel, setYoloModel] = useState("");
  const [confidence, setConfidence] = useState("0.40");
  const [keptClasses, setKeptClasses] = useState<string[]>([]);
  const [boxCounts, setBoxCounts] = useState<Record<string, string>>({});   // per kept class: how many boxes count ("1" by default)
  const [ignoreGreen, setIgnoreGreen] = useState(false);
  const [closing, setClosing] = useState("3");
  const [iterations, setIterations] = useState("2");

  useEffect(() => {
    if (!zonesOnly || yoloModels !== null) return;
    void (async () => {
      try {
        setYoloModels((await api<{ models: YoloModel[] }>(scoped("/api/yolo-models", projectId))).models);
        setYoloError("");
      } catch (error) {
        setYoloError(errorMessage(error));
      }
    })();
  }, [zonesOnly, yoloModels, projectId]);

  const chosenModel = yoloModels?.find((model) => model.name === yoloModel);
  function chooseModel(modelName: string) {
    setYoloModel(modelName);
    const classes = yoloModels?.find((model) => model.name === modelName)?.classes ?? [];
    const withoutCode = classes.filter((item) => !/data_?matrix/i.test(item));   // every class but the DataMatrix code, as the script does
    setKeptClasses(withoutCode.length ? withoutCode : classes);
    setBoxCounts({});
  }
  function setBoxCount(item: string, value: string) {
    setBoxCounts((current) => ({ ...current, [item]: value }));
  }
  const boxCount = (item: string) => boxCounts[item] ?? "1";
  const validCount = (value: string) => /^\d+$/.test(value) && Number(value) >= 1 && Number(value) <= MAX_BOXES_PER_CLASS;
  function toggleClass(item: string, on: boolean) {
    setKeptClasses((current) => (on ? [...current, item] : current.filter((other) => other !== item)));
  }
  const orderedClasses = (chosenModel?.classes ?? []).filter((item) => keptClasses.includes(item));
  const badCounts = orderedClasses.filter((item) => !validCount(boxCount(item)));
  const zonesMissing = zonesOnly && (!chosenModel || !orderedClasses.length || badCounts.length > 0);

  function options(): PostprocessOptions | undefined {
    if (!zonesOnly && !ignoreGreen) return undefined;
    const radius = Number(closing);
    const repeat = Number(iterations);
    return {
      zones: zonesOnly ? {
        model: yoloModel, confidence: Number(confidence), classes: orderedClasses,
        boxes_per_class: Object.fromEntries(orderedClasses.map((item) => [item, Number(boxCount(item))])),
      } : false,
      green: ignoreGreen,
      closing_radius: Number.isInteger(radius) ? radius : 3,
      closing_iterations: Number.isInteger(repeat) ? repeat : 2,
    };
  }

  return {
    zonesOnly, setZonesOnly, yoloModels, yoloError, yoloModel, chooseModel, confidence, setConfidence, chosenModel,
    keptClasses, toggleClass, boxCount, setBoxCount, badCounts, ignoreGreen, setIgnoreGreen, closing, setClosing, iterations, setIterations,
    orderedClasses, zonesMissing, options,
  };
}

export type PostprocessState = ReturnType<typeof usePostprocess>;

export function PostprocessFields({ state, disabled, idPrefix = "", note }: {
  state: PostprocessState;
  disabled: boolean;
  /** Prefix of the element ids, so two forms on one page do not share them. */
  idPrefix?: string;
  /** What the checkpoint does with the map, in the words of the form that shows it. */
  note: (zones: boolean, green: boolean) => string;
}) {
  const p = (id: string) => `${idPrefix}${id}`;
  const { zonesOnly, ignoreGreen } = state;
  return (
    <fieldset className="postprocess" id={p("eval-postprocess")} disabled={disabled}>
      <legend>Post-processing <span className="meta">(optional)</span></legend>
      <label className="check">
        <input type="checkbox" id={p("pp-zones")} checked={zonesOnly} onChange={(event) => state.setZonesOnly(event.target.checked)} />
        Keep anomalies only inside the zones
      </label>
      {zonesOnly && (
        <div className="pp-sub" id={p("pp-yolo")}>
          <label htmlFor={p("pp-yolo-model")}>YOLO model that finds the zones
            <select id={p("pp-yolo-model")} value={state.yoloModel} onChange={(event) => state.chooseModel(event.target.value)}>
              <option value="">{state.yoloModels === null && !state.yoloError ? "Loading the YOLO models…" : "Choose a YOLO model"}</option>
              {(state.yoloModels ?? []).map((model) => (
                <option key={model.name} value={model.name} disabled={!model.classes}>
                  {model.name}{model.classes ? ` · ${model.classes.join(", ")}` : " · cannot be read"}
                </option>
              ))}
            </select>
          </label>
          {state.yoloError && <p className="warn" role="alert">{state.yoloError}</p>}
          {state.yoloModels && !state.yoloModels.length && (
            <p className="meta" id={p("pp-yolo-none")}>This project has no YOLO model yet: put its .pt files in its yolo_models folder.</p>
          )}
          <label className="pp-radius" htmlFor={p("pp-confidence")}>YOLO confidence (0.01 to 0.99)
            <input id={p("pp-confidence")} type="number" min={0.01} max={0.99} step={0.01} value={state.confidence}
              onChange={(event) => state.setConfidence(event.target.value)} />
          </label>
          {state.chosenModel?.classes && (
            <div className="pp-classes" id={p("pp-classes")} role="group" aria-label="Classes to keep">
              <span className="meta">Classes to keep (the others are zeroed on the map) and how many of each class's boxes
                count: the most confident ones, e.g. 2 when the card has two of that zone</span>
              {state.chosenModel.classes.map((item) => {
                const kept = state.keptClasses.includes(item);
                return (
                  <div className="pp-class" key={item}>
                    <label className="check">
                      <input type="checkbox" checked={kept} onChange={(event) => state.toggleClass(item, event.target.checked)} />
                      {item}
                    </label>
                    {kept && (
                      <label className="pp-count" data-tip={`How many ${item} boxes count (the most confident ones, 1 to ${MAX_BOXES_PER_CLASS})`}>
                        boxes
                        <input type="number" min={1} max={MAX_BOXES_PER_CLASS} step={1} value={state.boxCount(item)}
                          aria-label={`Boxes kept for ${item}`} data-class={item}
                          onChange={(event) => state.setBoxCount(item, event.target.value)} />
                      </label>
                    )}
                  </div>
                );
              })}
              {state.badCounts.length > 0 && (
                <p className="warn" role="alert">The number of boxes is a whole number from 1 to {MAX_BOXES_PER_CLASS} ({state.badCounts.join(", ")}).</p>
              )}
            </div>
          )}
        </div>
      )}
      <label className="check">
        <input type="checkbox" id={p("pp-green")} checked={ignoreGreen} onChange={(event) => state.setIgnoreGreen(event.target.checked)} />
        Ignore anomalies on the green board
      </label>
      {ignoreGreen && (
        <div className="pp-sub">
          <label className="pp-radius" htmlFor={p("pp-closing")}>Closing radius (fills small holes in the green, 0 to 15)
            <input id={p("pp-closing")} type="number" min={0} max={15} step={1} value={state.closing}
              onChange={(event) => state.setClosing(event.target.value)} />
          </label>
          <label className="pp-radius" htmlFor={p("pp-iterations")}>Closing iterations (1 to 5)
            <input id={p("pp-iterations")} type="number" min={1} max={5} step={1} value={state.iterations}
              disabled={state.closing === "0"} onChange={(event) => state.setIterations(event.target.value)} />
          </label>
        </div>
      )}
      <p className="meta" id={p("pp-note")}>{note(zonesOnly, ignoreGreen)}</p>
    </fieldset>
  );
}

interface SavedPostprocess {
  label?: string;
  zones?: false | { model: string; confidence: number; classes: string[]; ignored_classes: string[]; boxes_per_class?: Record<string, number> };
  green?: boolean; closing_radius?: number; closing_iterations?: number;
}
export interface PostprocessSummary {
  images?: number; zones_found?: number | null; no_zone_full_map?: number | null; ignored_zeroed?: number | null; green_zeroed?: number | null;
}

/** What post-processing a saved evaluation or visualization ran with, and what it did to its images. */
export function PostprocessNote({ post: saved, summary }: { post: unknown; summary: unknown }) {
  const post = saved as SavedPostprocess | undefined | null;
  if (typeof post?.label !== "string") return null;
  const counts = summary as PostprocessSummary | undefined | null;
  const zones = post.zones && typeof post.zones === "object" ? post.zones : null;
  const done = [
    zones && counts?.zones_found != null ? `zones found on ${counts.zones_found} of ${counts.images} images` : "",
    zones && counts?.no_zone_full_map ? `no zone found on ${counts.no_zone_full_map} (their whole map counted)` : "",
    post.green && counts?.green_zeroed != null ? `green zeroed on ${counts.green_zeroed}` : "",
  ].filter(Boolean);
  return (
    <div className="meta pp-note">
      <p>Post-processing: {post.label}</p>
      {zones && <p>YOLO model {zones.model}, confidence {Number(zones.confidence).toFixed(2)}; kept {zones.classes
        .map((item) => `${item} (${zones.boxes_per_class?.[item] ?? 1} box${(zones.boxes_per_class?.[item] ?? 1) === 1 ? "" : "es"})`).join(", ")}
        {zones.ignored_classes.length ? `; ignored ${zones.ignored_classes.join(", ")}` : ""}</p>}
      {done.length > 0 && <p>{done.join("; ")}</p>}
    </div>
  );
}
