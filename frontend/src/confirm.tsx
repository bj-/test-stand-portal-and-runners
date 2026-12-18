import { useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";

export function Modal({ title, className = "", busy = false, onClose, children }: {
  title: string; className?: string; busy?: boolean; onClose: () => void; children: ReactNode;
}) {
  const box = useRef<HTMLDialogElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const titleId = useId();
  useLayoutEffect(() => {
    const dialog = box.current!;
    dialog.showModal();
    heading.current?.focus();
    return () => dialog.close();
  }, []);
  return <dialog className="modal-backdrop" ref={box} aria-labelledby={titleId}
    onCancel={event => { event.preventDefault(); if (!busy) onClose(); }}
    onClick={event => { if (event.target === event.currentTarget && !busy) onClose(); }}>
    <div className={`modal ${className}`}>
      <header><h2 id={titleId} tabIndex={-1} ref={heading}>{title}</h2></header>
      {children}
    </div>
  </dialog>;
}

export type Consequences = { what: string[]; risks: string[] };

/**
 * Подтверждение действия: что будет сделано, чем грозит, осмысленное согласие.
 * Кнопка доступна только после отметки «понимаю» и, для необратимых действий, ввода контрольного слова.
 */
export function ConfirmDialog({ title, info, confirmWord, confirmLabel = "Подтвердить", danger, children, onConfirm, onClose }: {
  title: string;
  info: Consequences;
  confirmWord?: string; // необратимое действие: ввести, например, название стенда
  confirmLabel?: string;
  danger?: boolean;
  children?: ReactNode; // дополнительные поля, например параметры пересборки
  onConfirm: () => Promise<unknown> | void;
  onClose: () => void;
}) {
  const [understood, setUnderstood] = useState(false);
  const [word, setWord] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = understood && (!confirmWord || word.trim() === confirmWord) && !busy;
  const confirm = () => {
    if (!ready) return;
    setBusy(true);
    setError(null);
    Promise.resolve().then(onConfirm)
      .catch((e: Error) => setError(e.message))
      .finally(() => setBusy(false));
  };

  return (
    <Modal title={title} className={danger ? "danger" : ""} busy={busy} onClose={onClose}>
        <div className="modal-body">
          {children}
          <section>
            <h3>Что будет сделано</h3>
            <ul>{info.what.map((line) => <li key={line}>{line}</li>)}</ul>
          </section>
          <section className="risks">
            <h3>Чем это грозит</h3>
            <ul>{info.risks.map((line) => <li key={line}>{line}</li>)}</ul>
          </section>
          <label className="check">
            <input type="checkbox" checked={understood} onChange={(e) => setUnderstood(e.target.checked)} />
            Понимаю, что произойдёт, и хочу продолжить
          </label>
          {confirmWord && (
            <label className="confirm-word">
              Для подтверждения введите <code>{confirmWord}</code>
              <input value={word} autoComplete="off" spellCheck={false} onChange={(e) => setWord(e.target.value)} />
            </label>
          )}
          {error && <p role="alert" className="message error">{error}</p>}
        </div>
        <footer>
          <button type="button" className="link" disabled={busy} onClick={onClose}>Отмена</button>
          <button type="button" className={danger ? "primary danger" : "primary"} disabled={!ready} onClick={confirm}>
            {busy ? "Отправляю…" : confirmLabel}
          </button>
        </footer>
    </Modal>
  );
}

/** Тема оформления: применить и запомнить в браузере (страница входа и первый кадр до загрузки профиля). */
export function applyTheme(theme: string | undefined) {
  const value = theme === "light" || theme === "system" ? theme : "dark";
  document.documentElement.dataset.theme = value;
  try {
    localStorage.setItem("portal-theme", value);
  } catch {
    // хранилище недоступно (приватный режим) - тема всё равно применена
  }
}
