export type RevisionInfo = {
  commit_date?: string | null;
  commit_url?: string | null;
  has_new_commits?: boolean | null;
  revision_source?: "local" | "origin" | null;
  revision_checked_at?: string | null;
};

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
  const source = revision.revision_source === "origin" ? "локальной ссылки origin" : "локальной ветки";
  const checked = revision.revision_checked_at ? new Date(revision.revision_checked_at).toLocaleString("ru-RU") : "неизвестно";
  return <span className="tag warning" title={`Есть новые коммиты по наблюдаемой вершине ${source}. Проверено: ${checked}. Ссылки читаются из настроенного клона; сетевое обновление при просмотре не выполняется.`}>Есть новые коммиты</span>;
}
