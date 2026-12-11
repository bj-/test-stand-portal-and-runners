import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { getText, sendJson } from "./api";
import "./test-system.css";

const base = "/api/test-system";
const editorUrl = base + "/editor/?embed=1&proto=json&spin=1&offline=1&pwa=0&lang=ru&libraries=1&keepmodified=1";

type EditorMessage = { event?: unknown; xml?: unknown; exit?: unknown };

function readMessage(data: unknown): EditorMessage | null {
  try {
    const message: unknown = typeof data === "string" ? JSON.parse(data) : data;
    return message !== null && typeof message === "object" ? message as EditorMessage : null;
  } catch {
    return null;
  }
}

function TestSystemEditor({ xml, onExit }: { xml: string; onExit: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const frame = useRef<HTMLIFrameElement>(null);
  const exportTimeout = useRef<number | undefined>(undefined);
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("Открываем редактор…");
  const [error, setError] = useState("");
  const post = useCallback((message: object) =>
    frame.current?.contentWindow?.postMessage(JSON.stringify(message), window.location.origin), []);

  useLayoutEffect(() => {
    const editor = dialog.current;
    editor?.showModal();
    return () => editor?.close();
  }, []);

  useEffect(() => {
    let mounted = true;
    let saving = false;
    let exitAfterSave = false;
    const origin = window.location.origin;

    async function save(source: string, close: boolean) {
      if (saving) return;
      saving = true;
      exitAfterSave = close;
      setBusy(true);
      setError("");
      setStatus("Сохранение…");
      post({ action: "spinner", show: true, message: "Сохранение…" });
      try {
        await sendJson(base + "/diagram", "PUT", { xml: source });
        if (!mounted) return;
        post({ action: "status", message: "Схема сохранена", modified: false });
        setStatus("Схема сохранена");
        if (exitAfterSave) onExit();
      } catch (failure: unknown) {
        if (!mounted) return;
        post({ action: "status", message: "Изменения не сохранены", modified: true });
        setStatus("");
        setError(failure instanceof Error ? failure.message : "Не удалось сохранить схему");
      } finally {
        saving = false;
        exitAfterSave = false;
        if (mounted) {
          setBusy(false);
          post({ action: "spinner", show: false });
        }
      }
    }

    function onMessage(event: MessageEvent<unknown>) {
      if (event.origin !== origin || event.source !== frame.current?.contentWindow) return;
      const data = readMessage(event.data);
      if (data?.event === "init") {
        post({ action: "load", xml, autosave: 0, title: "Test System", saveAndExit: 0 });
      } else if (data?.event === "load") {
        setReady(true);
        setStatus("");
      } else if (data?.event === "export" && exportTimeout.current !== undefined) {
        window.clearTimeout(exportTimeout.current);
        exportTimeout.current = undefined;
        if (typeof data.xml === "string") void save(data.xml, true);
        else {
          setBusy(false);
          setStatus("");
          setError("Редактор не вернул схему. Повторите сохранение.");
        }
      } else if (data?.event === "save" && typeof data.xml === "string" && exportTimeout.current === undefined) {
        void save(data.xml, data.exit === true);
      } else if (data?.event === "exit") {
        if (saving) exitAfterSave = true;
        else if (exportTimeout.current === undefined) onExit();
      }
    }

    window.addEventListener("message", onMessage);
    return () => {
      mounted = false;
      window.clearTimeout(exportTimeout.current);
      exportTimeout.current = undefined;
      window.removeEventListener("message", onMessage);
    };
  }, [xml, onExit, post]);

  function saveAndReturn() {
    setBusy(true);
    setError("");
    setStatus("Сохранение…");
    exportTimeout.current = window.setTimeout(() => {
      exportTimeout.current = undefined;
      setBusy(false);
      setStatus("");
      setError("Редактор не вернул схему. Повторите сохранение.");
    }, 15000);
    post({ action: "export", format: "xml" });
  }

  return <dialog ref={dialog} className="test-system-editor" aria-label="Редактирование Test System"
    onCancel={(event) => event.preventDefault()}>
    <div className="test-system-editor-actions">
      <button type="button" className="primary" disabled={!ready || busy} onClick={saveAndReturn}>Сохранить</button>
      <button type="button" disabled={busy} onClick={onExit}>Не сохранять</button>
      {status && <span className="test-system-editor-status" role="status">{status}</span>}
      {error && <span className="test-system-editor-error" role="alert">{error}</span>}
    </div>
    <iframe ref={frame} className="test-system-editor-frame" title="Редактор Test System" src={editorUrl}
      sandbox="allow-scripts allow-same-origin allow-downloads" referrerPolicy="same-origin" />
  </dialog>;
}

export function TestSystemPage({ canEdit }: { canEdit: boolean }) {
  const [source, setSource] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const exitEditor = useCallback(() => setSource(null), []);
  const editing = canEdit && source !== null;

  async function openEditor() {
    setError("");
    setLoading(true);
    try {
      setSource(await getText(base + "/diagram"));
    } catch (failure: unknown) {
      setError(failure instanceof Error ? failure.message : "Не удалось открыть схему");
    } finally {
      setLoading(false);
    }
  }

  return <section className="test-system-page">
    <div className="test-system-heading">
      <div>
        <h1>Test System</h1>
        <p className="test-system-hint">Архитектура системы управления тестированием</p>
      </div>
      {canEdit && !editing && <button className="primary" disabled={loading} onClick={() => void openEditor()}>
        {loading ? "Открываем…" : "Редактировать схему"}
      </button>}
    </div>
    {error && <p className="message error" role="alert">{error}</p>}
    {editing ? <TestSystemEditor xml={source} onExit={exitEditor} /> :
      <iframe className="test-system-frame" title="Просмотр Test System" src={base + "/view"}
        sandbox="allow-scripts allow-same-origin" referrerPolicy="same-origin" />}
  </section>;
}
