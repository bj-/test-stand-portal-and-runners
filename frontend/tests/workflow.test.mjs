import assert from "node:assert/strict";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { isAbsolute } from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { build } from "esbuild";

const bundle = await build({
  stdin: {
    contents: 'export * from "./pagination"; export * from "./stand-power"; export * from "./stand-energy"; export { StandContents } from "./stands"; export { SuiteTree } from "./suite-tree"; export { Markdown } from "./common";',
    resolveDir: fileURLToPath(new URL("../src/", import.meta.url)),
  },
  bundle: true, write: false, format: "esm", platform: "node", jsx: "automatic", loader: { ".css": "empty" },
  plugins: [{ name: "external-packages", setup(builder) {
    builder.onResolve({ filter: /^[^./]/ }, ({ path }) => isAbsolute(path) ? undefined : ({ path: import.meta.resolve(path), external: true }));
  } }],
});
const { PageLinks, StandState, standHealth, standStatus, StandEnergy, StandContents, Markdown, SuiteTree } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`
);
const render = (component, props) => renderToStaticMarkup(createElement(MemoryRouter, null, createElement(component, props)));

test("Значение в одной ячейке сохраняет ссылку, выделение и переносы GitLab", () => {
  const html = render(Markdown, { children: [
    "| Поле | Значение |", "|---|---|",
    "| Интерфейс | [Приложение](/app)<br>Логин: `demo`<br/>Пароль: `пример`<br />Роль: admin |",
    "| Окно | **Размер не важен.**<BR>В браузере 1366 × 768<br>В тесте 844 × 390 |",
  ].join("\n") });
  assert.equal(html.match(/<tr>/g)?.length, 3);
  assert.equal(html.match(/<td>/g)?.length, 4);
  assert.equal(html.match(/<br\s*\/?>/g)?.length, 5);
  assert.match(html, /<a href="\/app">Приложение<\/a><br/);
  assert.match(html, /<code>demo<\/code><br/);
  assert.match(html, /<strong>Размер не важен\.<\/strong><br/);
});

test("Вне ячейки, внутри кода, с атрибутами и в примерах HTML остается текстом", () => {
  const html = render(Markdown, { children: [
    "Текст<br>вне таблицы", "", "| Поле | Значение |", "|---|---|",
    "| Пример | `<br>` &lt;br&gt; <br class=\"other\"> <em>текст</em> |",
  ].join("\n") });
  assert.doesNotMatch(html, /<br\b|<em>/);
  assert.match(html, /<code>&lt;br&gt;<\/code>/);
  assert.equal(html.match(/&lt;br&gt;/g)?.length, 3);
});

test("Выделяется недоступный модуль, а результат набора остается в истории окружения", () => {
  const stand = {
    source: "yaml", name: "dev", jobs: [], actions: [], links: [], params: [], environments: ["Web"],
    health: { state: "limited", reasons: ["orders: HTTP 503"], checks: [
      { component: "orders", name: "API", ok: false },
      { component: "orders", name: "container", ok: true },
      { component: "users", name: "API", ok: true },
    ] },
    runs: [{ id: "run-1", env: "Web", suite: "regression", passed: 2, tests: 4, errors: 1, failed: 1, gate_failed: true }],
  };
  const content = () => render(StandContents, { stand, project: "ACME", me: { is_guest: true, permissions: [] } });
  const html = content();
  assert.match(html, /probe-failed"><strong>orders/);
  assert.match(html, /users<\/strong> отвечает/);
  assert.doesNotMatch(html, /Стенд не готов к работе/);
  const line = html.split('class="run-line"')[1].split("</li>")[0];
  assert.match(line, /Остановлен на стартовой проверке/);
  assert.match(line, /Прошло 2 из 4 · Не прошли 1 · Ошибки 1/);
  assert.match(line, /href="\/runs\/run-1"/);
  assert.doesNotMatch(line, /critical|warning|good/);
  stand.state = "stopped";
  assert.doesNotMatch(content(), /module-probes/);
});
const pages = (page, total) => render(PageLinks, { page, total, size: 50, label: "Прогоны", pageUrl: n => "/runs?q=web&page=" + n });

test("Переходы по номерам, крайние страницы и фильтр", () => {
  assert.equal(pages(1, 50), "");
  for (let n = 1; n <= 8; n++) {
    const html = pages(n, 392);
    assert.ok(html.includes('aria-current="page">' + n + '</strong>'));
    assert.equal(html.match(/aria-label="Страница /g)?.length, 7);
    assert.equal(html.includes('rel="prev"'), n !== 1);
    assert.equal(html.includes('rel="next"'), n !== 8);
  }
  const middle = pages(37, 5000);
  assert.ok(middle.includes("q=web&amp;page=100"));
  assert.ok(middle.includes("q=web&amp;page=1\""));
  assert.equal(middle.match(/page-gap/g)?.length, 2);
});

test("Статус и оформление учитывают сон, остановку и ошибку управления", () => {
  for (const [state, phase, text, tone] of [
    ["stopped", "stopped", "Остановлен", "inactive"], ["paused", "", "На паузе", "inactive"],
    ["stopped", "asleep", "Спит", "inactive"], ["ready", "error", "Ошибка", "broken"],
    ["ready", "ready", "не работает", "broken"],
  ]) {
    const stand = { state, energy: { phase }, health: { state: "broken" } };
    assert.equal(standHealth(stand), tone);
    assert.ok(render(StandState, { stand }).includes(text));
  }
});

test("Цвет карточки соответствует текстовой метке, включая переходные состояния", () => {
  for (const [state, phase, health, expected] of [
    ["ready", "ready", "ok", "good"], ["ready", "ready", "limited", "warning"],
    ["ready", "", "broken", "critical"], ["ready", "", "unknown", "muted"],
    ["paused", "", "ok", "muted"], ["stopped", "", "broken", "muted"],
    ["stopped", "asleep", "broken", "info"], ["ready", "sleeping", "ok", "warning"],
    ["stopped", "waking", "broken", "warning"], ["stopped", "error", "ok", "critical"],
  ]) {
    const stand = { state, energy: { phase }, health: { state: health } };
    assert.equal(standStatus(stand).tone, expected);
    assert.ok(render(StandState, { stand }).includes(`class="tag ${expected}"`));
  }
});

test("Энергосбережение отделяет режим и состояние, наблюдателю недоступны команды", () => {
  const energy = { enabled: true, minutes: 60, phase: "ready", activity: "2026-12-01T12:00:00Z", online: true, active: true };
  const html = render(StandEnergy, { stand: {}, energy });
  assert.match(html, /Сон через 60 мин простоя/);
  assert.match(html, /Стенд занят/);
  assert.doesNotMatch(html, /<button/);
  const admin = render(StandEnergy, { stand: {}, energy: { ...energy, can_edit: true, online: false } });
  assert.match(admin, /Шлюз не отвечает/);
  assert.match(admin, /Сохранить настройки/);
  assert.match(admin, /Разовые действия/);
});

test("Группы наборов и счетчики отражают выбор без потери обычных наборов", () => {
  const html = render(SuiteTree, {
    suites: [{path:"a",title:"Письмо"},{path:"b",title:"Сессия"},{path:"c",title:"Прочее"}],
    groups:{a:"Шаблоны",b:"Профиль"}, selected:["b"], toggleSuite:()=>{}
  });
  assert.match(html, /Профиль .*1\/1/);
  assert.match(html, /Шаблоны .*0\/1/);
  assert.match(html, /Другие наборы/);
  assert.match(html, /Найдено 3 из 3/);
  assert.match(html, /Только выбранные/);
});
