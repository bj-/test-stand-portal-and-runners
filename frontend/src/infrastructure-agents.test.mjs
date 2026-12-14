import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { isAbsolute } from "node:path";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { build } from "esbuild";
import ts from "typescript";

const moduleUrl = (path) => `data:text/javascript;base64,${Buffer.from(ts.transpileModule(readFileSync(new URL(path, import.meta.url), "utf8"), {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
}).outputText).toString("base64")}`;
const { AGENT_STATES, agentHasProblem, summarizeAgents, agentProblemKey, agentDisclosureOpen, agentRunningFor, agentStateLabel } = await import(moduleUrl("./infrastructure-agents-model.ts"));
const { GRAFANA_PANELS, GRAFANA_AGENT_PANEL, grafanaUrl } = await import(moduleUrl("./infrastructure-model.ts"));
const bundle = await build({ stdin: { contents: 'export * from "./infrastructure-agents"; export * from "./job-wait";', resolveDir: fileURLToPath(new URL("./", import.meta.url)) },
  bundle: true, write: false, format: "esm", platform: "node", jsx: "automatic", loader: { ".css": "empty" },
  plugins: [{ name: "external-packages", setup(builder) {
    builder.onResolve({ filter: /^[^./]|^@/ }, ({ path }) => isAbsolute(path) ? undefined : ({ path: import.meta.resolve(path), external: true }));
  } }],
});
const { InfrastructureAgents, AgentCard, JobWaitReason } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
const agent = (state = "idle", fields = {}) => ({ id: "worker", name: "Windows runner", state, last_seen: "2026-12-14T10:00:00Z",
  started_at: "2026-12-14T09:00:00Z", version: "0.14.0", running_jobs: [], waiting_jobs: [], running_count: 0, waiting_count: 0, ...fields });
const render = (component, props) => renderToStaticMarkup(createElement(MemoryRouter, null, createElement(component, props)));

test("агенты: все пять состояний имеют текст; занятость не считается сбоем", () => {
  for (const state of ["idle", "busy", "stale", "offline", "disabled"]) {
    const html = render(AgentCard, { agent: agent(state), admin: false });
    assert.match(html, new RegExp(`infra-agent-card ${state}`));
    assert.ok(html.includes(AGENT_STATES[state].label));
  }
  assert.equal(agentHasProblem(agent("busy")), false);
  assert.equal(agentHasProblem(agent("disabled")), false);
  assert.equal(agentHasProblem(agent("disabled", { waiting_count: 1 })), true);
  const summary = summarizeAgents([agent(), agent("busy"), agent("offline"), agent("disabled")]);
  assert.deepEqual([summary.total, summary.available, summary.busy, summary.disabled, summary.problems.length], [4, 2, 1, 1, 1]);
});

test("на Обзоре здоровые агенты свернуты, проблемы открываются, в Инфраструктуре раскрыты", () => {
  const healthy = render(InfrastructureAgents, { agents: [agent()] });
  assert.match(healthy, /aria-expanded="false"/);
  assert.doesNotMatch(healthy, /infra-agent-card /);
  assert.match(render(InfrastructureAgents, { agents: [agent()], expanded: true }), /infra-agent-card idle/);
  const problem = render(InfrastructureAgents, { agents: [agent("offline", { waiting_count: 1, waiting_jobs: [5269180] })], admin: true });
  assert.match(problem, /aria-expanded="true"/);
  assert.match(problem, /infra-agent-alerts/);
  assert.match(problem, /Windows runner/);
  assert.match(problem, /href="\/jobs\/5269180"/);
});

test("ручное сворачивание переживает повторный опрос, новый инцидент открывает блок", () => {
  const agents = [agent("stale")];
  const problem = agentProblemKey(agents);
  const choice = { problem, open: false };
  assert.equal(agentDisclosureOpen(problem, false, null), true);
  assert.equal(agentDisclosureOpen(agentProblemKey([agent("stale", { last_seen: "2026-12-14T10:20:00Z", waiting_count: 5 })]), false, choice), false);
  assert.equal(agentDisclosureOpen(problem, true, choice), false);
  assert.equal(agentDisclosureOpen(agentProblemKey([agent("offline")]), false, choice), true);
  assert.equal(agentDisclosureOpen("", false, null), false);
  assert.equal(agentDisclosureOpen("", false, { problem: "", open: true }), true);
  assert.equal(agentProblemKey([agent("offline"), agent("stale", { id: "second" })]), agentProblemKey([agent("stale", { id: "second" }), agent("offline")]));
});

test("гостю и неадминистратору не показываются номера и ссылки чужих заданий даже из ошибочного payload", () => {
  const agents = [agent("offline", { running_jobs: [8217654], waiting_jobs: [5269180], running_count: 1, waiting_count: 1 })];
  const html = render(InfrastructureAgents, { agents, admin: false, expanded: true });
  assert.doesNotMatch(html, /8217654|5269180|\/jobs\//);
  assert.match(html, /В работе: 1/);
  assert.match(html, /В очереди: 1/);
});

test("старый API и пустой список дают компактное состояние; неизвестные версия и время не выдумываются", () => {
  assert.match(render(InfrastructureAgents, {}), /Данные об агентах недоступны/);
  assert.match(render(InfrastructureAgents, { agents: [] }), /Агенты не подключены/);
  const html = render(AgentCard, { agent: agent("offline", { last_seen: null, version: null, started_at: null }), admin: false });
  assert.match(html, /еще не получен/);
  assert.match(html, /неизвестна/);
  assert.doesNotMatch(html, /Запущен:/);
});

test("причина ожидания относится только к очереди и совместима с API без нового поля", () => {
  assert.match(render(JobWaitReason, { job: { status: "queued", wait_reason: "  Агент не отвечает  " } }), /Агент не отвечает/);
  assert.equal(render(JobWaitReason, { job: { status: "running", wait_reason: "Устаревшее ожидание" } }), "");
  assert.equal(render(JobWaitReason, { job: { status: "queued" } }), "");
  assert.match(render(JobWaitReason, { job: { status: "queued", wait_reason: null }, fallback: true }), /Ждет свободного агента/);
  assert.doesNotMatch(render(JobWaitReason, { job: { status: "queued", wait_reason: "<script>alert(1)</script>" } }), /<script>/);
});

test("шестой график доступности агентов использует panelId8 и тот же хост и период", () => {
  assert.deepEqual([...GRAFANA_PANELS, GRAFANA_AGENT_PANEL].map((panel) => panel.id), [1, 2, 3, 4, 7, 8]);
  assert.equal(GRAFANA_AGENT_PANEL.title, "Доступность агентов");
  const url = new URL(grafanaUrl("https://grafana.example.test", "demo-host", "now-24h", GRAFANA_AGENT_PANEL.id));
  assert.equal(url.searchParams.get("panelId"), "8");
  assert.equal(url.searchParams.get("var-host"), "demo-host");
  assert.equal(url.searchParams.get("from"), "now-24h");
});

test("длительность busy пересчитывается от started_at, idle службы обозначаются В сети", () => {
  const busy = agent("busy", { started_at: "2026-12-14T10:00:00Z" });
  assert.equal(agentRunningFor(busy, Date.parse("2026-12-14T10:02:30Z")), "2 мин 30 с");
  assert.equal(agentRunningFor(busy, Date.parse("2026-12-14T11:02:30Z")), "1 ч 2 мин");
  assert.equal(agentRunningFor(busy, Date.parse("2026-12-14T09:59:59Z")), "0 с");
  assert.equal(agentRunningFor(agent()), null);
  assert.equal(agentRunningFor({ ...busy, started_at: "invalid" }), null);
  assert.match(render(AgentCard, { agent: busy, admin: false }), /Выполняется /);
  for (const id of ["updater", "docker-monitor"]) {
    assert.equal(agentStateLabel(agent("idle", { id })), "В сети");
    assert.match(render(AgentCard, { agent: agent("idle", { id }), admin: false }), /В сети/);
  }
  assert.equal(agentStateLabel(agent()), "Свободен");
  assert.equal(agentStateLabel(agent("offline", { id: "updater" })), "Нет связи");
});
