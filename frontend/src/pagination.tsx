import { Link } from "react-router-dom";

export function PageLinks({ page, total, size, label, pageUrl }: {
  page: number; total: number; size: number; label: string; pageUrl: (n: number) => string;
}) {
  const last = Math.ceil(total / size);
  if (last <= 1) return null;
  const start = last <= 9 ? 2 : Math.max(2, Math.min(page - 2, last - 5));
  const end = last <= 9 ? last - 1 : Math.min(last - 1, start + 4);
  const pages = [1];
  for (let n = start === 3 ? 2 : start; n <= (end === last - 2 ? last - 1 : end); n++) pages.push(n);
  pages.push(last);

  return <nav className="page-links" aria-label={label} onClick={event => {
    if (!event.ctrlKey && !event.shiftKey && !event.metaKey && !event.altKey &&
        event.target instanceof Element && event.target.closest("a")) {
      window.scrollTo({ top: 0, behavior: "instant" });
    }
  }}>
    {page > 1 && <Link rel="prev" to={pageUrl(page - 1)}>← Новее</Link>}
    <span className="page-numbers">
      {pages.map((n, i) => <span key={n}>
        {i > 0 && n - pages[i - 1] > 1 && <span className="page-gap" aria-hidden="true">…</span>}
        {n === page ? <strong aria-current="page">{n}</strong>
          : <Link to={pageUrl(n)} aria-label={`Страница ${n}`}>{n}</Link>}
      </span>)}
    </span>
    {page < last && <Link rel="next" to={pageUrl(page + 1)}>Старее →</Link>}
  </nav>;
}
