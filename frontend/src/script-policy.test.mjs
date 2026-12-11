import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";

const moduleUrl = (name, replace = (value) => value) => {
  const source = replace(readFileSync(new URL(name, import.meta.url), "utf8"));
  const js = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } }).outputText;
  return `data:text/javascript;base64,${Buffer.from(js).toString("base64")}`;
};
const apiUrl = moduleUrl("./api.ts");
const { canReadProjects } = await import(apiUrl);
const { canRunProjectScript, environmentTargets, frameProfileCommand, parseEnvironmentData } = await import(moduleUrl("./script-policy.ts", (source) => source.replace('"./api"', JSON.stringify(apiUrl))));
const user = (role, is_guest = false, permissions = []) => ({ role, is_guest, permissions });

test("гостевой доступ к проектам отключается независимо от человеческих ролей", () => {
  assert.equal(canReadProjects(user("viewer", true)), false);
  assert.equal(canReadProjects(user("viewer", true, ["project.read"])), true);
  for (const role of ["admin", "tester", "developer", "viewer"]) assert.equal(canReadProjects(user(role)), true);
  assert.equal(canReadProjects(user("robot", false, ["project.read"])), false);
});

test("гость и наблюдатель не запускают скрипт даже с ошибочно выданным run.create", () => {
  const ready = { can_run: true, has_launch: true };
  assert.equal(canRunProjectScript(user("viewer", true, ["run.create"]), ready), false);
  assert.equal(canRunProjectScript(user("viewer", false, ["run.create"]), ready), false);
  assert.equal(canRunProjectScript(user("tester", false, ["run.create"]), ready), true);
  assert.equal(canRunProjectScript(user("tester"), ready), false);
  assert.equal(canRunProjectScript(user("tester", false, ["run.create"]), { ...ready, can_run: false }), false);
  assert.equal(canRunProjectScript(user("tester", false, ["run.create"]), { ...ready, has_launch: false }), false);
});

test("цели управляемого стенда выбираются из его объявления, включая динамические", () => {
  const catalog = { targets: [{ url: "https://fixed.example" }], stands: [{ id: "stand", target_urls: ["https://dynamic.example", "https://second.example"] }] };
  assert.deepEqual(environmentTargets(catalog, ""), ["https://fixed.example"]);
  assert.deepEqual(environmentTargets(catalog, "stand"), ["https://dynamic.example", "https://second.example"]);
  assert.deepEqual(environmentTargets(catalog, "missing"), []);
  assert.deepEqual(environmentTargets({ targets: [], stands: [] }, ""), []);
});

test("параметры профиля допускают произвольный JSON-объект, но не массив или скаляр", () => {
  assert.deepEqual(parseEnvironmentData('{"nested":{"flags":[true,3]},"optional":null}'), { nested: { flags: [true, 3] }, optional: null });
  for (const value of ["[]", "null", '"value"', "1", "false", "{"]) assert.throws(() => parseEnvironmentData(value));
});

test("мост окружений принимает только команды личных профилей", () => {
  const copy = { op: "create", title: " Копия ", target_urls: ["https://api.example.test"], data: { region: "test" } };
  assert.deepEqual(frameProfileCommand(copy), { ...copy, title: "Копия" });
  assert.deepEqual(frameProfileCommand({ op: "update", data: { features: [{ enabled: true }] } }), { op: "update", data: { features: [{ enabled: true }] } });
  assert.deepEqual(frameProfileCommand({ op: "select", id: null, builtin: "local" }), { op: "select", id: null, builtin: "local" });
  assert.deepEqual(frameProfileCommand({ op: "delete" }), { op: "delete" });
  assert.deepEqual(frameProfileCommand({ op: "mode" }), { op: "mode" });
  const prepare = { op: "prepare", title: "", copy: false, choices: [{ title: "Локальный", target_urls: ["https://api.example.test"] }], data: {} };
  assert.deepEqual(frameProfileCommand(prepare), prepare);
  for (const value of [
    { ...copy, stand_id: "different" }, { ...copy, destructive: true }, { ...copy, data: [] },
    { ...prepare, destructive: true }, { ...prepare, choices: [] }, { op: "mode", enabled: true },
    { op: "select", id: "profile", destructive: true }, { op: "select", id: "profile", builtin: "local" },
    { op: "delete", id: "other-user" }, { op: "update", title: "other", data: {} }, { op: "heredoc" },
  ]) assert.throws(() => frameProfileCommand(value));
});
