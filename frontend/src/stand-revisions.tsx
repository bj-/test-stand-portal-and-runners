import "./stand-revisions.css"

export type RevisionInfo = {
  ref?: string | null
  commit?: string | null
  behind_count?: number | null
  branch_tip?: string | null
  revision_pinned?: boolean
  commit_date?: string | null;
  commit_url?: string | null;
  has_new_commits?: boolean | null;
  revision_source?: "local" | "origin" | "remote" | null
  revision_checked_at?: string | null;
};

function isCommitHash(value?: string | null) {
  return !!value && /^[0-9a-f]{7,64}$/i.test(value)
}

export function BranchRef({ value }: { value?: string | null }) {
  if (!value) return <span className="sub">-</span>
  if (isCommitHash(value)) return <span className="revision-fixed">Фиксация <CommitRef sha={value} /></span>
  return <span className="revision-branch" title={value}>{value}</span>
}

function commitCount(count: number) {
  const mod10 = count % 10
  const mod100 = count % 100
  const word = mod10 === 1 && mod100 !== 11 ? "коммит" : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14) ? "коммита" : "коммитов"
  return `+${count} ${word}`
}

export function RevisionStatus({ revision }: { revision: RevisionInfo }) {
  const changed = revision.has_new_commits
  const pinned = revision.revision_pinned === true
  const count = revision.behind_count
  const hasCount = typeof count === "number" && Number.isSafeInteger(count) && count > 0
  const status = changed === true ? (hasCount ? commitCount(count) : "Есть новые") : changed === false ? "Актуально" : "Нет сравнения"
  const tone = changed === true ? (pinned ? "pinned" : "behind") : changed === false ? "current" : "unknown"
  const icon = changed === true ? (pinned ? "•" : "✕") : changed === false ? "✓" : "−"
  const checked = revision.revision_checked_at ? new Date(revision.revision_checked_at) : null
  const committed = revision.commit_date ? new Date(revision.commit_date) : null
  const branch = revision.ref && !isCommitHash(revision.ref) ? revision.ref : null
  const details = [
    pinned ? "Ревизия закреплена. Расхождение с веткой не означает необходимость обновления." : "Сравнение установленного коммита с наблюдаемой вершиной ветки.",
    changed === true ? (hasCount ? `В ветке ${commitCount(count).slice(1)} после установленной ревизии.` : "В ветке есть новые коммиты после установленной ревизии.") : changed === false ? "Установленная ревизия совпадает с наблюдаемой вершиной ветки." : "Сравнение недоступно. Актуальность не подтверждена.",
    branch ? `Ветка сравнения - ${branch}` : "Ветка сравнения неизвестна",
    revision.commit ? `Установленный SHA - ${revision.commit}` : "Установленный SHA неизвестен",
    committed && Number.isFinite(committed.getTime()) ? `Дата коммита - ${committed.toLocaleString("ru-RU")} (${revision.commit_date})` : "Дата коммита неизвестна",
    revision.branch_tip ? `Вершина ветки - ${revision.branch_tip}` : "Вершина ветки неизвестна",
    revision.revision_source === "remote" ? "Источник - удаленный репозиторий" : revision.revision_source === "origin" ? "Источник - локальная ссылка origin" : revision.revision_source === "local" ? "Источник - локальная ветка" : "Источник сравнения неизвестен",
    checked && Number.isFinite(checked.getTime()) ? `Проверено ${checked.toLocaleString("ru-RU")} (${revision.revision_checked_at})` : "Время проверки неизвестно",
  ].join("\n")
  return <span className={`revision-status revision-status-${tone}`} tabIndex={0} title={details} aria-label={`${pinned ? "Закреплено. " : ""}${status}. ${details}`}>
    <span className="revision-status-icon" aria-hidden="true">{icon}</span>
    <span>{pinned ? <>Закреплено<small>{status}</small></> : status}</span>
  </span>
}

export function CommitRef({ sha, href, subject }: { sha?: string | null; href?: string | null; subject?: string }) {
  if (!sha) return <>-</>;
  const label = sha.length > 13 ? `${sha.slice(0, 7)}..${sha.slice(-4)}` : sha;
  const title = subject ? `${sha}\n${subject}` : sha;
  let safeHref: string | null = null;
  try {
    // Literal HTTPS only; reject credentials, whitespace and browser-normalized
    // backslashes so legacy metadata cannot turn this into an unsafe URL.
    if (href && /^https:\/\//i.test(href) && !/[\s\\\u0000-\u001f\u007f]/.test(href)) {
      const url = new URL(href);
      if (url.protocol === "https:" && url.hostname && !url.username && !url.password && !url.search && !url.hash)
        safeHref = url.href;
    }
  } catch { /* Unavailable or unsafe source remains plain text. */ }
  return safeHref
    ? <a href={safeHref} target="_blank" rel="noreferrer" title={title}><code>{label}</code></a>
    : <code title={title}>{label}</code>;
}

export function CommitDate({ value }: { value?: string | null }) {
  const date = value ? new Date(value) : null;
  return date && Number.isFinite(date.getTime())
    ? <time dateTime={value!} title={value!}>{date.toLocaleString("ru-RU")}</time>
    : <>-</>;
}

export function NewCommits({ revision }: { revision: RevisionInfo }) {
  if (revision.has_new_commits !== true) return null;
  const source = revision.revision_source === "remote" ? "удаленного репозитория" : revision.revision_source === "origin" ? "локальной ссылки origin" : "локальной ветки"
  const checked = revision.revision_checked_at ? new Date(revision.revision_checked_at).toLocaleString("ru-RU") : "неизвестно";
  return <span className="tag warning" title={`Есть новые коммиты по наблюдаемой вершине ${source}. Проверено ${checked}.`}>Есть новые коммиты</span>
}
