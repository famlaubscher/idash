/**
 * theme.js — schaltet das Design eines Overlays um.
 *
 * Es gibt das klassische Aussehen (das CSS in der jeweiligen HTML-Datei) und
 * Designs, die sich als Schicht darüberlegen: theme-<name>.css, wirksam nur,
 * wenn <html data-theme="<name>"> gesetzt ist. Ohne das Attribut sieht jedes
 * Overlay exakt so aus wie immer — das ist der Weg zurück.
 *
 * Woher die Einstellung kommt:
 *   - vom Server im Payload (payload.ui.<overlay>.theme / .accent) — gilt auch
 *     für Browser-Quellen in OBS,
 *   - vom Manager direkt per window.setTheme(name, accent) (Vorschau),
 *   - beim Laden aus dem localStorage, damit das Overlay nicht erst im alten
 *     Design aufblitzt, bis das erste Datenpaket da ist.
 *
 * Die Akzentfarbe ist frei wählbar; die Schriftfarbe darauf (--on-accent) wird
 * aus ihrer Helligkeit berechnet, damit Text auf dem Balken immer lesbar ist.
 */
(function () {
  var THEMES = { classic: 1, broadcast: 1 };
  var KEY_THEME = "idash-theme", KEY_ACCENT = "idash-accent";
  var root = document.documentElement;

  function store(key, value) {
    try { localStorage.setItem(key, value); } catch (_) { /* nicht verfügbar */ }
  }
  function load(key) {
    try { return localStorage.getItem(key); } catch (_) { return null; }
  }

  // "#e0623f" oder "#e63" -> [r, g, b]; alles andere -> null
  function parseHex(color) {
    var m = /^#?([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(String(color || "").trim());
    if (!m) return null;
    var h = m[1];
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }

  // Relative Helligkeit nach WCAG (0 = schwarz, 1 = weiß)
  function luminance(rgb) {
    var c = rgb.map(function (v) {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  }

  var _theme = null, _accent = null;   // zuletzt angewandt — unveraendert = nichts tun
  function setTheme(name) {
    if (!THEMES[name] || name === _theme) return;
    _theme = name;
    if (name === "classic") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", name);
    store(KEY_THEME, name);
  }

  function setAccent(color) {
    var rgb = parseHex(color);
    if (!rgb) return;
    var hex = "#" + rgb.map(function (v) { return ("0" + v.toString(16)).slice(-2); }).join("");
    if (hex === _accent) return;
    _accent = hex;
    root.style.setProperty("--accent", hex);
    root.style.setProperty("--accent-rgb", rgb.join(","));
    // Dunkle Schrift auf hellen Farben, helle auf dunklen.
    root.style.setProperty("--on-accent", luminance(rgb) > 0.36 ? "#0b0d11" : "#ffffff");
    store(KEY_ACCENT, hex);
  }

  window.idashTheme = {
    set: setTheme,
    accent: setAccent,
    current: function () { return root.getAttribute("data-theme") || "classic"; },
    // ui = der Konfig-Block eines Overlays aus dem Payload
    apply: function (ui) {
      if (!ui) return;
      if (typeof ui.theme === "string") setTheme(ui.theme);
      if (typeof ui.accent === "string") setAccent(ui.accent);
    }
  };
  window.setTheme = function (name, accent) {
    if (name) setTheme(name);
    if (accent) setAccent(accent);
  };

  // Zuletzt bekannte Einstellung sofort anwenden.
  var savedTheme = load(KEY_THEME), savedAccent = load(KEY_ACCENT);
  if (savedTheme) setTheme(savedTheme);
  if (savedAccent) setAccent(savedAccent);
})();
