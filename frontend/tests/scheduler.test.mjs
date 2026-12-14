import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { isAbsolute } from "node:path";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { build } from "esbuild";

const bundle = await build({ stdin: { contents: 'export * from "./scheduler"; export * from "./scheduler-model"; export * from "./navigation";', resolveDir: fileURLToPath(new URL("../src/", import.meta.url)) },
  bundle: true, write: false, format: "esm", platform: "node", jsx: "automatic", loader: { ".css": "empty" },
  plugins: [{ name: "external-packages", setup(builder) {
    builder.onResolve({ filter: /^[^./]|^@/ }, ({ path }) => isAbsolute(path) ? undefined : ({ path: import.meta.resolve(path), external: true }));
  } }],
});
const { activeRun, cronFor, dependencyOptions, validateTask, taskPayload, upcomingTasks, SchedulerTaskForm, SchedulerCalendar, SchedulerHistory, visibleSettingsSections, PortalHeader } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
const agent = { id: "a", name: "Windows runner", online: true, version: "0.16.0", last_seen_at: "2026-12-14T09:00:00Z", actions: ["backup", "cleanup"] };
const task = (fields = {}) => ({ id: "t", revision: 2, name: "Резервная копия", agent_id: "a", action: "backup", cron: "0 9 * * 1-5", timezone: "Europe/Moscow", enabled: true, timeout_seconds: 60, retries: 1, depends_on: null, next_run_at: "2026-12-15T06:00:00Z", last_run: null, ...fields });
const run = (fields = {}) => ({ id: "r", task_id: "t", task_name: "Резервная копия", status: "succeeded", trigger: "manual", started_at: "2026-12-14T09:00:00Z", finished_at: "2026-12-14T09:00:02Z", attempt: 1, exit_code: 0, message: "Завершено", ...fields });
const render = (component, props) => renderToStaticMarkup(createElement(MemoryRouter, null, createElement(component, props)));

test("планировщик доступен только администратору в настройках", () => {
  for (const role of ["admin", "tester", "developer", "viewer"]) {
    const me = { name: role, role, is_guest: false, permissions: [] };
    assert.equal(visibleSettingsSections(me).some((section) => section.id === "scheduler"), role === "admin");
    assert.doesNotMatch(render(PortalHeader, { me, hasSettings: true, signOut() {} }), /Планировщик|\/settings\/scheduler/);
  }
  assert.deepEqual(visibleSettingsSections({ role: "admin", is_guest: true }), []);
});

test("обычная форма создает корректные расписания, включая полночь и воскресенье", () => {
  assert.equal(cronFor("daily", "00:00"), "0 0 * * *");
  assert.equal(cronFor("weekdays", "09:05"), "5 9 * * 1-5");
  assert.equal(cronFor("weekly", "23:59", "0"), "59 23 * * 0");
  assert.equal(cronFor("hourly", "09:17"), "17 * * * *");
  assert.equal(cronFor("interval", "09:00", "1", "15"), "*/15 * * * *");
});

test("валидация пропускает числовой cron и IANA, отклоняет ошибки диапазонов и формы", () => {
  for (const cron of ["*/5 * * * *", "0,30 0-23/2 1-31 1-12 0,7", "0 9 * * 1-5"]) assert.equal(validateTask(task({ cron })), null, cron);
  for (const cron of ["* * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *", "* * * * 8", "*/0 * * * *", "2-1 * * * *", "0 9 * * MON", "NaN 9 * * *"]) assert.ok(validateTask(task({ cron })), cron);
  for (const fields of [{ timezone: "not/a-zone" }, { name: " " }, { name: "x".repeat(121) }, { agent_id: "" }, { action: "" }, { timeout_seconds: 0 }, { timeout_seconds: 86401 }, { timeout_seconds: 1.5 }, { retries: 6 }, { retries: -1 }]) assert.ok(validateTask(task(fields)), JSON.stringify(fields));
  assert.equal(validateTask(task({ timezone: "UTC", timeout_seconds: 86400, retries: 5 })), null);
});

test("зависимости исключают свой id, другого исполнителя и прямой/косвенный цикл", () => {
  const tasks = [task(), task({ id: "free" }), task({ id: "other", agent_id: "b" }), task({ id: "child", depends_on: "t" }), task({ id: "grandchild", depends_on: "child" })];
  assert.deepEqual(dependencyOptions(tasks, "a", "t").map((item) => item.id), ["free"]);
});

test("активный запуск определяется по истории даже при устаревшем last_run", () => {
  const current = run({ id: "active", status: "queued" });
  assert.equal(activeRun(task({ last_run: run() }), [current]).id, "active");
  assert.equal(activeRun(task({ last_run: run({ status: "running" }) }), []).status, "running");
  assert.equal(activeRun(task({ last_run: run() }), [run()]), null);
});

test("изменение задачи отправляет только поля контракта", () => {
  const body = taskPayload(task({ name: "  Копия  ", depends_on: "", cron: " 0 9 * * * " }));
  assert.equal(body.name, "Копия");
  assert.equal(body.cron, "0 9 * * *");
  assert.equal(body.depends_on, null);
  assert.equal(Object.hasOwn(body, "last_run"), false);
  assert.equal(Object.hasOwn(body, "revision"), false);
  assert.equal(Object.hasOwn(body, "id"), false);
});

test("календарь сортирует ближайшие запуски и исключает паузу и неизвестное время", () => {
  const tasks = [task({ id: "later", next_run_at: "2026-12-16T10:00:00Z" }), task({ id: "first" }), task({ id: "paused", enabled: false }), task({ id: "unknown", next_run_at: null })];
  assert.deepEqual(upcomingTasks(tasks).map((item) => item.id), ["first", "later"]);
  const html = render(SchedulerCalendar, { tasks: tasks.map((item) => ({ ...item, name: item.id })), agents: [agent] });
  assert.ok(html.indexOf("first") < html.indexOf("later"));
  assert.doesNotMatch(html, /paused|unknown/);
  assert.match(html, /часовом поясе браузера/);
});

test("форма редактирования показывает конфликт версии и блокирует сохранение", () => {
  const original = task();
  const html = render(SchedulerTaskForm, { task: original, data: { tasks: [task({ revision: 3 })], agents: [agent], runs: [] }, busy: false, onSave() {}, onClose() {} });
  assert.match(html, /другой сессии/);
  assert.match(html, /disabled="">Сохранить задачу/);
  assert.match(html, /Резервная копия/);
});

test("новая форма без действий объясняет подключение и не позволяет сохранить", () => {
  const html = render(SchedulerTaskForm, { task: null, data: { tasks: [], agents: [{ ...agent, actions: [] }], runs: [] }, busy: false, onSave() {}, onClose() {} });
  assert.match(html, /доступные действия после подключения/);
  assert.match(html, /disabled="">Сохранить задачу/);
});

test("история отображает диагностику как текст и сохраняет имя удаленной задачи", () => {
  const html = render(SchedulerHistory, { tasks: [], runs: [run({ task_name: "Удаленная задача", status: "timed_out", exit_code: null, message: "<script>alert(1)</script>" })] });
  assert.match(html, /Удаленная задача/);
  assert.match(html, /Превышено время/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
});

test("подключение планировщика вложено в маршрут настроек", () => {
  const main = readFileSync(new URL("../src/main.tsx", import.meta.url), "utf8");
  assert.match(main, /path="scheduler" element=\{canOpen\("scheduler"\)/);
});
