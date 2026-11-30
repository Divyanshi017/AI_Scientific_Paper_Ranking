(() => {
  const $ = (sel) => document.querySelector(sel);
  const main = $("#main");
  const thread = $("#thread");
  const form = $("#composer");
  const input = $("#input");
  const sendBtn = $("#send");
  const errorEl = $("#error");
  const resetBtn = $("#reset");
  const pdfPick = $("#pdf-pick");
  const pdfClear = $("#pdf-clear");
  const pdfFile = $("#pdf-file");
  const MAX_PDF_BYTES = 20 * 1024 * 1024;

  let pdfName = null; // set while an uploaded PDF is loaded on the server
  let busy = false;

  // One session id per page load: a refresh starts a new session, so the old PDF is never reused.
  const sessionId = crypto.randomUUID ? crypto.randomUUID().replace(/-/g, "") : Math.random().toString(16).slice(2) + Date.now().toString(16);

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v);
    }
    for (const child of children) {
      if (child == null) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  // POST a File/Blob as a raw PDF body.
  async function api(path, body) {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/pdf", "X-Session-Id": sessionId },
      body,
    });
    let data = null;
    try { data = await res.json(); } catch { /* non-JSON error page */ }
    if (!res.ok) {
      const detail = data && data.detail;
      const message = Array.isArray(detail)
        ? detail.map((d) => d.msg).join("; ")
        : detail || `Request failed (${res.status})`;
      throw new Error(message);
    }
    return data;
  }

  // The question box only works once a PDF is loaded; until then the main button uploads one.
  function refresh() {
    input.disabled = busy || !pdfName;
    sendBtn.disabled = pdfPick.disabled = pdfClear.disabled = busy;
    pdfPick.hidden = pdfClear.hidden = $("#chips").hidden = !pdfName;
    $(".send-text").textContent = pdfName ? "Ask" : "Upload PDF";
    sendBtn.setAttribute("aria-label", pdfName ? "Ask" : "Upload a paper PDF");
    $("#input-label").textContent = pdfName ? `Ask about ${pdfName}` : "Ask the paper";
    input.placeholder = pdfName ? "Ask something about the uploaded paper…" : "Upload a paper PDF to start…";
  }

  function showError(message) {
    errorEl.textContent = message;
    errorEl.hidden = !message;
  }

  function setBusy(state) {
    busy = state;
    refresh();
  }

  function autosize() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 160) + "px";
  }

  function scrollToBottom() {
    window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });
  }

  function loadingNode(text) {
    return el("div", { class: "loading" },
      el("span", { class: "dots", "aria-hidden": "true" }, el("span"), el("span"), el("span")),
      text);
  }

  // Escape model output and add light formatting. The model still marks each claim with [S#] (the fact-check
  // and the citation audit use them), but the reader only needs the answer, so the markers are dropped here.
  function formatAnswer(text) {
    const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
    const inline = (line) => esc(line.replace(/\s*[\[【](?:S\d+\s*[,，;–-]?\s*)+[\]】]/g, ""))
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*\w])\*([^*\n]+?)\*(?![*\w])/g, "$1<em>$2</em>");

    const blocks = [];
    let list = null;
    for (const raw of text.split(/\n/)) {
      const line = raw.trim().replace(/^#{1,6}\s+/, "");
      const bullet = line.match(/^(?:[-*•]|\d+[.)])\s+(.*)/);
      if (bullet) {
        if (!list) { list = []; blocks.push({ list }); }
        list.push(inline(bullet[1]));
        continue;
      }
      list = null;
      if (line) blocks.push({ p: inline(line) });
    }
    return blocks.map((b) => b.list
      ? `<ul>${b.list.map((li) => `<li>${li}</li>`).join("")}</ul>`
      : `<p>${b.p}</p>`).join("");
  }

  function renderAnswer(data) {
    const box = el("div", { class: "answer" });
    const body = el("div");
    body.innerHTML = formatAnswer(data.answer || "");
    box.append(body);

    const foot = el("div", { class: "answer-foot" });
    if (data.abstains) foot.append(el("span", { class: "badge warn", text: "Not enough evidence" }));
    else if (data.verified) foot.append(el("span", { class: "badge ok", text: "Checked against the PDF" }));
    else foot.append(el("span", { class: "badge warn", text: "Some claims may not be in the PDF" }));
    foot.append(el("span", { text: `${data.retrieved_passages || 0} passages · fact-checked` }));
    if (data.writing_standard) {
      foot.append(el("span", { title: "Written in ASD-STE100 Simplified Technical English", text: `· ${data.writing_standard}` }));
    }
    box.append(foot);

    return box;
  }

  const STAGE_TEXT = {
    drafting: "Drafting an answer from the PDF…",
    checking: "Checking facts and simplifying the wording…",
  };

  // Stream the PDF chat (newline-delimited JSON) into `slot`; resolves when the answer is done.
  async function streamAnswer(question, slot) {
    const res = await fetch("/api/pdf/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Session-Id": sessionId },
      body: JSON.stringify({ question }),
    });
    if (!res.ok) {
      let detail = null;
      try { detail = (await res.json()).detail; } catch { /* non-JSON error page */ }
      throw new Error(Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : detail || `Request failed (${res.status})`);
    }

    let text = "";
    let body = null;
    let frame = 0;
    const paint = () => {
      frame = 0;
      body.innerHTML = formatAnswer(text);
    };

    const handle = (event) => {
      if (event.type === "status") {
        slot.replaceChildren(loadingNode(STAGE_TEXT[event.stage] || "Working…"));
      } else if (event.type === "delta") {
        if (!body) {
          body = el("div", { class: "stream-body" });
          slot.replaceChildren(el("div", { class: "answer streaming", "aria-busy": "true" }, body));
        }
        text += event.text;
        // A timer (not requestAnimationFrame) so text still paints when the tab is in the background.
        if (!frame) frame = setTimeout(paint, 40);
      } else if (event.type === "done") {
        if (frame) clearTimeout(frame);
        slot.replaceChildren(renderAnswer(event));
        return true;
      } else if (event.type === "error") {
        throw new Error(event.message || "The answer failed.");
      }
      return false;
    };

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      let nl;
      while ((nl = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, nl).trim();
        buffer = buffer.slice(nl + 1);
        if (line && handle(JSON.parse(line))) return;
      }
      if (done) break;
    }
    if (buffer.trim() && handle(JSON.parse(buffer))) return;
    throw new Error("The answer stream ended early. Try again.");
  }

  async function runChat(question) {
    const turn = el("div");
    const bubble = el("div", { class: "turn-q", text: question });
    turn.append(loadingNode("Reading the PDF…"));
    thread.append(bubble, turn);
    scrollToBottom();

    try {
      await streamAnswer(question, turn);
    } catch (err) {
      bubble.remove();
      turn.remove();
      input.value = question;
      showError(err.message);
      // The server lost this PDF (restart, or another serverless instance): stop offering to ask about it.
      if (err.message === "Upload a PDF first.") {
        pdfName = null;
        showError("The server no longer has this PDF (it may have restarted). Upload it again.");
      }
    }
  }

  // Verification card for an uploaded PDF. Built with el(), so every backend string goes in as text.
  function renderPdfCard({ paper: p, pages }) {
    const ok = p.status === "verified";
    const venue = p.venue || {};
    const issn = venue.issn && venue.issn.length ? `ISSN ${venue.issn.join(", ")}` : null;
    const meta = [venue.publisher, issn, p.year, p.type].filter(Boolean).join(" · ");
    // OpenAlex sometimes stores a venue name all in lowercase ("neural information processing systems").
    const venueName = venue.name && venue.name === venue.name.toLowerCase() ? venue.name.replace(/\b\w/g, (c) => c.toUpperCase()) : venue.name;
    const venueKind = venue.type ? venue.type[0].toUpperCase() + venue.type.slice(1) : "Venue";
    const link = (href, text) => el("a", { href, target: "_blank", rel: "noopener noreferrer", text });
    const orcidUrl = (id) => `https://orcid.org/${encodeURIComponent(id.replace(/^https?:\/\/orcid\.org\//i, ""))}`;
    const idx = ([name, v]) => el("span", {
      class: `idx ${v === true ? "yes" : v === false ? "no" : "unknown"}`,
      title: v === true ? `Indexed in ${name}` : v === false ? `Not indexed in ${name}` : "Not known (the lookup failed or returned nothing)",
      text: `${v === true ? "✓" : v === false ? "✗" : "?"} ${name}`,
    });
    const authors = p.authors || [];
    const author = (a) => el("li", {},
      a.name,
      a.orcid ? link(orcidUrl(a.orcid), "ORCID") : null,
      a.affiliations && a.affiliations.length ? el("small", { text: a.affiliations.join("; ") }) : null);
    const m = p.metrics || {};
    const yearly = (x) => (x ? `${x.value}${x.year ? ` (${x.year})` : ""}` : "?");
    const metric = (label, value, title) => el("span", { class: `idx${value === "?" ? " unknown" : ""}`, title, text: `${label} ${value}` });

    return el("div", {},
      el("p", { class: "turn-label", text: `Uploaded paper · ${pages} page${pages === 1 ? "" : "s"}` }),
      el("article", { class: "answer pdf-card" },
        el("div", { class: "pdf-head" },
          el("span", { class: `badge ${ok ? "ok" : "warn"}`, text: ok ? "Verified" : "Unverified" }),
          !ok && p.reason ? el("span", { text: p.reason }) : null),
        p.title ? el("h2", { class: "pdf-title", text: p.title }) : null,
        venueName ? el("div", { class: "pdf-venue" },
          el("span", { class: "pdf-venue-label", text: `Published in · ${venueKind}` }),
          el("strong", { text: venueName })) : null,
        meta ? el("div", { class: "pdf-meta", text: meta }) : null,
        p.doi ? el("div", { class: "pdf-doi" }, "DOI ", link(`https://doi.org/${encodeURI(p.doi)}`, p.doi)) : null,
        authors.length ? el("ul", { class: "pdf-authors" }, ...authors.slice(0, 10).map(author)) : null,
        // Big collaborations list hundreds of names: show 10, the rest on request.
        authors.length > 10 ? el("details", { class: "pdf-more" },
          el("summary", { text: `Show all ${authors.length} authors` }),
          el("ul", { class: "pdf-authors" }, ...authors.slice(10).map(author))) : null,
        el("div", { class: "idx-row" }, ...Object.entries(p.indexing || {}).map(idx)),
        p.metrics && p.venue ? el("div", { class: "idx-row" },
          metric("2-yr impact", m.two_year_mean_citedness != null ? m.two_year_mean_citedness.toFixed(2) : "?",
            "OpenAlex 2-year mean citedness: the impact-factor formula computed on OpenAlex citation data"),
          metric("CiteScore", yearly(m.citescore), "Scopus CiteScore"),
          metric("SJR", yearly(m.sjr), "SJR journal rank, from Scopus"),
          metric("h-index", m.h_index ?? "?", "Journal h-index (OpenAlex)")) : null,
        el("div", { class: "pdf-note", text: `${p.checked_at ? `Checked on ${p.checked_at}${p.source ? ` via ${p.source}` : ""}. ` : ""}'?' means not known.` })));
  }

  async function uploadPdf(file) {
    if (busy) return;
    if (file.type !== "application/pdf" && !/\.pdf$/i.test(file.name)) return showError("Choose a PDF file.");
    if (file.size > MAX_PDF_BYTES) return showError("That PDF is over 20 MB. Choose a smaller file.");

    showError("");
    main.classList.remove("is-empty");
    setBusy(true);
    // A file chip (icon, name, size), so the upload doesn't read like a typed question.
    const icon = el("span", { class: "file-icon", "aria-hidden": "true" });
    icon.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22"><path d="M7 2.5h7l5 5V20a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 5 20V4A1.5 1.5 0 0 1 6.5 2.5zM14 2.5V8h5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/><text x="12" y="17.5" text-anchor="middle" font-size="6" font-weight="700" fill="currentColor" font-family="sans-serif">PDF</text></svg>';
    const bubble = el("div", { class: "turn-q turn-file" }, icon,
      el("span", { class: "file-info" }, el("span", { class: "file-name", text: file.name }),
        el("small", { text: `PDF · ${(file.size / 1048576).toFixed(1)} MB` })));
    const turn = el("div", {}, loadingNode("Reading the PDF and checking where it was published…"));
    thread.append(bubble, turn);
    scrollToBottom();
    try {
      const data = await api("/api/pdf", file);
      turn.replaceChildren(renderPdfCard(data));
      pdfName = file.name;
      resetBtn.hidden = false;
    } catch (err) {
      bubble.remove();
      turn.remove();
      showError(err.message);
    } finally {
      if (!thread.children.length) main.classList.add("is-empty");
      pdfFile.value = "";
      setBusy(false);
      input.focus();
      scrollToBottom();
    }
  }

  async function submit() {
    const question = input.value.trim().replace(/\s+/g, " ");
    if (busy) return;
    if (!pdfName) return pdfFile.click();
    if (question.length < 3) {
      showError("Enter at least 3 characters.");
      input.focus();
      return;
    }

    showError("");
    main.classList.remove("is-empty");
    input.value = "";
    autosize();
    setBusy(true);
    try {
      await runChat(question);
    } finally {
      if (!thread.children.length) main.classList.add("is-empty");
      autosize();
      setBusy(false);
      input.focus();
      scrollToBottom();
    }
  }

  form.addEventListener("submit", (e) => { e.preventDefault(); submit(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); }
  });
  input.addEventListener("input", () => { autosize(); if (!errorEl.hidden) showError(""); });

  document.querySelectorAll(".example").forEach((chip) => chip.addEventListener("click", () => {
    input.value = chip.textContent;
    autosize();
    input.focus();
  }));

  pdfPick.addEventListener("click", () => pdfFile.click());
  pdfFile.addEventListener("change", () => { if (pdfFile.files[0]) uploadPdf(pdfFile.files[0]); });
  // Drop the PDF on the server too (its text is no longer kept for this session).
  // keepalive: the request still completes while the page is being closed or reloaded.
  const forgetPdf = () => fetch("/api/pdf", { method: "DELETE", headers: { "X-Session-Id": sessionId }, keepalive: true }).catch(() => {});
  // A PDF lives only as long as the page that uploaded it: refresh or close forgets it on the server.
  // ponytail: if this request is lost (browser crash), the server's 50-upload cap evicts the PDF later.
  window.addEventListener("pagehide", () => { if (pdfName) forgetPdf(); });

  pdfClear.addEventListener("click", () => {
    forgetPdf();
    pdfName = null;
    refresh();
    sendBtn.focus();
  });

  resetBtn.addEventListener("click", () => {
    thread.replaceChildren();
    main.classList.add("is-empty");
    if (pdfName) forgetPdf();
    pdfName = null;
    resetBtn.hidden = true;
    input.value = "";
    autosize();
    refresh();
    showError("");
    sendBtn.focus();
  });

  refresh();
})();
