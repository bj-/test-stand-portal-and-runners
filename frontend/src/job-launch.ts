export type LaunchSuite = { suite: string; tests_commit?: string | null; test_ids?: string[]; tests?: string[] };
export type LaunchRequest = {
  project: string; profile?: string; env: string; stand_id?: string; ref: string;
  tags: string[]; groups: string[]; destructive: boolean; suites: LaunchSuite[];
};
export type LaunchPreview = { suites: { suite: string; destructive_count: number | null; safe_count: number | null; commit: string | null }[] };

// Сверяем ответ со всем выбором, чтобы не потерять набор и не расширить область запуска.
export function launchPlan(request: LaunchRequest, preview: LaunchPreview) {
  if (!Array.isArray(preview?.suites) || preview.suites.length !== request.suites.length
    || new Set(preview.suites.map(item => item.suite)).size !== request.suites.length) {
    throw new Error("Состав наборов изменился. Проверьте выбор и повторите запуск.");
  }
  const suites = request.suites.map(entry => {
    const item = preview.suites.find(value => value.suite === entry.suite);
    const count = (value: number | null) => value === null || (Number.isSafeInteger(value) && value >= 0);
    if (!item || !count(item.destructive_count) || !count(item.safe_count)
      || (item.commit !== null && (typeof item.commit !== "string" || !item.commit))) {
      throw new Error("Не удалось проверить состав тестов. Повторите запуск.");
    }
    if (entry.tests_commit && item.commit && entry.tests_commit !== item.commit) {
      throw new Error("Ревизия тестов изменилась. Обновите выбор и повторите запуск.");
    }
    return { ...entry, ...(item.commit ? { tests_commit: item.commit } : {}) };
  });
  const destructive = preview.suites.filter(item => item.destructive_count === null || item.destructive_count > 0);
  const skipped = destructive.filter(item => item.safe_count === 0).map(item => item.suite);
  return {
    hasDestructive: destructive.length > 0,
    uncertain: preview.suites.some(item => item.destructive_count === null && item.safe_count === null),
    destructiveCount: destructive.some(item => item.destructive_count === null) ? null
      : destructive.reduce((total, item) => total + item.destructive_count!, 0),
    skipped,
    safe: { ...request, destructive: false, suites: suites.filter(item => !skipped.includes(item.suite)) },
    withDestructive: { ...request, destructive: true, suites },
  };
}
