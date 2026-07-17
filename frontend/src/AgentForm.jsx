import { useEffect, useState } from "react";
import { effortOptions, normalizeEffort } from "./effortState.js";

// Derive a filename-safe id from the display name so Roman doesn't have to think
// about it. Mirrors the backend's rule (lowercase kebab); the backend validates
// again and is the real gate.
function slugify(name) {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 63);
}

const EMPTY = {
  id: "",
  name: "",
  description: "",
  prompt: "",
  engine: "claude",
  model: "sonnet",
  effort: "high",
  thinking: true,
  sandbox: "", // codex only: "" (read-only) | workspace-write | danger-full-access
  permission_mode: "plan",
  tools: [],
  disallowed_tools: [],
};

export default function AgentForm({ agent, caps, onSave, onCancel, onDelete }) {
  const [form, setForm] = useState(EMPTY);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  // An id is a filename: renaming an existing agent would orphan the old file,
  // so the field is locked once saved and only auto-derives for a new agent.
  const isEdit = Boolean(agent);

  useEffect(() => {
    const next = agent ? { ...EMPTY, ...agent } : { ...EMPTY };
    if (next.engine === "claude" && !next.permission_mode) next.permission_mode = "plan";
    if (next.engine === "claude" && next.thinking == null) next.thinking = true;
    setForm(next);
    setError(null);
  }, [agent]);

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }));

  const onNameChange = (v) => {
    setForm((f) => ({
      ...f,
      name: v,
      id: isEdit ? f.id : slugify(v),
    }));
  };

  const onEngineChange = (next) => {
    setForm((current) => ({
      ...current,
      engine: next,
      model: next === "claude" ? "sonnet" : caps?.codex_model ?? "gpt-5.6-sol",
      effort: normalizeEffort(caps, next, current.effort),
    }));
  };

  const submit = async () => {
    setError(null);
    if (!form.name.trim()) return setError("Имя обязательно");
    if (!form.id.trim()) return setError("Не удалось вывести id из имени - используй латиницу");
    if (!form.prompt.trim()) return setError("Системный промпт обязателен");

    setBusy(true);
    try {
      await onSave(form);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };

  const claudeModels = Object.keys(caps?.claude_models ?? { sonnet: 1, opus: 1 });

  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>{isEdit ? `Агент: ${agent.name}` : "Новый агент"}</h2>
          <button className="icon-btn" onClick={onCancel} title="Закрыть">
            ✕
          </button>
        </div>

        <div className="modal-body">
          <label className="field">
            <span>Имя</span>
            <input
              value={form.name}
              onChange={(e) => onNameChange(e.target.value)}
              placeholder="Code Reviewer"
              autoFocus
            />
          </label>

          <label className="field">
            <span>id {isEdit && <em className="muted">(нельзя менять)</em>}</span>
            <input value={form.id} disabled readOnly />
          </label>

          <label className="field">
            <span>Описание</span>
            <input
              value={form.description}
              onChange={(e) => set("description", e.target.value)}
              placeholder="Когда звать этого агента"
            />
          </label>

          <div className="field-row">
            <label className="field">
              <span>Движок</span>
              <select value={form.engine} onChange={(e) => onEngineChange(e.target.value)}>
                {(caps?.engines ?? ["claude", "codex"]).map((e) => (
                  <option key={e} value={e}>
                    {e}
                  </option>
                ))}
              </select>
            </label>

            <label className="field">
              <span>Модель</span>
              {form.engine === "claude" ? (
                <select value={form.model} onChange={(e) => set("model", e.target.value)}>
                  {claudeModels.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              ) : (
                <input value={caps?.codex_model ?? "gpt-5.6-sol"} disabled readOnly />
              )}
            </label>

            <label className="field">
              <span>Нагрузка</span>
              <select value={form.effort} onChange={(e) => set("effort", e.target.value)}>
                {effortOptions(caps, form.engine).map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {/* Sandbox: codex only. This is what lets the orchestrator delegate
              real file-writing to this agent. */}
          {form.engine === "codex" && (
            <label className="field">
              <span>Максимальный доступ агента (Codex)</span>
              <select value={form.sandbox} onChange={(e) => set("sandbox", e.target.value)}>
                <option value="">только чтение (read-only)</option>
                <option value="workspace-write">запись в рабочей папке (workspace-write)</option>
                <option value="danger-full-access">полный доступ (danger-full-access)</option>
              </select>
            </label>
          )}

          {form.engine === "claude" && (
            <>
              <label className="field checkbox-field">
                <input
                  type="checkbox"
                  checked={form.thinking ?? true}
                  onChange={(e) => set("thinking", e.target.checked)}
                />
                <span>Thinking по умолчанию для этого агента</span>
              </label>
              <label className="field">
                <span>Permission mode</span>
                <select value={form.permission_mode || "plan"} onChange={(e) => set("permission_mode", e.target.value)}>
                  <option value="plan">plan (read-only)</option>
                  <option value="default">default</option>
                  <option value="dontAsk">dontAsk</option>
                  <option value="acceptEdits">acceptEdits</option>
                  <option value="auto">auto</option>
                </select>
              </label>
              <div className="field-row">
                <label className="field">
                  <span>Allowed tools</span>
                  <input
                    value={(form.tools || []).join(", ")}
                    onChange={(e) => set("tools", e.target.value.split(",").map((v) => v.trim()).filter(Boolean))}
                    placeholder="Read, Glob, Grep"
                  />
                </label>
                <label className="field">
                  <span>Disallowed tools</span>
                  <input
                    value={(form.disallowed_tools || []).join(", ")}
                    onChange={(e) => set("disallowed_tools", e.target.value.split(",").map((v) => v.trim()).filter(Boolean))}
                    placeholder="Write, Edit, Bash"
                  />
                </label>
              </div>
            </>
          )}

          <label className="field">
            <span>Системный промпт</span>
            <textarea
              value={form.prompt}
              onChange={(e) => set("prompt", e.target.value)}
              placeholder="Кто этот агент и как он работает…"
              rows={8}
            />
          </label>

          {error && <div className="form-error">{error}</div>}
        </div>

        <div className="modal-foot">
          {isEdit && agent.editable && (
            <button className="danger" onClick={() => onDelete(agent.id)} disabled={busy}>
              Удалить
            </button>
          )}
          <span className="spacer" />
          <button onClick={onCancel} disabled={busy}>
            Отмена
          </button>
          <button className="send" onClick={submit} disabled={busy}>
            {busy ? "…" : "Сохранить"}
          </button>
        </div>
      </div>
    </div>
  );
}
