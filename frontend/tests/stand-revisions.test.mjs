import assert from "node:assert/strict"
import { test } from "node:test"
import { fileURLToPath } from "node:url"
import { isAbsolute } from "node:path"
import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { build } from "esbuild"

const bundle = await build({
  stdin: {
    contents: 'export * from "./stand-revisions"\nexport { BuildInfo } from "./stands"',
    resolveDir: fileURLToPath(new URL("../src/", import.meta.url)),
  },
  bundle: true, write: false, format: "esm", platform: "node", jsx: "automatic", loader: { ".css": "empty" },
  plugins: [{ name: "external-packages", setup(builder) {
    builder.onResolve({ filter: /^[^./]/ }, ({ path }) => isAbsolute(path) ? undefined : ({ path: import.meta.resolve(path), external: true }))
  } }],
})
const { BranchRef, RevisionStatus, NewCommits, CommitRef, BuildInfo } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`)
const render = (component, props) => renderToStaticMarkup(createElement(component, props))
const status = revision => render(RevisionStatus, { revision })
const sha = "1234567890abcdef1234567890abcdef12345678"
const tip = "abcdef1234567890abcdef1234567890abcdef12"

test("различает актуальную ревизию, отставание и неизвестный результат", () => {
  const current = status({ has_new_commits: false })
  assert.match(current, /revision-status-current/)
  assert.match(current, /✓/)
  assert.match(current, /Актуально/)
  const behind = status({ has_new_commits: true, behind_count: 3 })
  assert.match(behind, /revision-status-behind/)
  assert.match(behind, /✕/)
  assert.match(behind, /\+3 коммита/)
  for (const revision of [{}, { has_new_commits: null }, { behind_count: 5 }]) {
    const html = status(revision)
    assert.match(html, /revision-status-unknown/)
    assert.match(html, /Нет сравнения/)
    assert.doesNotMatch(html, /✓|>Актуально<|revision-status-current/)
  }
})

test("число новых коммитов согласуется по-русски, ошибочное число не выдумывается", () => {
  for (const [count, word] of [[1, "коммит"], [2, "коммита"], [5, "коммитов"], [11, "коммитов"], [21, "коммит"], [22, "коммита"], [114, "коммитов"]]) {
    assert.match(status({ has_new_commits: true, behind_count: count }), new RegExp(`\\+${count} ${word}<`))
  }
  for (const count of [null, undefined, 0, -1, 1.5, NaN, Infinity]) {
    const html = status({ has_new_commits: true, behind_count: count })
    assert.match(html, /Есть новые/)
    assert.doesNotMatch(html, /\+\d|NaN|Infinity/)
  }
})

test("закрепление остается явным при каждом результате сравнения", () => {
  for (const changed of [true, false, null]) {
    const html = status({ revision_pinned: true, has_new_commits: changed, behind_count: 8 })
    assert.match(html, /Закреплено/)
    assert.match(html, /не означает необходимость обновления/)
    assert.match(html, changed === true ? /\+8 коммитов/ : changed === false ? /Актуально/ : /Нет сравнения/)
    if (changed === true) {
      assert.match(html, /revision-status-pinned/)
      assert.doesNotMatch(html, /✕|revision-status-behind/)
    }
  }
})

test("подсказка содержит фактическую ветку, SHA, источник и время проверки", () => {
  const revision = { ref: "feature/example", commit: sha, branch_tip: tip, revision_source: "origin", has_new_commits: true, behind_count: 2, revision_checked_at: "2026-12-01T10:20:30Z", commit_date: "2026-11-30T08:10:00Z" }
  const html = status(revision)
  for (const value of [revision.ref, sha, tip, revision.revision_checked_at, revision.commit_date, "локальная ссылка origin"]) assert.ok(html.includes(value), value)
  assert.match(html, /tabindex="0"/)
  assert.match(html, /aria-label=/)
  assert.doesNotMatch(status({ ref: sha, revision_checked_at: "invalid" }), /Ветка сравнения -|Invalid Date/)
  assert.match(status({ ref: sha }), /Ветка сравнения неизвестна/)
  assert.match(status({ revision_source: "remote" }), /Источник - удаленный репозиторий/)
  assert.match(status({ revision_source: "local" }), /Источник - локальная ветка/)
})

test("ветка сохраняет свое имя, SHA явно показывается как фиксация", () => {
  for (const ref of ["main", "release/2.0", "feature/" + "example-".repeat(30)]) {
    const html = render(BranchRef, { value: ref })
    assert.ok(html.includes(`title="${ref}"`))
    assert.ok(html.includes(`>${ref}</span>`))
    assert.doesNotMatch(html, /Фиксация/)
  }
  for (const ref of [sha, "abcdef1"]) {
    const html = render(BranchRef, { value: ref })
    assert.match(html, /Фиксация/)
    assert.ok(html.includes(`title="${ref}"`))
    assert.doesNotMatch(html, /revision-branch/)
  }
  assert.equal(render(BranchRef, {}), '<span class="sub">-</span>')
})

test("таблица карточки связывает статус с нужным компонентом", () => {
  const html = render(BuildInfo, { info: { components: [
    { name: "api", ref: "main", commit: sha, has_new_commits: true, behind_count: 4 },
    { name: "web", ref: "release", commit: tip, has_new_commits: false },
    { name: "sdk", ref: sha, commit: sha, revision_pinned: true },
  ] } })
  assert.match(html, /<th>Ветка<\/th><th>Коммит<\/th><th>Состояние<\/th>/)
  const rows = html.match(/<tr>[\s\S]*?<\/tr>/g)
  assert.match(rows.find(row => row.includes("<td>api</td>")), /revision-status-behind/)
  assert.match(rows.find(row => row.includes("<td>web</td>")), /revision-status-current/)
  const pinned = rows.find(row => row.includes("<td>sdk</td>"))
  assert.match(pinned, /Фиксация/)
  assert.match(pinned, /Закреплено/)
  assert.match(pinned, /revision-status-unknown/)
})

test("историческая отметка и защита ссылки на коммит сохраняются", () => {
  assert.match(render(NewCommits, { revision: { has_new_commits: true } }), /Есть новые коммиты/)
  assert.match(render(NewCommits, { revision: { has_new_commits: true, revision_source: "remote" } }), /удаленного репозитория/)
  assert.equal(render(NewCommits, { revision: { has_new_commits: null } }), "")
  for (const href of ["javascript:alert(1)", "https://user:secret@example.org/commit/x", "https://example.org/commit/x?q=y"]) {
    assert.doesNotMatch(render(CommitRef, { sha, href }), /<a /)
  }
  assert.match(render(CommitRef, { sha, href: `https://example.org/commit/${sha}` }), /<a /)
})
