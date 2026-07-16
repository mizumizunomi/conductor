import { useEffect, useMemo, useRef, useState } from "react";
import { filterPaletteItems, movePaletteIndex } from "./commandPaletteState.js";

const ICONS = {
  action: <><path d="M12 3v18M3 12h18" /></>,
  agent: <><circle cx="12" cy="8" r="4" /><path d="M4 21a8 8 0 0 1 16 0" /></>,
  chat: <><path d="M4 5h16v12H9l-5 4z" /></>,
  export: <><path d="M12 3v12m0 0-4-4m4 4 4-4" /><path d="M5 19h14" /></>,
  panel: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M16 4v16" /></>,
  thread: <><path d="M5 5h14M5 12h10M5 19h7" /></>,
  workspace: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M8 4v16m4-11h6m-6 4h6" /></>,
};

function PaletteIcon({ name }) {
  return <svg viewBox="0 0 24 24" aria-hidden="true" className="icon">{ICONS[name] || ICONS.action}</svg>;
}

export default function CommandPalette({ open, items, onClose }) {
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const inputRef = useRef(null);
  const dialogRef = useRef(null);
  const previousFocus = useRef(null);
  const visible = useMemo(() => filterPaletteItems(items, query), [items, query]);

  useEffect(() => {
    if (!open) return;
    previousFocus.current = document.activeElement;
    setQuery("");
    setActive(0);
    window.setTimeout(() => inputRef.current?.focus(), 0);
    return () => previousFocus.current?.focus?.();
  }, [open]);

  useEffect(() => {
    setActive(0);
  }, [query]);

  if (!open) return null;

  const run = (item) => {
    if (!item) return;
    onClose();
    window.setTimeout(() => item.onSelect?.(), 0);
  };

  const onKeyDown = (event) => {
    if (!visible.length && ["ArrowDown", "ArrowUp", "Enter"].includes(event.key)) {
      event.preventDefault();
      return;
    }
    if (event.key === "Tab") {
      const focusable = Array.from(dialogRef.current?.querySelectorAll("input, button:not(:disabled)") || []);
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      setActive((index) => movePaletteIndex(index, 1, visible.length));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive((index) => movePaletteIndex(index, -1, visible.length));
    } else if (event.key === "Enter") {
      event.preventDefault();
      run(visible[active]);
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
    }
  };

  return (
    <div className="palette-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div ref={dialogRef} className="command-palette" role="dialog" aria-modal="true" aria-label="Command palette" onKeyDown={onKeyDown}>
        <div className="palette-search">
          <svg viewBox="0 0 24 24" aria-hidden="true" className="icon"><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></svg>
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search commands, threads, agents…"
            aria-label="Search commands"
          />
          <kbd>esc</kbd>
        </div>
        <div className="palette-results" role="listbox">
          {!visible.length && (
            <div className="palette-empty">No matching command</div>
          )}
          {visible.map((item, index) => (
            <button
              key={item.id}
              className={`palette-row ${active === index ? "active" : ""}`}
              onMouseEnter={() => setActive(index)}
              onClick={() => run(item)}
              role="option"
              aria-selected={active === index}
            >
              <span className="palette-icon"><PaletteIcon name={item.icon} /></span>
              <span className="palette-copy">
                <strong>{item.label}</strong>
                {item.hint && <small>{item.hint}</small>}
              </span>
              <span className="palette-group">{item.group}</span>
            </button>
          ))}
        </div>
        <div className="palette-foot">
          <span><kbd>↑</kbd><kbd>↓</kbd> navigate</span>
          <span><kbd>↵</kbd> open</span>
          <span>Conductor command center</span>
        </div>
      </div>
    </div>
  );
}
