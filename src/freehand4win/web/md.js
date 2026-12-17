/* Zero-dependency XSS-safe Markdown & Unified Diff renderer for freehand4win */
(function () {
  function esc(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function inline(text) {
    let out = esc(text);
    // Inline code first via placeholder so formatting doesn't touch code contents.
    const codes = [];
    out = out.replace(/`([^`\n]+)`/g, (_, c) => {
      codes.push(`<code class="inline-code">${c}</code>`);
      return `\x00CODE${codes.length - 1}\x00`;
    });
    // Links [label](url) — allow http(s) only
    out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    out = out.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/__([^_\n]+)__/g, "<strong>$1</strong>");
    out = out.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    out = out.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
    out = out.replace(/\x00CODE(\d+)\x00/g, (_, i) => codes[Number(i)]);
    return out;
  }

  function renderMarkdown(src) {
    const lines = String(src || "").replace(/\r\n/g, "\n").split("\n");
    const html = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      // Fenced code block
      const fence = line.match(/^```([\w.+-]*)\s*$/);
      if (fence) {
        const lang = fence[1] || "text";
        const body = [];
        i++;
        while (i < lines.length && !lines[i].startsWith("```")) {
          body.push(lines[i]);
          i++;
        }
        i++;
        const raw = body.join("\n");
        html.push(
          `<div class="code-block">` +
            `<div class="code-head"><span>${esc(lang)}</span>` +
              `<div class="code-actions">` +
                `<button type="button" data-code-wrap>Wrap</button>` +
                `<button type="button" data-code-copy>Copy</button>` +
              `</div>` +
            `</div>` +
            `<pre><code>${esc(raw)}</code></pre>` +
          `</div>`
        );
        continue;
      }

      if (!line.trim()) {
        i++;
        continue;
      }

      // Headings
      const h = line.match(/^(#{1,4})\s+(.+)$/);
      if (h) {
        const lvl = h[1].length;
        html.push(`<h${lvl}>${inline(h[2])}</h${lvl}>`);
        i++;
        continue;
      }

      // Horizontal rule
      if (/^(\*{3,}|-{3,}|_{3,})\s*$/.test(line)) {
        html.push("<hr>");
        i++;
        continue;
      }

      // Blockquote
      if (line.startsWith(">")) {
        const q = [];
        while (i < lines.length && lines[i].startsWith(">")) {
          q.push(lines[i].replace(/^>\s?/, ""));
          i++;
        }
        html.push(`<blockquote>${renderMarkdown(q.join("\n"))}</blockquote>`);
        continue;
      }

      // Simple Markdown Table
      if (line.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
        const splitRow = (r) => r.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        const headers = splitRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
          rows.push(splitRow(lines[i]));
          i++;
        }
        html.push(
          "<table><thead><tr>" +
          headers.map((c) => `<th>${inline(c)}</th>`).join("") +
          "</tr></thead><tbody>" +
          rows.map((r) => "<tr>" + r.map((c) => `<td>${inline(c)}</td>`).join("") + "</tr>").join("") +
          "</tbody></table>"
        );
        continue;
      }

      // Unordered list
      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*[-*+]\s+/, ""));
          i++;
        }
        html.push("<ul>" + items.map((it) => `<li>${inline(it)}</li>`).join("") + "</ul>");
        continue;
      }

      // Ordered list
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(lines[i].replace(/^\s*\d+\.\s+/, ""));
          i++;
        }
        html.push("<ol>" + items.map((it) => `<li>${inline(it)}</li>`).join("") + "</ol>");
        continue;
      }

      // Paragraph
      const para = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !lines[i].startsWith("```") &&
        !/^(#{1,4})\s+/.test(lines[i]) &&
        !lines[i].startsWith(">") &&
        !/^\s*[-*+]\s+/.test(lines[i]) &&
        !/^\s*\d+\.\s+/.test(lines[i])
      ) {
        para.push(lines[i]);
        i++;
      }
      html.push(`<p>${para.map(inline).join("<br>")}</p>`);
    }
    return html.join("");
  }

  function renderDiff(diffText) {
    if (!diffText || !diffText.trim()) return "";
    return diffText
      .replace(/\r\n/g, "\n")
      .split("\n")
      .map((line) => {
        let cls = "";
        if (line.startsWith("diff --git") || line.startsWith("+++") || line.startsWith("---")) cls = "hdr";
        else if (line.startsWith("@@")) cls = "hunk";
        else if (line.startsWith("+")) cls = "add";
        else if (line.startsWith("-")) cls = "del";
        return `<div class="diff-line ${cls}">${esc(line)}</div>`;
      })
      .join("");
  }

  // Event delegation for code block Copy & Wrap buttons
  document.addEventListener("click", (e) => {
    const copyBtn = e.target.closest("[data-code-copy]");
    if (copyBtn) {
      const code = copyBtn.closest(".code-block")?.querySelector("code")?.textContent || "";
      navigator.clipboard?.writeText(code).then(() => {
        const orig = copyBtn.textContent;
        copyBtn.textContent = "Copied";
        setTimeout(() => { copyBtn.textContent = orig; }, 1200);
      });
      return;
    }
    const wrapBtn = e.target.closest("[data-code-wrap]");
    if (wrapBtn) {
      wrapBtn.closest(".code-block")?.classList.toggle("wrap");
    }
  });

  window.FH4W_MD = { render: renderMarkdown, renderDiff, esc };
})();
