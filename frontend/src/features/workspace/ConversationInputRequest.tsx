import { useState } from "react";
import type { PendingInputRequest } from "./hooks/use-workspace-helpers";
import { visibleQuestionPrompt } from "./lib/input-request";

export function ModeUpgradeChoice({
  uploading,
  onAnswer,
}: {
  uploading: boolean;
  onAnswer: (choice: string) => Promise<void>;
}) {
  const [submitting, setSubmitting] = useState<string | null>(null);

  async function choose(choice: string) {
    setSubmitting(choice);
    try {
      await onAnswer(choice);
    } finally {
      setSubmitting(null);
    }
  }

  return (
    <section className="ws-mode-choice" aria-label="模式确认" aria-busy={submitting !== null}>
      <p>这项操作需要工作模式</p>
      <div className="ws-mode-choice-actions">
        <button
          type="button"
          className="ws-primary-button"
          disabled={uploading || submitting !== null}
          onClick={() => void choose("upgrade_work")}
        >
          {submitting === "upgrade_work" ? "正在切换…" : "升级为工作模式"}
        </button>
        <button
          type="button"
          className="ws-secondary-button"
          disabled={uploading || submitting !== null}
          onClick={() => void choose("keep_chat")}
        >
          {submitting === "keep_chat" ? "正在确认…" : "保持聊天模式"}
        </button>
      </div>
    </section>
  );
}

export function ConversationInputRequest({
  inputRequest,
  uploading,
  onAnswer,
  onRetry,
}: {
  inputRequest?: PendingInputRequest;
  uploading: boolean;
  onAnswer: (choice: unknown) => Promise<void>;
  onRetry?: () => void;
}) {
  const [answers, setAnswers] = useState<Record<string, string>>({});

  if (!inputRequest) {
    return (
      <div className="ws-run-status ws-run-status-waiting" role="status">
        <p>正在加载需要补充的问题…</p>
        {onRetry && <button className="ws-text-button" onClick={onRetry}>重新处理本任务</button>}
      </div>
    );
  }

  if (inputRequest.kind === "mode_upgrade") {
    return <ModeUpgradeChoice uploading={uploading} onAnswer={(c) => onAnswer(c)} />;
  }

  const questions = inputRequest.questions && inputRequest.questions.length > 0 ? inputRequest.questions : null;
  if (questions) {
    const canSubmit = questions.every((q) => !q.required || Boolean((answers[q.key] || "").trim()));
    return (
      <div className="ws-run-status ws-run-status-waiting" role="status">
        <p>{inputRequest.question}</p>
        <div className="ws-waiting-questions">
          {questions.map((q) => (
            <div key={q.key} style={{ display: "grid", gap: 6 }}>
              {visibleQuestionPrompt(inputRequest.question, q.prompt, questions.length) && (
                <span className="ws-muted" style={{ fontSize: 13 }}>{q.prompt}</span>
              )}
              {q.options.length > 0 && (
                <div className="ws-waiting-options">
                  {q.options.map((opt) => {
                    const active = answers[q.key] === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        disabled={uploading}
                        className={active ? "ws-primary-button ws-waiting-option-primary" : "ws-text-button ws-waiting-option-secondary"}
                        onClick={() => setAnswers((prev) => ({ ...prev, [q.key]: opt.value }))}
                      >
                        {opt.label}
                      </button>
                    );
                  })}
                </div>
              )}
              {q.allow_free_text !== false && (
                <input
                  type="text"
                  className="ws-field"
                  style={{ padding: "6px 10px", fontSize: 13 }}
                  placeholder="或输入补充说明"
                  value={answers[q.key] || ""}
                  onChange={(e) => setAnswers((prev) => ({ ...prev, [q.key]: e.target.value }))}
                />
              )}
            </div>
          ))}
        </div>
        <div className="ws-waiting-options" style={{ marginTop: 10 }}>
          <button
            type="button"
            className="ws-primary-button ws-button-compact"
            disabled={uploading || !canSubmit}
            onClick={() => void onAnswer({ answers })}
          >
            提交确认
          </button>
          {onRetry && <button className="ws-text-button" onClick={onRetry}>重新处理本任务</button>}
        </div>
      </div>
    );
  }

  return (
    <div className="ws-run-status ws-run-status-waiting" role="status">
      <p>{inputRequest.question}</p>
      {inputRequest.options.length > 0 && (
        <div className="ws-waiting-options">
          {inputRequest.options.map((opt, idx) => (
            <button
              key={opt.value}
              type="button"
              disabled={uploading}
              className={idx === 0 ? "ws-primary-button ws-waiting-option-primary" : "ws-text-button ws-waiting-option-secondary"}
              onClick={() => void onAnswer(opt.value)}
            >
              {opt.label}
            </button>
          ))}
        </div>
      )}
      <p className="ws-muted">
        {inputRequest.options.length > 0
          ? "可直接点击上方选项确认，或在下方补充具体要求后发送。"
          : "请在下方输入补充信息后发送。"}
      </p>
      {onRetry && <button className="ws-text-button" onClick={onRetry}>重新处理本任务</button>}
    </div>
  );
}
