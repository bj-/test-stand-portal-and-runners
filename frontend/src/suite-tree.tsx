import { useState, type ReactNode } from "react";
import type { Suite } from "./api";

type SuiteFolder = { name: string; path: string[]; suites: Suite[]; leaves: Suite[]; children: Map<string, SuiteFolder> };

function suiteFolders(suites: Suite[], skip: number) {
  const root: SuiteFolder = { name: "", path: [], suites, leaves: [], children: new Map() };
  for (const suite of suites) {
    const folders = suite.path.replace(/^suites\//, "").split("/").slice(skip, -1);
    let folder = root;
    for (const name of folders) {
      if (!folder.children.has(name)) folder.children.set(name, { name, path: [...folder.path, name], suites: [], leaves: [], children: new Map() });
      folder = folder.children.get(name)!;
      folder.suites.push(suite);
    }
    folder.leaves.push(suite);
  }
  return root;
}

export function suiteModules(suites: Suite[], groups: Record<string, string>) {
  const modules = new Map<string, { name: string; suites: Suite[]; groups: Map<string, Suite[]> }>();
  for (const suite of suites) {
    const parts = suite.path.replace(/^suites\//, "").split("/");
    const name = parts.length > 1 ? parts[0] : "";
    if (!modules.has(name)) modules.set(name, { name, suites: [], groups: new Map() });
    const module = modules.get(name)!;
    module.suites.push(suite);
    const group = groups[suite.path] || "";
    if (!module.groups.has(group)) module.groups.set(group, []);
    module.groups.get(group)!.push(suite);
  }
  return [...modules.values()];
}

export function SuiteTree({ suites, selected, toggleSuite, groups = {} }: {
  suites: Suite[];
  selected: string[];
  toggleSuite: (path: string, checked: boolean) => void;
  groups?: Record<string, string>;
}) {
  const [filter, setFilter] = useState("");
  const [sort, setSort] = useState("order");
  const [onlySelected, setOnlySelected] = useState(false);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const words = filter.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const narrowed = !!words.length || onlySelected;
  const visible = suites.filter(s => {
    const text = [s.title, s.description, s.path, groups[s.path]].join(" ").toLowerCase();
    return (!onlySelected || selected.includes(s.path)) && words.every(word => text.includes(word));
  });
  const compare = (a: string, b: string) => a.localeCompare(b, "ru", { numeric: true, sensitivity: "base" });
  visible.sort((a, b) => {
    if (sort === "title") return compare(a.title || a.path, b.title || b.path) || compare(a.path, b.path);
    if (sort === "path") return compare(a.path, b.path);
    return (a.order ?? Infinity) - (b.order ?? Infinity) || compare(a.path, b.path);
  });
  const modules = suiteModules(visible, groups);
  const moduleKey = (name: string) => JSON.stringify([name]);
  const groupKey = (module: string, name: string) => JSON.stringify([module, name]);
  const folderKey = (module: string, folder: SuiteFolder) => JSON.stringify([module, "folder", ...folder.path]);
  const folderKeys = (module: string, folder: SuiteFolder): string[] => [...folder.children.values()].flatMap(child => [folderKey(module, child), ...folderKeys(module, child)]);
  const branchKeys = modules.flatMap(module => [
    ...(module.name || modules.length > 1 ? [moduleKey(module.name)] : []),
    ...([...module.groups.keys()].some(Boolean) ? [...module.groups.keys()].map(name => groupKey(module.name, name))
      : folderKeys(module.name, suiteFolders(module.suites, module.name ? 1 : 0))),
  ]);
  const count = (items: Suite[]) => <span className="tree-count">{items.filter(s => selected.includes(s.path)).length}/{items.length}</span>;
  function branch(key: string, name: string, items: Suite[], children: ReactNode) {
    const open = narrowed || expanded.has(key);
    return <details key={key} open={open}>
      <summary onClick={event => {
        event.preventDefault();
        if (narrowed) return;
        setExpanded(previous => {
          const next = new Set(previous);
          if (next.has(key)) next.delete(key); else next.add(key);
          return next;
        });
      }}>{name} {count(items)}</summary>
      {children}
    </details>;
  }
  function list(items: Suite[]) {
    return <ul className="curated-suites" aria-label="Наборы тестов">
      {items.map(suite => {
        const checked = selected.includes(suite.path);
        return <li key={suite.path}><label className="check test-option">
          <input type="checkbox" checked={checked} disabled={!checked && selected.length >= 20} onChange={e => toggleSuite(suite.path, e.target.checked)} />
          <span><strong>{suite.title || suite.path.split("/").pop()}{suite.destructive ? " · разрушающий" : ""}</strong>
            {suite.description && <span className="sub suite-description">{suite.description}</span>}
            <span className="sub suite-description">{suite.path}</span>
          </span>
        </label></li>;
      })}
    </ul>;
  }
  function folders(module: string, folder: SuiteFolder): ReactNode {
    return <>
      {folder.leaves.length > 0 && list(folder.leaves)}
      {[...folder.children.values()].map(child => branch(folderKey(module, child), child.name, child.suites,
        <div className="suite-module-content">{folders(module, child)}</div>))}
    </>;
  }
  return <>
    <div className="suite-controls">
      <label>Поиск наборов<input type="search" value={filter} placeholder="Название, описание, модуль, группа или путь"
        onChange={e => setFilter(e.target.value)} onKeyDown={e => {
          if (e.key === "Enter") e.preventDefault();
          if (e.key === "Escape") setFilter("");
        }} /></label>
      <label>Сортировка<select value={sort} onChange={e => setSort(e.target.value)}>
        <option value="order">По порядку проекта</option><option value="title">По названию</option><option value="path">По пути</option>
      </select></label>
    </div>
    <div className="selection-actions">
      <span className="sub" role="status">Найдено {visible.length} из {suites.length}</span>
      <label className="check"><input type="checkbox" checked={onlySelected} onChange={e => setOnlySelected(e.target.checked)} /> Только выбранные</label>
      {narrowed && <button type="button" className="secondary" onClick={() => { setOnlySelected(false); setFilter(""); }}>Сбросить фильтры</button>}
      <button type="button" className="secondary" disabled={!branchKeys.length || narrowed} onClick={() => setExpanded(new Set(branchKeys))}>Раскрыть все</button>
      <button type="button" className="secondary" disabled={!branchKeys.length || narrowed} onClick={() => setExpanded(new Set())}>Свернуть все</button>
    </div>
    {!visible.length ? <p className="sub">{narrowed ? "Нет подходящих наборов." : "Доступных наборов нет."}</p>
      : <div className="suite-sections">{modules.map(module => {
        const grouped = [...module.groups.keys()].some(Boolean);
        const content = grouped ? [...module.groups].map(([name, items]) => branch(groupKey(module.name, name),
          name || (items.some(s => s.title) ? "Другие наборы" : "Дополнительные наборы"), items, list(items)))
          : folders(module.name, suiteFolders(module.suites, module.name ? 1 : 0));
        return module.name || modules.length > 1
          ? branch(moduleKey(module.name), module.name || "Без модуля", module.suites, <div className="suite-module-content">{content}</div>)
          : <div key="root">{content}</div>;
      })}</div>}
  </>;
}
