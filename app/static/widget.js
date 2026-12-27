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
    // Посилання формату [назва](https://...)
    let out = escapedLine.replace(
      /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
    );
    // Окремі URL-адреси без дужок
    out = out.replace(
      /(^|[\s(])(https?:\/\/[^\s)<]+)/g,
      '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>'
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
      label: "Engagement models",
      prompt: "What engagement models does DATAFOREST offer?",
    },
    {
      label: "AI agents & RAG",
      prompt: "Do you build custom AI agents and RAG systems?",
    },
    {
      label: "Data engineering cases",
      prompt: "What data engineering case studies do you have?",
    },
  ];

  function appendGreetingIfEmpty(ui) {
    if (ui.messages.children.length > 0) return;
    appendMessage(ui, {
      role: "assistant",
      text:
        "Hi! I'm the Dataforest assistant. We help businesses with their data foundation, " +
        "AI-Driven Platforms, Custom Software, AI Agents, and other data engineering and " +
        "integration challenges.",
    });

    const quickRow = document.createElement("div");
    quickRow.className = "df-quick-replies";
    QUICK_PROMPTS.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "df-quick-btn";
      btn.textContent = item.label;
      btn.addEventListener("click", () => {
        quickRow.remove();
        sendMessage(ui, item.prompt);
      });
      quickRow.appendChild(btn);
    });
    ui.messages.appendChild(quickRow);
  }

  function appendMessage(ui, opts) {
    const wrapper = document.createElement("div");
    wrapper.className = `df-msg df-msg--${opts.role === "user" ? "user" : "assistant"}`;

    const bubble = document.createElement("div");
    bubble.className = "df-bubble" + (opts.isError ? " df-bubble--error" : "");
    if (opts.role === "user") {
      bubble.textContent = opts.text;
    } else {
      renderFormattedText(bubble, opts.text);
    }
    wrapper.appendChild(bubble);

    // Якщо бекенд повернув перевірені джерела, рендеримо їх як чіпси.
    if (Array.isArray(opts.sources) && opts.sources.length > 0) {
      wrapper.appendChild(renderReferenceBlock("Sources", opts.sources));
    }

    // Якщо бекенд повернув fallback-рекомендації (послуги, кейси, статті).
    if (Array.isArray(opts.recommendations) && opts.recommendations.length > 0) {
      wrapper.appendChild(renderReferenceBlock("Recommended", opts.recommendations));
    }

    // Якщо бекенд запропонував Lead Magnet: спершу питаємо явну згоду, і лише потім показуємо поле email (Stage 8).
    if (opts.leadMagnetOffer && opts.leadMagnetOffer.title) {
      wrapper.appendChild(renderLeadMagnetCard(ui, opts.leadMagnetOffer));
    }

    ui.messages.appendChild(wrapper);
    if (!opts.skipScroll) {
      if (opts.role === "assistant") {
        // Показуємо початок відповіді асистента, а не прокручуємо в самий кінець.
        ui.messages.scrollTop = Math.max(0, wrapper.offsetTop - 12);
      } else {
        ui.messages.scrollTop = ui.messages.scrollHeight;
      }
    }
  }

  function renderLeadMagnetCard(ui, offer) {
    const card = document.createElement("div");
    card.className = "df-magnet-card";

    const title = document.createElement("div");
    title.className = "df-magnet-title";
    title.textContent = "Suggested resource: " + offer.title;
    card.appendChild(title);

    if (offer.description) {
      const desc = document.createElement("div");
      desc.textContent = offer.description;
      card.appendChild(desc);
    }

    const actions = document.createElement("div");
    actions.className = "df-magnet-actions";

    const acceptBtn = document.createElement("button");
    acceptBtn.type = "button";
    acceptBtn.className = "df-magnet-btn df-magnet-btn--primary";
    acceptBtn.textContent = "Yes, email it to me";

    const declineBtn = document.createElement("button");
    declineBtn.type = "button";
    declineBtn.className = "df-magnet-btn";
    declineBtn.textContent = "No thanks";

    actions.appendChild(acceptBtn);
    actions.appendChild(declineBtn);
    card.appendChild(actions);

    const emailForm = document.createElement("form");
    emailForm.className = "df-magnet-form";
    emailForm.hidden = true;

    const emailInput = document.createElement("input");
    emailInput.type = "email";
    emailInput.className = "df-magnet-input";
    emailInput.placeholder = "name@company.com";
    emailInput.required = true;

    const submitBtn = document.createElement("button");
    submitBtn.type = "submit";
    submitBtn.className = "df-magnet-btn df-magnet-btn--primary";
    submitBtn.textContent = "Send guide";

    const statusEl = document.createElement("div");
    statusEl.className = "df-magnet-status";
    statusEl.hidden = true;

    emailForm.appendChild(emailInput);
    emailForm.appendChild(submitBtn);
    card.appendChild(emailForm);
    card.appendChild(statusEl);

    acceptBtn.addEventListener("click", () => {
      actions.hidden = true;
      emailForm.hidden = false;
      emailInput.focus();
      ui.messages.scrollTop = ui.messages.scrollHeight;
    });

    declineBtn.addEventListener("click", () => {
      actions.hidden = true;
      statusEl.hidden = false;
      statusEl.textContent = "No problem—feel free to keep asking questions!";
    });

    emailForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const sessionId = getSessionId();
      if (!sessionId) return;

      emailInput.disabled = true;
      submitBtn.disabled = true;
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
        submitBtn.disabled = false;
      }
    });

    return card;
  }

  function renderReferenceBlock(labelText, items) {
    const block = document.createElement("div");
    block.className = "df-meta-block";

    const label = document.createElement("span");
    label.className = "df-meta-label";
    label.textContent = labelText + ":";
    block.appendChild(label);

    const list = document.createElement("div");
    list.className = "df-chip-list";

    items.forEach((item) => {
      const el = item.url ? document.createElement("a") : document.createElement("span");
      el.className = "df-chip";
      el.textContent = item.title;
      if (item.url) {
        el.href = item.url;
        el.target = "_blank";
        el.rel = "noopener noreferrer";
      }
      list.appendChild(el);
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
    });

    ui.endBtn.addEventListener("click", () => {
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
