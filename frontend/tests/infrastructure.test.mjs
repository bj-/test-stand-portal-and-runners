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

const source = readFileSync(new URL("../src/infrastructure-model.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } }).outputText;
const { buildCache, bytes, percent, snapshotStatus, remnantsLabel, resourcePressure, filterResources, groupResources, grafanaUrl, GRAFANA_PANELS, hostMetrics } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

// Render the production components with the same React instance as the test runner.
const bundle = await build({ stdin: { contents: 'export * from "./infrastructure"; export { PortalHeader } from "./navigation";', resolveDir: fileURLToPath(new URL("../src/", import.meta.url)) },
  bundle: true, write: false, format: "esm", platform: "node", jsx: "automatic", loader: { ".css": "empty" },
  plugins: [{ name: "external-packages", setup(builder) {
    builder.onResolve({ filter: /^[^./]|^@/ }, ({ path }) => isAbsolute(path) ? undefined : ({ path: import.meta.resolve(path), external: true }));
  } }],
});
const { BuildCacheSummary, HostTiles, InfrastructureOverview, PortalHeader } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
const host = { host_id: "docker-1", observed_at: "2026-12-14T10:00:00+00:00", stale: false, complete: true,
  cpu_percent: 20, memory_used_bytes: 20, memory_total_bytes: 100, disk_free_bytes: 80, disk_total_bytes: 100,
  candidate_count: 0, reclaimable_bytes: 0 };
const resource = (id, fields = {}) => ({ id, name: id, kind: "container", compose_project: null, service: null,
  state: "exited", health: null, image: null, size_bytes: null, in_use: false, stand_id: null, stand_name: null,
  project: null, classification: "unknown", reason: null, ...fields });
const render = (component, props) => renderToStaticMarkup(createElement(MemoryRouter, null, createElement(component, props)));

test("нулевой счетчик подтверждается только свежей полной проверкой", () => {
  assert.equal(remnantsLabel(host), "Остатков нет");
  for (const change of [{ stale: true }, { complete: false }, { observed_at: null }]) {
    assert.notEqual(remnantsLabel({ ...host, ...change }), "Остатков нет");
    assert.equal(snapshotStatus({ ...host, ...change }).fresh, false);
  }
  assert.notEqual(remnantsLabel(host, true), "Остатков нет");
  assert.equal(remnantsLabel({ ...host, candidate_count: null }), "Оценка недоступна");
  assert.equal(remnantsLabel({ ...host, candidate_count: 4 }), "4 по последней проверке");
});

test("пороги 85/95 применяются к CPU, занятой памяти и занятому диску", () => {
  assert.equal(resourcePressure(host).tone, "good");
  for (const metric of ["cpu_percent", "memory_used_bytes"]) {
    assert.equal(resourcePressure({ ...host, [metric]: 84.9 }).tone, "good");
    assert.equal(resourcePressure({ ...host, [metric]: 85 }).tone, "warning");
    assert.equal(resourcePressure({ ...host, [metric]: 94.9 }).tone, "warning");
    assert.equal(resourcePressure({ ...host, [metric]: 95 }).tone, "critical");
  }
  assert.equal(resourcePressure({ ...host, disk_free_bytes: 15 }).tone, "warning");
  assert.equal(resourcePressure({ ...host, disk_free_bytes: 5 }).tone, "critical");
  assert.match(resourcePressure({ ...host, cpu_percent: 99 }).label, /CPU 99 %/);
  assert.equal(resourcePressure({ ...host, cpu_percent: 99, stale: true }).tone, "warning");
  assert.equal(resourcePressure({ ...host, cpu_percent: null }).tone, "muted");
  assert.equal(resourcePressure({ ...host, memory_total_bytes: 0 }).tone, "muted");
});

test("отсутствующие показатели отличаются от нулевых и CPU контейнера не ограничен 100%", () => {
  assert.equal(bytes(null), "нет данных");
  assert.equal(bytes(0), "0 Б");
  assert.equal(bytes(1024), "1 КиБ");
  assert.equal(bytes(-1), "нет данных");
  assert.equal(percent(null), "нет данных");
  assert.equal(percent(0), "0 %");
  assert.equal(percent(230), "230 %");
});

test("фильтры объединяют остатки и расхождения, сохраняя неизвестных отдельно", () => {
  const resources = [resource("old", { classification: "candidate", compose_project: "demo-1" }),
    resource("running", { classification: "mismatch", state: "running" }), resource("external"),
    resource("saved", { kind: "volume", classification: "normal", stand_name: "Стенд А" })];
  const filters = { search: "", kind: "", state: "", classification: "attention" };
  assert.deepEqual(filterResources(resources, filters).map((r) => r.id), ["old", "running"]);
  assert.deepEqual(filterResources(resources, { ...filters, state: "running" }).map((r) => r.id), ["running"]);
  assert.deepEqual(filterResources(resources, { ...filters, search: " DEMO-1 " }).map((r) => r.id), ["old"]);
  assert.deepEqual(filterResources(resources, { ...filters, classification: "unknown" }).map((r) => r.id), ["external"]);
  assert.deepEqual(filterResources(resources, { ...filters, classification: "", kind: "volume", search: "стенд а" }).map((r) => r.id), ["saved"]);
});

test("группировка по ID не объединяет разные стенды с одинаковым именем", () => {
  const resources = [resource("a", { stand_id: "first", stand_name: "demo", compose_project: "one" }),
    resource("b", { stand_id: "second", stand_name: "demo", compose_project: "two" }), resource("c")];
  assert.equal(groupResources(resources, "stand").length, 3);
  assert.equal(groupResources(resources, "stand").at(-1).title, "Владелец неизвестен / вне портала");
  assert.deepEqual(groupResources(resources, "compose").map((g) => g.title), ["one", "two", "Без проекта Compose"]);
});

test("Grafana получает тот же хост и период; панели согласованы с дашбордом", () => {
  const direct = new URL(grafanaUrl("https://grafana.example.test", "host & / 1", "now-6h"));
  assert.equal(direct.pathname, "/d/portal-overview/portal-overview");
  assert.equal(direct.searchParams.get("var-host"), "host & / 1");
  assert.equal(direct.searchParams.get("from"), "now-6h");
  assert.equal(direct.searchParams.get("orgId"), "1");
  assert.deepEqual(GRAFANA_PANELS.map((panel) => panel.id), [1, 2, 3, 4, 7]);
  assert.equal(GRAFANA_PANELS.at(-1).title, "Кеш сборки Docker");
  for (const panel of [1, 2, 3, 4, 7]) {
    const iframe = new URL(grafanaUrl("https://grafana.example.test/", "host", "now-24h", panel));
    assert.equal(iframe.pathname, "/d-solo/portal-overview/portal-overview");
    assert.equal(iframe.searchParams.get("panelId"), String(panel));
    assert.equal(iframe.searchParams.get("to"), "now");
  }
  assert.equal(new URL(grafanaUrl("https://portal.example.test/monitor/grafana/", "host", "now-1h", 1)).pathname,
    "/monitor/grafana/d-solo/portal-overview/portal-overview");
  for (const base of [null, "javascript:alert(1)", "not a URL", "https://user:password@grafana.test"]) assert.equal(grafanaUrl(base, "host", "now-1h"), null);
});

test("карточки администратора ведут к хосту и фильтру, остальным раскрывают графики", () => {
  const admin = render(HostTiles, { host, admin: true });
  assert.match(admin, /href="\/infrastructure\?host=docker-1"/);
  assert.match(admin, /href="\/infrastructure\?host=docker-1&amp;classification=attention"/);
  const viewer = render(HostTiles, { host, admin: false });
  assert.equal((viewer.match(/<button /g) || []).length, 4);
  assert.doesNotMatch(viewer, /href="\/infrastructure/);
  assert.match(viewer, /aria-controls="overview-infrastructure-graphs"/);
  assert.doesNotMatch(viewer, /<iframe/);
});

test("карточки показывают недостоверность и индивидуальные превышения", () => {
  const failed = render(HostTiles, { host, failed: true });
  assert.doesNotMatch(failed, /Остатков нет/);
  assert.match(failed, /Не удалось обновить/);
  const partial = render(HostTiles, { host: { ...host, complete: false } });
  assert.match(partial, /Неполная проверка/);
  assert.doesNotMatch(partial, /Остатков нет/);
  const high = render(HostTiles, { host: { ...host, cpu_percent: 99 } });
  assert.match(high, /infra-tile critical/);
  assert.match(high, /Критический уровень/);
});

test("начальная загрузка мониторинга компактна и не загружает Grafana", () => {
  const html = render(InfrastructureOverview, { admin: false });
  assert.match(html, /infra-compact/);
  assert.doesNotMatch(html, /<iframe|\/infrastructure/);
});

test("кеш сохраняет ноль, а старые кадры и недостоверные размеры показывают нет данных", () => {
  assert.equal(buildCache(host).available, false);
  assert.equal(buildCache(host).size, "нет данных");
  const empty = { ...host, build_cache_bytes: 0, build_cache_reclaimable_bytes: 0, build_cache_observed_at: host.observed_at };
  assert.equal(buildCache(empty).available, true);
  assert.equal(buildCache(empty).size, "0 Б");
  assert.equal(buildCache(empty).reclaimable, "0 Б");
  assert.equal(buildCache({ ...empty, build_cache_bytes: null, build_cache_reclaimable_bytes: null }).available, false);
  assert.equal(buildCache({ ...empty, stale: true, complete: false }).available, true);
});

test("кеш отдельно от остатков: свой снимок, размеры не суммируются", () => {
  const data = { ...host, reclaimable_bytes: 1024, candidate_count: 3, build_cache_bytes: 4096,
    build_cache_reclaimable_bytes: 2048, build_cache_observed_at: "2026-12-14T09:59:00+00:00" };
  const html = render(BuildCacheSummary, { host: data });
  assert.match(html, /Всего: 4 КиБ/);
  assert.match(html, /Потенциально освобождаемо: 2 КиБ/);
  assert.match(html, /dateTime="2026-12-14T09:59:00\+00:00"/);
  assert.match(html, /объемы не суммируются/);
  assert.doesNotMatch(html, /3 КиБ|3 по последней проверке/);
  const tiles = render(HostTiles, { host: data });
  assert.match(tiles, /Кеш сборки Docker/);
  assert.match(tiles, /Нужна проверка/);
  const unavailable = render(BuildCacheSummary, { host: { ...data, build_cache_bytes: null, build_cache_reclaimable_bytes: null } });
  assert.match(unavailable, /Свежая проверка кеша недоступна/);
  assert.doesNotMatch(unavailable, /Всего: 0/);
  assert.match(render(BuildCacheSummary, { host: data, failed: true }), /не удалось обновить/);
});

test("Test System сохранен для всех ролей, инфраструктура видна только администратору", () => {
  for (const role of ["admin", "tester", "developer", "viewer", "guest"]) {
    const html = render(PortalHeader, { me: { name: role, role, is_guest: role === "guest", permissions: [] }, hasSettings: role === "admin", signOut() {} });
    assert.match(html, /href="\/test-system"/);
    assert.equal(html.includes('href="/infrastructure"'), role === "admin");
    assert.match(html, /href="\/stands"/);
  }
});

test("четыре карточки независимы по цвету; три тахометра, нет свежих данных серые", () => {
  const data = { ...host, memory_used_bytes: 85, disk_free_bytes: 5, candidate_count: 1, reclaimable_bytes: 1024 };
  assert.deepEqual(hostMetrics(data).map((metric) => metric.tone), ["good", "warning", "critical"]);
  assert.deepEqual(hostMetrics({ ...data, stale: true }).map((metric) => metric.tone), ["muted", "muted", "muted"]);
  const html = render(HostTiles, { host: data, admin: true, detail: true });
  assert.equal((html.match(/class="infra-gauge"/g) || []).length, 3);
  assert.equal((html.match(/class="infra-tile /g) || []).length, 4);
  assert.equal((html.match(/<button /g) || []).length, 3);
  assert.match(html, /infra-tile serious/);
  assert.match(html, /1 КиБ/);
  assert.match(html, /aria-controls="infrastructure-graphs"/);
  assert.match(html, /stroke-linecap|infra-gauge-fill/);
  assert.match(html, /x="100" y="90" text-anchor="middle"/);
});
