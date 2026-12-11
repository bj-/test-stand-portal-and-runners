import { permits, type Me } from "./api";

export const canRunProjectScript = (me: Me, script: { can_run: boolean; has_launch: boolean }) =>
  !me.is_guest && me.role !== "viewer" && permits(me, "run.create") && script.can_run && script.has_launch;

export function parseEnvironmentData(json: string): Record<string, unknown> {
  const data: unknown = JSON.parse(json);
  if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("Параметры должны быть JSON-объектом.");
  return data as Record<string, unknown>;
}

export function environmentTargets(catalog: { targets: { url: string }[]; stands: { id: string; target_urls: string[] }[] }, standId: string): string[] {
  return standId ? catalog.stands.find((item) => item.id === standId)?.target_urls ?? [] : catalog.targets.map((item) => item.url);
}

type ProfileData = Record<string, unknown>;
export type FrameTargetChoice = { title: string; target_urls: string[] };
export type FrameProfileCommand =
  | { op: "list" | "delete" | "mode" }
  | { op: "select"; id: string | null; builtin?: string }
  | { op: "create"; title: string; target_urls: string[]; data: ProfileData }
  | { op: "prepare"; title: string; copy: boolean; choices: FrameTargetChoice[]; data: ProfileData }
  | { op: "update"; data: ProfileData };

const record = (value: unknown): value is ProfileData => !!value && typeof value === "object" && !Array.isArray(value);
const targetUrls = (value: unknown): value is string[] =>
  Array.isArray(value) && value.length <= 32 && value.every((url) => typeof url === "string");
const targetChoice = (value: unknown): value is FrameTargetChoice =>
  record(value) && Object.keys(value).length === 2 && typeof value.title === "string"
    && !!value.title.trim() && value.title.length <= 160 && targetUrls(value.target_urls);

export function frameProfileCommand(value: unknown): FrameProfileCommand {
  if (record(value)) {
    const only = (...keys: string[]) => Object.keys(value).every((key) => key === "op" || keys.includes(key));
    if ((value.op === "list" || value.op === "delete" || value.op === "mode") && only()) return { op: value.op };
    if (value.op === "select" && only("id", "builtin") && (value.id === null || typeof value.id === "string")
      && (value.builtin === undefined || (value.id === null && typeof value.builtin === "string" && /^[a-z0-9-]{1,64}$/.test(value.builtin)))) {
      return { op: value.op, id: value.id, builtin: value.builtin as string | undefined };
    }
    if (value.op === "create" && only("title", "target_urls", "data") && typeof value.title === "string"
      && value.title.trim().length > 0 && value.title.length <= 160 && targetUrls(value.target_urls) && record(value.data)) {
      return { op: value.op, title: value.title.trim(), target_urls: value.target_urls, data: value.data };
    }
    if (value.op === "prepare" && only("title", "copy", "choices", "data") && typeof value.title === "string"
      && value.title.length <= 160 && typeof value.copy === "boolean" && Array.isArray(value.choices)
      && value.choices.length >= 1 && value.choices.length <= 8 && value.choices.every(targetChoice) && record(value.data)) {
      return { op: value.op, title: value.title.trim(), copy: value.copy, choices: value.choices, data: value.data };
    }
    if (value.op === "update" && only("data") && record(value.data)) return { op: value.op, data: value.data };
  }
  throw new Error("Некорректная команда для окружения.");
}
