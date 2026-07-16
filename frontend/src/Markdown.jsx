// Minimal, dependency-free Markdown renderer for chat replies.
//
// Agent output is untrusted text, so everything is HTML-escaped FIRST and only
// then are a small set of inline/block patterns turned into elements. No
// dangerouslySetInnerHTML on raw model output, no external library, no CSP
// concerns — just the subset that actually shows up in agent answers:
// fenced code, inline code, bold, italic, headings, and bullet lists.

function escapeHtml(s) {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

// Inline spans, applied to already-escaped text. Order matters: code first so
// its contents are not re-processed for bold/italic.
function inline(escaped) {
  return escaped
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*]+)\*/g, "<em>$1</em>")
    .replace(/\b_([^_]+)_\b/g, "<em>$1</em>");
}

// Split into blocks, rendering fenced code verbatim and everything else through
// the inline pass. Returns an array of {type, html} the component maps to JSX.
function toBlocks(src) {
  const lines = src.split("\n");
  const blocks = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block — capture until the closing fence, escape but do NOT
    // run inline formatting inside it (code is literal).
    if (line.trimStart().startsWith("```")) {
      const code = [];
      i++;
      while (i < lines.length && !lines[i].trimStart().startsWith("```")) {
        code.push(lines[i]);
        i++;
      }
      i++; // skip closing fence
      blocks.push({ type: "code", html: escapeHtml(code.join("\n")) });
      continue;
    }

    // Heading (# .. ######)
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      const level = heading[1].length;
      blocks.push({ type: `h${level}`, html: inline(escapeHtml(heading[2])) });
      i++;
      continue;
    }

    // Bullet list — consume consecutive - / * items into one <ul>.
    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(inline(escapeHtml(lines[i].replace(/^\s*[-*]\s+/, ""))));
        i++;
      }
      blocks.push({ type: "ul", items });
      continue;
    }

    // Blank line — paragraph break, skip.
    if (line.trim() === "") {
      i++;
      continue;
    }

    // Paragraph — gather until a blank line or a block-starting line.
    const para = [];
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !lines[i].trimStart().startsWith("```") &&
      !/^(#{1,6})\s+/.test(lines[i]) &&
      !/^\s*[-*]\s+/.test(lines[i])
    ) {
      para.push(lines[i]);
      i++;
    }
    blocks.push({ type: "p", html: inline(escapeHtml(para.join("\n"))) });
  }

  return blocks;
}

export default function Markdown({ text }) {
  const blocks = toBlocks(text || "");
  return (
    <div className="md">
      {blocks.map((b, idx) => {
        if (b.type === "code") {
          return (
            <pre className="md-code" key={idx}>
              <code dangerouslySetInnerHTML={{ __html: b.html }} />
            </pre>
          );
        }
        if (b.type === "ul") {
          return (
            <ul key={idx}>
              {b.items.map((it, j) => (
                <li key={j} dangerouslySetInnerHTML={{ __html: it }} />
              ))}
            </ul>
          );
        }
        if (/^h[1-6]$/.test(b.type)) {
          const Tag = b.type;
          return <Tag key={idx} dangerouslySetInnerHTML={{ __html: b.html }} />;
        }
        return <p key={idx} dangerouslySetInnerHTML={{ __html: b.html }} />;
      })}
    </div>
  );
}
