type Tone = "outdated" | "pending" | "draft" | "approved" | "neutral";
type Status = { tone: Tone; label: string; note: string };

const normalize = (value: string) => value.trim().toLowerCase().replaceAll("\u0451", "е")
  .replace(/[_-]+/g, " ").replace(/\s+/g, " ");

const statusOnly = /^(?:не\s*актуал[а-я]+|устар[а-я]+|архив[а-я]*|чернов[а-я]+|в работе|не\s+(?:согласован|утвержден)[а-я]*|без (?:согласования|утверждения)|на (?:согласовании|утверждении)|ожидает (?:согласования|утверждения)|согласован[а-я]*|утвержден[а-я]*|outdated|obsolete|deprecated|archived|draft|in progress|not agreed|not approved|unapproved|pending(?: review| approval)?|in review|agreed|approved)(?:[\s,–—]+(?:заказчиком|у заказчика|командой|в работе|не финал))*$/u;

export function documentStatus(value?: string): Status {
  const text = value?.trim().replace(/^статус\s*:\s*/iu, "") ?? "";
  const normalized = normalize(text);
  const separator = text.search(/[:;]/u);
  const first = separator < 0 ? text : text.slice(0, separator);
  // Не повторяем короткий статус в примечании. Подробности после него
  // сохраняем целиком, включая встречающиеся внутри даты и двоеточия.
  const note = statusOnly.test(normalize(first)) ? (separator < 0 ? "" : text.slice(separator + 1).trim()) : text;
  const status = (tone: Tone, label: string): Status => ({
    tone, label, note: normalized === label.toLowerCase() ? "" : note,
  });

  if (/^(?:не\s*актуал[а-я]+|устар[а-я]+|архив[а-я]*|outdated|obsolete|deprecated|archived)(?!\p{L})/u.test(normalized)) {
    return status("outdated", "Неактуален");
  }
  if (/^(?:чернов[а-я]+|draft|в работе|in progress)(?!\p{L})/u.test(normalized)) {
    return status("draft", "Черновик");
  }
  // Отрицание проверяется до положительной формы. Упоминание согласования
  // внутри примечания само по себе не означает, что документ согласован.
  if (/(?:^|[^\p{L}])(?:не\s+согласован[а-я]*|без согласования|not agreed)(?!\p{L})/u.test(normalized)) {
    return status("pending", "Не согласован");
  }
  if (/(?:^|[^\p{L}])(?:не\s+утвержден[а-я]*|без утверждения|not approved|unapproved)(?!\p{L})/u.test(normalized)) {
    return status("pending", "Не утвержден");
  }
  if (/^(?:на согласовании|на утверждении|ожидает согласования|ожидает утверждения|pending|in review)(?!\p{L})/u.test(normalized)) {
    return status("pending", "На согласовании");
  }
  if (/(?:согласовани[ея]|утверждени[ея])(?: заказчиком)? не (?:установлен|подтвержден)[а-я]*(?!\p{L})/u.test(normalized)) {
    return status("pending", "Не подтвержден");
  }
  if (/^(?:согласован[а-я]*|agreed)(?!\p{L})/u.test(normalized)) return status("approved", "Согласован");
  if (/^(?:утвержден[а-я]*|approved)(?!\p{L})/u.test(normalized)) return status("approved", "Утвержден");

  if (normalized === "active") return { tone: "neutral", label: "Действующий", note: "" };
  if (normalized === "current") return { tone: "neutral", label: "Актуальный", note: "" };
  return status("neutral", text ? "Не определен" : "Не указан");
}
