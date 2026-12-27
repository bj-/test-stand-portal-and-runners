import { useMemo, useState, type ReactNode } from "react";
import type { Suite } from "./api";

type Branch = { key: string; name: string; branches: Map<string, Branch>; leaves: Suite[]; paths: string[] };

function makeTree(suites: Suite[]) {
  const root: Branch = { key: "[]", name: "", branches: new Map(), leaves: [], paths: [] };
  const keys: string[] = [];
  for (const suite of suites) {
    const parts = suite.path.replace(/^suites\//, "").split("/");
    const path: string[] = [];
    let branch = root;
    for (const part of parts.slice(0, -1)) {
      path.push(part);
      if (!branch.branches.has(part)) {
        const key = JSON.stringify(path);
        branch.branches.set(part, { key, name: part, branches: new Map(), leaves: [], paths: [] });
        keys.push(key);
      }
      branch = branch.branches.get(part)!;
      branch.paths.push(suite.path);
    }
    branch.leaves.push(suite);
  }
  return { root, keys };
}

export function SuiteTree({ suites, selected, toggleSuite, groups = {} }: {
  suites: Suite[];
  selected: string[];
  toggleSuite: (path: string, checked: boolean) => void;
  groups?: Record<string,string>;
}) {
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState("order");
  const [onlySelected, setOnlySelected] = useState(false);
  const words = filter.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const narrowed = !!words.length || onlySelected;
  const group = (s: Suite) => groups[s.path] || (s.title ? "Другие наборы" : "Дополнительные наборы");
  const visible = suites.filter(s => {
    const text = [s.title, s.description, s.path, groups[s.path]].join(" ").toLowerCase();
    return (!onlySelected || selected.includes(s.path)) && words.every(word => text.includes(word));
  });
  const compare = (a: string, b: string) => a.localeCompare(b, "ru", { numeric: true, sensitivity: "base" });
  visible.sort((a,b) => {
    if (sort === "title") return compare(a.title || a.path,b.title || b.path) || compare(a.path,b.path);
    if (sort === "path") return compare(a.path,b.path);
    return (a.order ?? Infinity) - (b.order ?? Infinity) || compare(a.path,b.path);
  });
  const sections = new Map<string,Suite[]>();
  for (const s of visible) {
    const name = group(s);
    if (!sections.has(name)) sections.set(name,[]);
    sections.get(name)!.push(s);
  }
  function list(items: Suite[]) {
    return <ul className="curated-suites" aria-label="Основные наборы тестов">
      {items.map(suite => {
        const checked = selected.includes(suite.path);
        return <li key={suite.path}><label className="check test-option">
          <input type="checkbox" checked={checked} disabled={!checked && selected.length >= 20} onChange={e => toggleSuite(suite.path,e.target.checked)} />
          <span><strong>{suite.title || suite.path.split("/").pop()}{suite.destructive ? " · разрушающий" : ""}</strong>
            {suite.description && <span className="sub suite-description">{suite.description}</span>}
            <span className="sub suite-description">{suite.path}</span>
          </span>
        </label></li>;
      })}
    </ul>;
  }
  const grouped = Object.keys(groups).length > 0;
  const useFolders = !grouped && !narrowed && sort === "order";
  const extra = visible.filter(s => !s.title);
  const curated = visible.filter(s => s.title);
  return <>
    <div className="suite-controls">
      <label>Поиск наборов<input type="search" value={filter} placeholder="Название, описание, группа или путь"
        onChange={e => setFilter(e.target.value)} onKeyDown={e => {
          if (e.key === "Enter") e.preventDefault();
          if (e.key === "Escape") setFilter("");
        }} /></label>
      <label>Сортировка<select value={sort} onChange={e=>setSort(e.target.value)}>
        <option value="order">По порядку проекта</option><option value="title">По названию</option><option value="path">По пути</option>
      </select></label>
    </div>
    <div className="selection-actions">
      <span className="sub" role="status">Найдено {visible.length} из {suites.length}</span>
      <label className="check"><input type="checkbox" checked={onlySelected} onChange={e=>setOnlySelected(e.target.checked)} /> Только выбранные</label>
      {narrowed && <button type="button" className="secondary" onClick={()=>{setOnlySelected(false);setFilter("");}}>Сбросить фильтры</button>}
    </div>
    {!visible.length ? <p className="sub">{narrowed ? "Нет подходящих наборов." : "Доступных наборов нет."}</p>
    : grouped ? <div className="suite-sections">{[...sections].map(([name,items]) =>
      <details key={name + String(narrowed)} open={narrowed || undefined}>
        <summary>{name} <span className="tree-count">{items.filter(s=>selected.includes(s.path)).length}/{items.length}</span></summary>
        {list(items)}
      </details>)}</div>
    : !useFolders ? list(visible) : <>
      {!!curated.length && list(curated)}
      {extra.length > 0 && (curated.length ? <details className="additional-suites">
        <summary>Дополнительные наборы <span className="tree-count">{extra.filter(s=>selected.includes(s.path)).length}/{extra.length}</span></summary>
        <SuitePathTree suites={extra} selected={selected} toggleSuite={toggleSuite} />
      </details> : <SuitePathTree suites={extra} selected={selected} toggleSuite={toggleSuite} />)}
    </>}
  </>;
}

function SuitePathTree({ suites, selected, toggleSuite }: {
  suites: Suite[];
  selected: string[];
  toggleSuite: (path: string, checked: boolean) => void;
}) {
  const { root, keys } = useMemo(() => makeTree(suites), [suites]);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const selectedPaths = new Set(selected);
  const renderBranch = (branch: Branch): ReactNode => {
    const open = expanded.has(branch.key);
    const count = branch.paths.filter((path) => selectedPaths.has(path)).length;
    return <li key={branch.key}>
      <button type="button" className="tree-toggle" aria-expanded={open} onClick={() => setExpanded((previous) => {
        const next = new Set(previous);
        if (next.has(branch.key)) next.delete(branch.key); else next.add(branch.key);
        return next;
      })}><span aria-hidden="true">{open ? "▾" : "▸"}</span><span className="tree-name">{branch.name || "(пустое имя)"}</span><span className="tree-count">{count}/{branch.paths.length}</span></button>
      {open && renderChildren(branch)}
    </li>;
  };
  const renderChildren = (branch: Branch): ReactNode => <ul className="tree-children">
    {[...branch.branches.values()].map(renderBranch)}
    {branch.leaves.map((suite) => {
      const name = suite.path.split("/").pop() || suite.path;
      const checked = selectedPaths.has(suite.path);
      return <li key={suite.path}><label className="check test-option" title={suite.description}><input type="checkbox" checked={checked} disabled={!checked && selected.length >= 20} onChange={(e) => toggleSuite(suite.path, e.target.checked)} /><span>{name}{suite.destructive ? " · разрушающий" : ""}</span></label></li>;
    })}
  </ul>;
  return <>
    <div className="selection-actions"><button type="button" className="secondary" disabled={!keys.length} onClick={() => setExpanded(new Set(keys))}>Раскрыть всё</button><button type="button" className="secondary" disabled={!keys.length} onClick={() => setExpanded(new Set())}>Свернуть всё</button></div>
    <div className="test-list" aria-label="Наборы тестов">{suites.length ? renderChildren(root) : <p className="sub">Доступных наборов нет.</p>}</div>
  </>;
}
