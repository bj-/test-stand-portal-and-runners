import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";

const source = readFileSync(new URL("../src/document-status.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
}).outputText;
const { documentStatus } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

test("цвет рамки соответствует явно указанному статусу", () => {
  for (const [value, tone] of [
    ["Неактуален: старая редакция", "outdated"],
    ["Не актуальна", "outdated"],
    ["archived", "outdated"],
    ["Не согласован", "pending"],
    ["не утверждено заказчиком", "pending"],
    ["Не утвержд\u0451н", "pending"],
    ["На согласовании у заказчика: сценарии могут меняться", "pending"],
    ["С оговорками: редакция и утверждение заказчиком не установлены", "pending"],
    ["not_approved", "pending"],
    ["Черновик, в работе", "draft"],
    ["Черновой вариант", "draft"],
    ["draft", "draft"],
    ["Согласовано заказчиком", "approved"],
    ["Утвержден", "approved"],
    ["approved", "approved"],
  ]) {
    assert.equal(documentStatus(value).tone, tone, value);
  }
});

test("не назначает согласование по косвенному упоминанию или без статуса", () => {
  for (const value of [undefined, "", "current", "Актуальная версия не найдена", "Экспорт согласованной версии не проверен"]) {
    assert.equal(documentStatus(value).tone, "neutral");
  }
  assert.equal(documentStatus("Согласовано внутри команды, не утверждено заказчиком").tone, "pending");
  assert.equal(documentStatus("Черновик, не утвержден").tone, "draft");
});

test("сохраняет уточнение из реестра отдельно от короткой подписи", () => {
  assert.deepEqual(documentStatus("Не согласован"), { tone: "pending", label: "Не согласован", note: "" });
  assert.deepEqual(documentStatus("неактуален: заменен новой редакцией"),
    { tone: "outdated", label: "Неактуален", note: "заменен новой редакцией" });
  assert.equal(documentStatus("не утверждено заказчиком").note, "");
  assert.equal(documentStatus("не утверждено заказчиком; возможно сырой (2026-10-21): использовать с оговорками").note,
    "возможно сырой (2026-10-21): использовать с оговорками");
  assert.equal(documentStatus("черновик, в работе - не финал; продолжается вычитка").note, "продолжается вычитка");
  assert.equal(documentStatus("С оговорками: редакция и утверждение заказчиком не установлены").note,
    "С оговорками: редакция и утверждение заказчиком не установлены");
});
