/**
 * Dataforest.ai Thin Web Chat Widget (Stage 7)
 *
 * Архітектурний принцип:
 *   Це виключно тонкий UI-шар. Уся бізнес-логіка (RAG-пошук, 14-станова
 *   машина, тайм-аути 10/30 хв, guardrails, рекомендації) живе на бекенді
 *   FastAPI. JavaScript зберігає лише `visitor_id` та `session_id`.
 */

(function () {
  "use strict";

  const STORAGE_VISITOR_KEY = "df_widget_visitor_id";
  const STORAGE_SESSION_KEY = "df_widget_session_id";

  // Дозволяємо передати базовий URL API через атрибут data-api-base на тегу <script>.
  const currentScript = document.currentScript;
  const API_BASE = (currentScript && currentScript.getAttribute("data-api-base")) || "";

  function generateVisitorId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return "vis_" + window.crypto.randomUUID();
    }
    return "vis_" + Math.random().toString(36).slice(2, 12);
  }

  function getOrCreateVisitorId() {
    let visitorId = localStorage.getItem(STORAGE_VISITOR_KEY);
    if (!visitorId) {
      visitorId = generateVisitorId();
      localStorage.setItem(STORAGE_VISITOR_KEY, visitorId);
    }
    return visitorId;
  }

  function getSessionId() {
    return localStorage.getItem(STORAGE_SESSION_KEY);
  }

  function setSessionId(sessionId) {
    if (sessionId) {
      localStorage.setItem(STORAGE_SESSION_KEY, sessionId);
    } else {
      localStorage.removeItem(STORAGE_SESSION_KEY);
    }
  }

  // Створюємо DOM-дерево віджета без зовнішніх фреймворків.
  function createWidgetUI() {
    const root = document.createElement("div");
    root.className = "df-widget-root";

    root.innerHTML = `
      <button type="button" class="df-launcher" aria-label="Ask DATAFOREST" title="Ask DATAFOREST">
        <img src="/static/bot-avatar.png" alt="DATAFOREST Bot" class="df-launcher-avatar" />
        <span class="df-launcher-label">Ask DATAFOREST</span>
      </button>
      <section class="df-panel" aria-label="Dataforest Assistant Chat" hidden>
        <header class="df-header">
          <div class="df-header-brand">
            <img src="/static/bot-avatar.png" alt="DATAFOREST Bot" class="df-header-avatar" />
            <div>
              <h2 class="df-header-title">DATAFOREST Assistant</h2>
              <p class="df-header-subtitle">Data Foundation &amp; AI Agents</p>
            </div>
          </div>
          <div class="df-header-actions">
            <button type="button" class="df-icon-btn" data-action="end" title="End current session">End chat</button>
            <button type="button" class="df-icon-btn" data-action="minimize" aria-label="Minimize chat" title="Minimize">−</button>
          </div>
        </header>
        <div class="df-banner" hidden></div>
        <div class="df-messages" role="log" aria-live="polite"></div>
        <div class="df-typing" hidden>Assistant is thinking...</div>
        <form class="df-form">
          <input
            type="text"
            class="df-input"
            placeholder="Ask a question..."
            maxlength="2000"
            autocomplete="off"
            required
          />
          <button type="submit" class="df-send-btn">Send</button>
        </form>
      </section>
    `;

    document.body.appendChild(root);

    return {
      root,
      launcher: root.querySelector(".df-launcher"),
      panel: root.querySelector(".df-panel"),
      banner: root.querySelector(".df-banner"),
      messages: root.querySelector(".df-messages"),
      typing: root.querySelector(".df-typing"),
      form: root.querySelector(".df-form"),
      input: root.querySelector(".df-input"),
      sendBtn: root.querySelector(".df-send-btn"),
      minimizeBtn: root.querySelector('[data-action="minimize"]'),
      endBtn: root.querySelector('[data-action="end"]'),
    };
  }

  function showBanner(ui, text) {
    if (!text) {
      ui.banner.hidden = true;
      ui.banner.textContent = "";
      return;
    }
    ui.banner.textContent = text;
    ui.banner.hidden = false;
  }

  // Безпечно екрануємо HTML, щоб уникнути XSS, а потім форматуємо базовий Markdown.
  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatInlineMarkdown(escapedLine) {
    // Посилання формату [назва](https://...) — прибираємо випадкову крапку/коми в кінці URL
    let out = escapedLine.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      (_m, label, url) => {
        const cleanUrl = url.replace(/[.,;:!?]+$/, "");
        return `<a href="${cleanUrl}" target="_blank" rel="noopener noreferrer">${label}</a>`;
      }
    );
    // Окремі URL-адреси без дужок — залишаємо розділовий знак у кінці за межами <a>
    out = out.replace(
      /(^|[\s(])(https?:\/\/[^\s)<]+)/g,
      (_m, prefix, rawUrl) => {
        const match = rawUrl.match(/^(.*?)([.,;:!?]+)?$/);
        const cleanUrl = (match && match[1]) || rawUrl;
        const trailing = (match && match[2]) || "";
        return `${prefix}<a href="${cleanUrl}" target="_blank" rel="noopener noreferrer">${cleanUrl}</a>${trailing}`;
      }
    );
    // Жирний текст **...**
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    return out;
  }

  function renderFormattedText(container, rawText) {
    const lines = String(rawText || "").split(/\r?\n/);
    let currentList = null;
    let paragraphLines = [];

    function flushParagraph() {
      if (paragraphLines.length === 0) return;
      const p = document.createElement("p");
      p.innerHTML = paragraphLines.map(formatInlineMarkdown).join("<br>");
      container.appendChild(p);
      paragraphLines = [];
    }

    function flushList() {
      if (!currentList) return;
      container.appendChild(currentList);
      currentList = null;
    }

    lines.forEach((line) => {
      const trimmed = line.trim();
      if (!trimmed) {
        flushParagraph();
        flushList();
        return;
      }

      if (trimmed.startsWith("- ")) {
        flushParagraph();
        if (!currentList) {
          currentList = document.createElement("ul");
        }
        const li = document.createElement("li");
        li.innerHTML = formatInlineMarkdown(escapeHtml(trimmed.slice(2)));
        currentList.appendChild(li);
      } else {
        flushList();
        paragraphLines.push(escapeHtml(line));
      }
    });

    flushParagraph();
    flushList();
  }

  const QUICK_PROMPTS = [
    {
      label: "What engagement models do you offer?",
      prompt: "What engagement models does DATAFOREST offer?",
    },
    {
      label: "We have data problems",
      prompt:
        "We have scattered, unreliable data and need help with Data Engineering. How can DATAFOREST help?",
    },
    {
      label: "We want AI, but it's not working",
      prompt:
        "We want to implement AI and AI agents, but we're struggling to get it working in production. What do you recommend?",
    },
    {
      label: "We need cloud & software solutions",
      prompt:
        "We need custom software and cloud engineering solutions. What does DATAFOREST build?",
    },
  ];

  const RADAR_EXPLORE_TOPICS = [
    {
      label: "Data",
      prompt:
        "We have scattered, unreliable data and need help with Data Engineering. How can DATAFOREST help?",
    },
    {
      label: "AI",
      prompt:
        "We want to implement AI and AI agents, but we're struggling to get it working in production. What do you recommend?",
    },
    {
      label: "Cloud",
      prompt:
        "We need custom software and cloud engineering solutions. What does DATAFOREST build?",
    },
    {
      label: "Engagement models",
      prompt: "What engagement models does DATAFOREST offer?",
    },
  ];

  function renderRadarExploreBlock(ui) {
    const block = document.createElement("div");
    block.className = "df-meta-block";

    const label = document.createElement("span");
    label.className = "df-meta-label";
    label.textContent = "Explore next:";
    block.appendChild(label);

    const list = document.createElement("div");
    list.className = "df-chip-list";

    RADAR_EXPLORE_TOPICS.forEach((item) => {
      const chip = document.createElement("span");
      chip.className = "df-chip";

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "df-chip-btn";
      btn.textContent = item.label;
      btn.addEventListener("click", () => {
        sendMessage(ui, item.prompt);
      });
      chip.appendChild(btn);
      list.appendChild(chip);
    });

    block.appendChild(list);
    return block;
  }

  function renderQuickPromptsRow(ui, removeOnClick) {
    const quickRow = document.createElement("div");
    quickRow.className = "df-quick-replies";
    QUICK_PROMPTS.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "df-quick-btn";
      btn.textContent = item.label;
      btn.addEventListener("click", () => {
        if (removeOnClick) {
          quickRow.remove();
        }
        sendMessage(ui, item.prompt);
      });
      quickRow.appendChild(btn);
    });
    return quickRow;
  }

  function appendGreetingIfEmpty(ui) {
    if (ui.messages.children.length > 0) return;
    appendMessage(ui, {
      role: "assistant",
      text:
        "Hi! I'm the Dataforest assistant. We help businesses with their data foundation, " +
        "AI-Driven Platforms, Custom Software, AI Agents, and other data engineering and " +
        "integration challenges.",
    });

    ui.messages.appendChild(renderQuickPromptsRow(ui, true));
  }

  function appendMessage(ui, opts) {
    const wrapper = document.createElement("div");
    wrapper.className = `df-msg df-msg--${opts.role === "user" ? "user" : "assistant"}`;

    const bubble = document.createElement("div");
    bubble.className =
      "df-bubble" +
      (opts.isError ? " df-bubble--error" : "") +
      (opts.isRadar ? " df-bubble--radar" : "");
    if (opts.role === "user") {
      bubble.textContent = opts.text;
    } else {
      renderFormattedText(bubble, opts.text);
    }
    wrapper.appendChild(bubble);

    // 1. Якщо бекенд запропонував Lead Magnet — ставимо його одразу після повідомлення.
    if (opts.leadMagnetOffer && opts.leadMagnetOffer.title) {
      wrapper.appendChild(renderLeadMagnetCard(ui, opts.leadMagnetOffer));
    }

    // 2. Підкріплюючі рекомендації (Explore next) — нижче за магніт.
    if (Array.isArray(opts.recommendations) && opts.recommendations.length > 0) {
      wrapper.appendChild(renderReferenceBlock(ui, "Explore next", opts.recommendations));
    }

    // 3. Якщо спрацював Бот-радар (офтоп) — нижче показуємо Explore next: Data, AI, Cloud, Engagement models.
    if (opts.isRadar) {
      wrapper.appendChild(renderRadarExploreBlock(ui));
    }

    ui.messages.appendChild(wrapper);
    if (!opts.skipScroll) {
      if (opts.role === "assistant") {
        // Повертаємо прокрутку на запитання користувача, на яке бот щойно відповів, з невеликим відступом зверху.
        const userMsgs = ui.messages.querySelectorAll(".df-msg--user");
        const lastUserMsg = userMsgs.length > 0 ? userMsgs[userMsgs.length - 1] : null;
        const anchorEl = lastUserMsg || wrapper;
        ui.messages.scrollTop = Math.max(0, anchorEl.offsetTop - 12);
      } else {
        ui.messages.scrollTop = ui.messages.scrollHeight;
      }
    }
  }

  function renderLeadMagnetCard(ui, offer) {
    const card = document.createElement("div");
    card.className = "df-magnet-card";

    const header = document.createElement("div");
    header.className = "df-magnet-header";

    const textCol = document.createElement("div");
    textCol.className = "df-magnet-text";

    const title = document.createElement("div");
    title.className = "df-magnet-title";
    title.textContent = "Try " + offer.title + "!";
    textCol.appendChild(title);

    if (offer.description) {
      const desc = document.createElement("div");
      desc.textContent = offer.description;
      textCol.appendChild(desc);
    }

    const logoImg = document.createElement("img");
    logoImg.src = "/static/dataforest-logo.png";
    logoImg.alt = "DATAFOREST";
    logoImg.className = "df-magnet-logo-img";

    header.appendChild(textCol);
    header.appendChild(logoImg);
    card.appendChild(header);

    const emailForm = document.createElement("form");
    emailForm.className = "df-magnet-form";

    const emailInput = document.createElement("input");
    emailInput.type = "email";
    emailInput.className = "df-magnet-input";
    emailInput.placeholder = "name@company.com";
    emailInput.required = true;

    const submitBtn = document.createElement("button");
    submitBtn.type = "submit";
    submitBtn.className = "df-magnet-btn df-magnet-btn--primary";
    submitBtn.textContent = "Send";
    submitBtn.disabled = true;

    const declineBtn = document.createElement("button");
    declineBtn.type = "button";
    declineBtn.className = "df-magnet-btn";
    declineBtn.textContent = "No, thanks";

    const statusEl = document.createElement("div");
    statusEl.className = "df-magnet-status";
    statusEl.hidden = true;

    emailInput.addEventListener("input", () => {
      submitBtn.disabled = emailInput.value.trim().length === 0;
    });

    emailForm.appendChild(emailInput);
    emailForm.appendChild(submitBtn);
    emailForm.appendChild(declineBtn);
    card.appendChild(emailForm);
    card.appendChild(statusEl);

    declineBtn.addEventListener("click", () => {
      emailForm.hidden = true;
      statusEl.hidden = false;
      statusEl.textContent = "No problem—feel free to keep asking questions!";
    });

    emailForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const sessionId = getSessionId();
      if (!sessionId || !emailInput.value.trim()) return;

      emailInput.disabled = true;
      submitBtn.disabled = true;
      declineBtn.disabled = true;
      statusEl.hidden = true;
      statusEl.className = "df-magnet-status";

      try {
        const resp = await fetch(`${API_BASE}/leads/deliver`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            session_id: sessionId,
            email: emailInput.value.trim(),
            consent: true,
          }),
        });
        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status}`);
        }
        const data = await resp.json();
        statusEl.hidden = false;
        statusEl.textContent = data.message;

        if (data.delivery_status === "SUCCEEDED") {
          emailForm.hidden = true;
          statusEl.classList.add("df-magnet-status--ok");
        } else {
          statusEl.classList.add("df-magnet-status--err");
        }
      } catch (_err) {
        statusEl.hidden = false;
        statusEl.classList.add("df-magnet-status--err");
        statusEl.textContent = "Unable to send right now. Please try again in a moment.";
      } finally {
        emailInput.disabled = false;
        submitBtn.disabled = emailInput.value.trim().length === 0;
        declineBtn.disabled = false;
      }
    });

    return card;
  }

  function trackWidgetEvent(eventType, properties) {
    try {
      fetch(`${API_BASE}/analytics/events`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          event_type: eventType,
          session_id: getSessionId(),
          visitor_id: getOrCreateVisitorId(),
          properties: properties || {},
        }),
      }).catch(() => {});
    } catch (_err) {
      // Аналітика не повинна впливати на роботу віджета.
    }
  }

  function renderReferenceBlock(ui, labelText, items) {
    const block = document.createElement("div");
    block.className = "df-meta-block";

    const label = document.createElement("span");
    label.className = "df-meta-label";
    label.textContent = labelText + ":";
    block.appendChild(label);

    const list = document.createElement("div");
    list.className = "df-chip-list";

    items.forEach((item) => {
      const chip = document.createElement("span");
      chip.className = "df-chip";

      const askBtn = document.createElement("button");
      askBtn.type = "button";
      askBtn.className = "df-chip-btn";
      askBtn.textContent = item.title;
      askBtn.title = "Ask about " + item.title;
      askBtn.addEventListener("click", () => {
        sendMessage(ui, "Tell me more about " + item.title);
      });
      chip.appendChild(askBtn);

      if (item.url) {
        const ext = document.createElement("a");
        ext.className = "df-chip-ext";
        ext.href = item.url;
        ext.target = "_blank";
        ext.rel = "noopener noreferrer";
        ext.textContent = "↗";
        ext.title = "Open page";
        ext.addEventListener("click", () => {
          if (item.content_type === "case_study") {
            trackWidgetEvent("CASE_VIEWED", { title: item.title, url: item.url });
          } else if (item.content_type === "article") {
            trackWidgetEvent("ARTICLE_VIEWED", { title: item.title, url: item.url });
          }
        });
        chip.appendChild(ext);
      }
      list.appendChild(chip);
    });

    block.appendChild(list);
    return block;
  }

  async function restoreSessionIfPresent(ui) {
    const sessionId = getSessionId();
    if (!sessionId) {
      appendGreetingIfEmpty(ui);
      return;
    }

    try {
      const resp = await fetch(`${API_BASE}/sessions/${encodeURIComponent(sessionId)}`);
      if (!resp.ok) {
        setSessionId(null);
        appendGreetingIfEmpty(ui);
        return;
      }

      const data = await resp.json();
      if (data.state === "COMPLETED") {
        setSessionId(null);
        appendGreetingIfEmpty(ui);
        return;
      }

      ui.messages.innerHTML = "";
      if (Array.isArray(data.messages) && data.messages.length > 0) {
        data.messages.forEach((msg) => {
          appendMessage(ui, {
            role: msg.role,
            text: msg.verbatim_text,
            skipScroll: true,
          });
        });
        ui.messages.scrollTop = ui.messages.scrollHeight;
      } else {
        appendGreetingIfEmpty(ui);
      }
    } catch (_err) {
      appendGreetingIfEmpty(ui);
    }
  }

  async function sendMessage(ui, text) {
    const trimmed = text.trim();
    if (!trimmed) return;

    appendMessage(ui, { role: "user", text: trimmed });
    ui.input.value = "";
    ui.input.disabled = true;
    ui.sendBtn.disabled = true;
    ui.typing.hidden = false;

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 30000);

    try {
      const resp = await fetch(`${API_BASE}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          message: trimmed,
          session_id: getSessionId(),
          visitor_id: getOrCreateVisitorId(),
        }),
      });

      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}`);
      }

      const data = await resp.json();
      setSessionId(data.session_id);

      if (data.resumed) {
        showBanner(ui, "Welcome back! Your previous session was restored.");
      } else if (data.topic_changed) {
        showBanner(ui, "Switched to your new question in the same session.");
      } else {
        showBanner(ui, "");
      }

      appendMessage(ui, {
        role: "assistant",
        text: data.answer,
        sources: data.sources,
        recommendations: data.recommendations,
        leadMagnetOffer: data.lead_magnet_offer,
        isError: data.status === "TECHNICAL_ERROR",
        isRadar: data.status === "OFF_TOPIC",
      });
    } catch (_err) {
      appendMessage(ui, {
        role: "assistant",
        text: "Unable to reach the assistant server right now. Please try again in a moment.",
        isError: true,
      });
    } finally {
      clearTimeout(timeoutId);
      ui.typing.hidden = true;
      ui.input.disabled = false;
      ui.sendBtn.disabled = false;
      ui.input.focus();
    }
  }

  async function closeCurrentSession(ui) {
    const sessionId = getSessionId();
    if (sessionId) {
      try {
        await fetch(`${API_BASE}/sessions/${encodeURIComponent(sessionId)}/close`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ reason: "USER_CLOSED" }),
        });
      } catch (_err) {
        // Ігноруємо мережеву помилку при закритті, щоб UI все одно очистився.
      }
    }

    setSessionId(null);
    showBanner(ui, "");
    ui.messages.innerHTML = "";
    appendGreetingIfEmpty(ui);
    ui.panel.hidden = true;
    ui.launcher.hidden = false;
  }

  function openWidget(ui, restoredFlag) {
    ui.launcher.hidden = true;
    ui.panel.hidden = false;
    trackWidgetEvent("WIDGET_OPENED", { resumed_check: !restoredFlag.done });
    if (!restoredFlag.done) {
      restoredFlag.done = true;
      restoreSessionIfPresent(ui);
    }
    ui.input.focus();
  }

  function init() {
    const ui = createWidgetUI();
    const restoredFlag = { done: false };

    ui.launcher.addEventListener("click", () => openWidget(ui, restoredFlag));

    ui.minimizeBtn.addEventListener("click", () => {
      ui.panel.hidden = true;
      ui.launcher.hidden = false;
      trackWidgetEvent("WIDGET_CLOSED", { mode: "minimized" });
    });

    ui.endBtn.addEventListener("click", () => {
      trackWidgetEvent("WIDGET_CLOSED", { mode: "ended" });
      closeCurrentSession(ui);
    });

    ui.form.addEventListener("submit", (event) => {
      event.preventDefault();
      const quickRow = ui.messages.querySelector(".df-quick-replies");
      if (quickRow) quickRow.remove();
      sendMessage(ui, ui.input.value);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
