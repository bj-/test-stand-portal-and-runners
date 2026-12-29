import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { isAbsolute } from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { build } from "esbuild";

const bundle = await build({
  stdin: { contents: 'export * from "./job-launch"; export { DestructiveLaunchDialog } from "./jobs"; export { suiteModules, SuiteTree } from "./suite-tree";',
    resolveDir: fileURLToPath(new URL("../src/", import.meta.url)) },
  bundle: true, write: false, format: "esm", platform: "node", jsx: "automatic", loader: { ".css": "empty" },
  plugins: [{ name: "external-packages", setup(builder) {
    builder.onResolve({ filter: /^[^./]/ }, ({ path }) => isAbsolute(path) ? undefined : ({ path: import.meta.resolve(path), external: true }));
  } }],
});
const { launchPlan, DestructiveLaunchDialog, suiteModules, SuiteTree } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
const suite = (path, extra = {}) => ({ path, destructive: false, description: "", ...extra });
const request = (suites, extra = {}) => ({ project: "DEMO", env: "local", ref: "main", tags: ["smoke"], groups: ["sg-example"], destructive: false, suites, ...extra });
const item = (suite, destructive_count = 0, safe_count = 1, commit = "revision-1") => ({ suite, destructive_count, safe_count, commit });
const preview = (...suites) => ({ suites });
const render = (component, props) => renderToStaticMarkup(createElement(component, props));

test("частично сгруппированный проект показывает все модули и не смешивает одинаковые темы", () => {
  const suites = [
    ...Array.from({ length: 38 }, (_, i) => suite(`suites/Admin/${i}.yaml`)),
    ...Array.from({ length: 9 }, (_, i) => suite(`suites/Mobile/${i}.yaml`)),
    ...Array.from({ length: 14 }, (_, i) => suite(`suites/Devices/${i}.yaml`, { title: `Набор ${i}` })),
  ];
  const groups = Object.fromEntries(suites.filter(s => s.title).map((s, i) => [s.path, `Тема ${i % 4}`]));
  const modules = suiteModules(suites, groups);
  assert.deepEqual(modules.map(m => [m.name, m.suites.length, m.groups.size]), [["Admin", 38, 1], ["Mobile", 9, 1], ["Devices", 14, 4]]);
  const same = suiteModules([suite("suites/A/a.yaml"), suite("suites/B/b.yaml")], { "suites/A/a.yaml": "Одна тема", "suites/B/b.yaml": "Одна тема" });
  assert.equal(same.length, 2);
  assert.deepEqual(same.map(m => m.groups.get("Одна тема").map(s => s.path)), [["suites/A/a.yaml"], ["suites/B/b.yaml"]]);
  const html = render(SuiteTree, { suites, groups, selected: [suites[0].path], toggleSuite() {} });
  assert.match(html, /Admin <span class="tree-count">1\/38/);
  assert.match(html, /Mobile <span class="tree-count">0\/9/);
  assert.match(html, /Devices <span class="tree-count">0\/14/);
  assert.equal(html.match(/type="checkbox"/g).length, 62);
});

test("проекты без модулей и вложенные папки доступны, лимит сохраняет снятие выбранной отметки", () => {
  const suites = [suite("suites/root.yaml"), suite("suites/Module/Topic/nested.yaml")];
  const html = render(SuiteTree, { suites, groups: {}, selected: [suites[0].path], toggleSuite() {} });
  assert.match(html, /Без модуля/);
  assert.match(html, /Module <span/);
  assert.match(html, /Topic <span/);
  assert.match(html, /nested.yaml/);
  const single = render(SuiteTree, { suites: [suites[0]], selected: [], toggleSuite() {} });
  assert.match(single, /root.yaml/);
  assert.doesNotMatch(single, /Без модуля/);
  const many = Array.from({ length: 21 }, (_, i) => suite(`suites/M/${i}.yaml`));
  const limited = render(SuiteTree, { suites: many, selected: many.slice(0, 20).map(s => s.path), toggleSuite() {} });
  assert.equal(limited.match(/checked=""/g).length, 20);
  assert.match(limited, /type="checkbox" disabled=""/);
  assert.doesNotMatch(limited, /disabled="" checked=""/);
});

test("безопасный запуск исключает полностью разрушающие наборы и сохраняет точный выбор и фильтры", () => {
  const input = request([{ suite: "mixed", test_ids: ["one"], tests_commit: "revision-1" }, { suite: "danger" }, { suite: "filter", tests: ["substring"] }]);
  const original = structuredClone(input);
  const plan = launchPlan(input, preview(item("filter", 0, 2), item("mixed", 3, 1), item("danger", 4, 0)));
  assert.equal(plan.hasDestructive, true);
  assert.equal(plan.destructiveCount, 7);
  assert.deepEqual(plan.skipped, ["danger"]);
  assert.equal(plan.safe.destructive, false);
  assert.deepEqual(plan.safe.suites.map(s => s.suite), ["mixed", "filter"]);
  assert.deepEqual(plan.safe.suites[0].test_ids, ["one"]);
  assert.deepEqual(plan.safe.suites[1].tests, ["substring"]);
  assert.deepEqual(plan.safe.tags, input.tags);
  assert.deepEqual(plan.safe.groups, input.groups);
  assert.ok(plan.safe.suites.every(s => s.tests_commit === "revision-1"));
  assert.equal(plan.withDestructive.destructive, true);
  assert.deepEqual(plan.withDestructive.suites.map(s => s.suite), ["mixed", "danger", "filter"]);
  assert.deepEqual(input, original);
});

test("preview точного безопасного выбора не требует согласия из-за других тестов набора", () => {
  const plan = launchPlan(request([{ suite: "mixed", test_ids: ["safe-one"] }]), preview(item("mixed", 0, 1)));
  assert.equal(plan.hasDestructive, false);
  assert.equal(plan.safe.destructive, false);
  assert.deepEqual(plan.safe.suites, [{ suite: "mixed", test_ids: ["safe-one"], tests_commit: "revision-1" }]);
});

test("pytest и старые наборы различают неизвестный состав и заведомо разрушающий запуск", () => {
  const plan = launchPlan(request([{ suite: "pytest" }, { suite: "legacy" }, { suite: "only", only: "destructive" }]),
    preview(item("pytest", 0, null, null), item("legacy", null, null, null), item("only", null, 0, null)));
  assert.equal(plan.uncertain, true);
  assert.equal(plan.destructiveCount, null);
  assert.deepEqual(plan.skipped, ["only"]);
  assert.deepEqual(plan.safe.suites.map(s => s.suite), ["pytest", "legacy"]);
  assert.deepEqual(plan.withDestructive.suites[2], { suite: "only", only: "destructive" });
});

test("несовпадающий preview и изменившаяся ревизия останавливают запуск", () => {
  const input = request([{ suite: "one", tests_commit: "revision-1" }, { suite: "two" }]);
  for (const response of [preview(item("one")), preview(item("one"), item("other")), preview(item("one"), item("one")),
    preview(item("one", -1), item("two")), preview(item("one", 1, -1), item("two")),
    preview(item("one", 1.5), item("two")), preview(item("one", undefined, undefined, 1), item("two")),
    preview(item("one", 0, 1, "revision-2"), item("two"))]) {
    assert.throws(() => launchPlan(input, response));
  }
});

test("в диалоге главный безопасный вариант, риск блокировки и отмена, опасная кнопка требует права", () => {
  const plan = launchPlan(request([{ suite: "mixed" }, { suite: "danger" }]), preview(item("mixed", 1, 1), item("danger", 2, 0)));
  const props = { plan, busy: false, error: null, onChoose() {}, onClose() {} };
  const allowed = render(DestructiveLaunchDialog, { ...props, canDestroy: true });
  assert.match(allowed, /class="primary">Запустить без разрушающих/);
  assert.match(allowed, /могут заблокировать учетные записи/);
  assert.match(allowed, /будут пропущены целиком/);
  assert.match(allowed, /<li>danger<\/li>/);
  assert.match(allowed, /Запустить с разрушающими/);
  assert.match(allowed, /Отмена/);
  const denied = render(DestructiveLaunchDialog, { ...props, canDestroy: false });
  assert.doesNotMatch(denied, /Запустить с разрушающими/);
  assert.match(denied, /нет права/);
  assert.match(denied, /class="primary">Запустить без разрушающих/);
});

test("полностью разрушающий выбор не создает безопасных задач, неизвестный состав объяснен", () => {
  const plan = launchPlan(request([{ suite: "danger" }]), preview(item("danger", null, 0, null)));
  const props = { plan, canDestroy: false, busy: false, error: null, onChoose() {}, onClose() {} };
  assert.equal(plan.safe.suites.length, 0);
  const html = render(DestructiveLaunchDialog, props);
  assert.match(html, /нет безопасных тестов/);
  assert.match(html, /disabled="">Запустить без разрушающих/);
  const uncertain = launchPlan(request([{ suite: "legacy" }]), preview(item("legacy", null, null, null)));
  const legacy = render(DestructiveLaunchDialog, { ...props, plan: uncertain });
  assert.match(legacy, /Точный состав части наборов определить не удалось/);
  assert.doesNotMatch(legacy, /disabled="">Запустить без разрушающих/);
});
