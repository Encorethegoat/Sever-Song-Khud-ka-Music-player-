const THEMES = {
  "squad-aqua": { bg: "#92C7BB", card: "#FAF6EC", accent: "#C84B31", text: "#111111", border: "#111111", shadow: "#111111" },
  "shell-shock": { bg: "#C84B31", card: "#FAF6EC", accent: "#F3DE8A", text: "#111111", border: "#111111", shadow: "#111111" },
  "belly-gold": { bg: "#F3DE8A", card: "#FAF6EC", accent: "#C84B31", text: "#111111", border: "#111111", shadow: "#111111" },
  "shades-dark": { bg: "#121212", card: "#1E1E1E", accent: "#92C7BB", text: "#FAF6EC", border: "#92C7BB", shadow: "#F3DE8A" }
};

function applyBrutalistCSS(enabled, themeKey) {
  let styleEl = document.getElementById("squad-brutalist-style");
  if (!enabled) {
    if (styleEl) styleEl.remove();
    return;
  }
  const t = THEMES[themeKey] || THEMES["squad-aqua"];
  if (!styleEl) {
    styleEl = document.createElement("style");
    styleEl.id = "squad-brutalist-style";
    document.head.appendChild(styleEl);
  }
  styleEl.textContent = `
    html, body {
      background-color: ${t.bg} !important;
      color: ${t.text} !important;
    }
    button, input, select, textarea, a[role="button"] {
      border: 3px solid ${t.border} !important;
      box-shadow: 4px 4px 0 ${t.shadow} !important;
      border-radius: 0px !important;
    }
    header, nav, main, article, section, aside, footer {
      border-color: ${t.border} !important;
    }
    img, video {
      border: 2.5px solid ${t.border} !important;
    }
  `;
}

chrome.runtime.onMessage.addListener((msg) => {
  if (msg && msg.type === "SQUAD_THEME_TOGGLE") {
    applyBrutalistCSS(msg.enabled, msg.theme);
  }
});
