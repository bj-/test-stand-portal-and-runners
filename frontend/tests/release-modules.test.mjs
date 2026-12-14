import assert from "node:assert/strict";
import { isAbsolute } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { build } from "esbuild";

const bundle = await build({
  entryPoints: [fileURLToPath(new URL("../src/updates.tsx", import.meta.url))],
  bundle: true, write: false, format: "esm", platform: "node", jsx: "automatic",
  plugins: [{ name: "external-packages", setup(builder) {
    builder.onResolve({ filter: /^[^./]|^@/ }, ({ path }) => isAbsolute(path) ? undefined
      : ({ path: import.meta.resolve(path), external: true }));
  } }],
});
const { ReleaseModules } = await import(`data:text/javascript;base64,${Buffer.from(bundle.outputFiles[0].text).toString("base64")}`);
const render = (modules) => renderToStaticMarkup(createElement(ReleaseModules, {
  versions: { release: "0.14.0", modules },
}));

test("мониторинг отображается отдельной строкой с русской подписью и своей версией", () => {
  const html = render({ "portal-api": "0.12.0", monitoring: "0.1.0", stands: "0.8.0" });
  assert.match(html, /Модули в составе выпуска 0\.14\.0/);
  assert.match(html, /<dt>Мониторинг<\/dt><dd><code>0\.1\.0<\/code><\/dd>/);
  assert.match(html, /<dt>stands<\/dt><dd><code>0\.8\.0<\/code><\/dd>/);
});

test("старый состав и неизвестные новые модули сохраняют отображение", () => {
  const html = render({ "portal-api": "0.11.0", "future-module": "0.2.0" });
  assert.doesNotMatch(html, /<dt>Мониторинг<\/dt>/);
  assert.match(html, /<dt>portal-api<\/dt>/);
  assert.match(html, /<dt>future-module<\/dt><dd><code>0\.2\.0<\/code><\/dd>/);
});
