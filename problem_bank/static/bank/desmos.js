(() => {
  "use strict";

  const panel = document.querySelector("[data-desmos-panel]");
  if (!panel) return;

  const status = panel.querySelector("[data-desmos-status]");
  const container = panel.querySelector("[data-desmos-container]");
  const loadButton = panel.querySelector("[data-desmos-load]");
  const configElement = document.getElementById("desmos-config");
  let calculator = null;
  let initialization = null;

  const updateStatus = (message) => {
    if (status) status.textContent = message;
  };

  const copyText = async (value) => {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value);
      return;
    }
    const fallback = document.createElement("textarea");
    fallback.value = value;
    fallback.setAttribute("readonly", "");
    fallback.style.position = "fixed";
    fallback.style.opacity = "0";
    document.body.appendChild(fallback);
    fallback.select();
    const copied = document.execCommand("copy");
    fallback.remove();
    if (!copied) throw new Error("Copy was not available.");
  };

  panel.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy-command]");
    if (!button) return;
    const originalLabel = button.textContent;
    try {
      await copyText(button.dataset.copyCommand);
      button.textContent = "Copied";
      updateStatus(`${button.dataset.copyCommand} copied to the clipboard.`);
    } catch (_error) {
      updateStatus("Copy is unavailable. Select the command and copy it manually.");
    } finally {
      window.setTimeout(() => {
        button.textContent = originalLabel;
      }, 1600);
    }
  });

  if (!configElement || !container) return;

  let config;
  try {
    config = JSON.parse(configElement.textContent);
  } catch (_error) {
    updateStatus("The calculator configuration could not be read.");
    container.removeAttribute("aria-busy");
    return;
  }

  const loadApi = () => {
    if (window.Desmos) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      let finished = false;
      let timeoutId = null;
      const settle = (callback, value) => {
        if (finished) return;
        finished = true;
        if (timeoutId) window.clearTimeout(timeoutId);
        callback(value);
      };
      script.src = config.apiUrl;
      script.async = true;
      script.dataset.desmosApi = "true";
      script.referrerPolicy = "strict-origin-when-cross-origin";
      script.addEventListener("load", () => {
        if (window.Desmos) settle(resolve);
        else settle(reject, new Error("Desmos did not initialize."));
      });
      script.addEventListener("error", () => {
        script.remove();
        settle(reject, new Error("Desmos could not be loaded."));
      });
      timeoutId = window.setTimeout(() => {
        script.remove();
        settle(reject, new Error("Desmos loading timed out."));
      }, 15000);
      document.head.appendChild(script);
    });
  };

  const seedExpressions = () => {
    calculator.setExpressions(config.expressions || []);
    updateStatus(
      config.hasData
        ? "Calculator ready. The provided data are loaded."
        : "Calculator ready."
    );
  };

  const initialize = () => {
    if (calculator) {
      calculator.resize();
      return Promise.resolve(calculator);
    }
    if (initialization) return initialization;

    updateStatus("Loading the Desmos calculator…");
    container.classList.remove("desmos-calculator--unavailable");
    container.replaceChildren();
    container.setAttribute("aria-busy", "true");
    initialization = loadApi()
      .then(() => {
        calculator = window.Desmos.GraphingCalculator(container, config.calculatorOptions);
        seedExpressions();
        container.removeAttribute("aria-busy");
        if (loadButton) loadButton.disabled = false;
        return calculator;
      })
      .catch(() => {
        initialization = null;
        container.classList.add("desmos-calculator--unavailable");
        container.removeAttribute("aria-busy");
        container.textContent = "The embedded calculator could not load. Use the Desmos link above instead.";
        updateStatus("Desmos is unavailable in this page.");
        throw new Error("Desmos could not be initialized.");
      });
    return initialization;
  };

  panel.addEventListener("toggle", () => {
    if (panel.open) initialize().catch(() => {});
  });

  if (loadButton) {
    loadButton.addEventListener("click", () => {
      initialize().then(seedExpressions).catch(() => {});
    });
  }

  window.addEventListener("pagehide", (event) => {
    if (event.persisted) return;
    if (calculator) calculator.destroy();
    calculator = null;
    initialization = null;
  });

  window.addEventListener("pageshow", (event) => {
    if (!event.persisted || !panel.open) return;
    if (calculator) calculator.resize();
    else initialize().catch(() => {});
  });
})();
