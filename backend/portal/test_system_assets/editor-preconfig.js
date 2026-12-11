// The local editor uses the Portal origin. Saving goes through the parent window.
window.DRAWIO_PUBLIC_BUILD = true;
window.DRAWIO_SERVER_URL = new URL("./", location.href).href;
window.DRAWIO_BASE_URL = window.DRAWIO_SERVER_URL.slice(0, -1);
window.DRAWIO_LIGHTBOX_URL = window.DRAWIO_BASE_URL;
window.DRAWIO_VIEWER_URL = new URL("../drawio-viewer/js/viewer-static.min.js", window.DRAWIO_SERVER_URL).href;
window.DRAW_MATH_URL = "math4/es5";
window.EXPORT_URL = null;
urlParams["offline"] = "1";
urlParams["sync"] = "manual";
urlParams["pwa"] = "0";
