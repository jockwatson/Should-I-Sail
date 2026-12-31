import { FormEvent, useEffect, useState } from "react";
import { Check, Send, ShieldAlert, X } from "lucide-react";
import { confirmHitlAction, sendChatMessage } from "../api/client";
import type { PendingConfirmation, UnitSystem } from "../types";

interface MessageItem {
  id: string;
  role: "user" | "agent";
  text: string;
  traceId?: string;
  pendingConfirmation?: PendingConfirmation | null;
}

interface Props {
  token: string;
  unitSystem: UnitSystem;
  durationHours: number;
  initialPrompt?: string | null;
  onClose: () => void;
  onProfileMutated: () => void;
}

const STARTER_PROMPTS = [
  "Is Cowes good for a 4-hour sail right now?",
  "Compare Cowes vs Rutland Water for 4 hours",
  "Raise my max gust limit to 28 knots and switch to imperial",
  "Can I sail in Marseille tomorrow?",
];

export function ChatDrawer({
  token,
  unitSystem,
  durationHours,
  initialPrompt,
  onClose,
  onProfileMutated,
}: Props) {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<MessageItem[]>([
    {
      id: "welcome",
      role: "agent",
      text: "Welcome aboard. Ask Skipper AI about UK coastal or inland sailing windows, tidal evolution, or preference changes.",
    },
  ]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);

  async function submitMessage(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setMessages((prev) => [...prev, { id: `u-${Date.now()}`, role: "user", text: trimmed }]);
    setInput("");
    try {
      const resp = await sendChatMessage(token, {
        session_id: sessionId,
        message: trimmed,
        unit_system: unitSystem,
        duration_hours: durationHours,
      });
      setSessionId(resp.session_id);
      setMessages((prev) => [
        ...prev,
        {
          id: `a-${Date.now()}`,
          role: "agent",
          text: resp.reply,
          traceId: resp.trace_id,
          pendingConfirmation: resp.pending_confirmation,
        },
      ]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          id: `err-${Date.now()}`,
          role: "agent",
          text: `Unable to reach Skipper AI: ${err instanceof Error ? err.message : "Unknown error"}`,
        },
      ]);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (initialPrompt) {
      void submitMessage(initialPrompt);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialPrompt]);

  async function handleConfirm(conf: PendingConfirmation, approved: boolean) {
    if (!sessionId || busy) return;
    setBusy(true);
    try {
      const resp = await confirmHitlAction(token, {
        session_id: sessionId,
        confirmation_id: conf.confirmation_id,
        approved,
      });
      setMessages((prev) => [
        ...prev.map((m) =>
          m.pendingConfirmation?.confirmation_id === conf.confirmation_id
            ? { ...m, pendingConfirmation: null }
            : m,
        ),
        {
          id: `c-${Date.now()}`,
          role: "agent",
          text: resp.reply,
          traceId: resp.trace_id,
        },
      ]);
      if (approved && conf.tool_name === "update_user_sailing_preferences_confirmed") {
        onProfileMutated();
      }
    } finally {
      setBusy(false);
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void submitMessage(input);
  }

  return (
    <div className="overlay" role="dialog" aria-label="Skipper AI Chat">
      <aside className="drawer">
        <div className="panel-header">
          <div>
            <h2 className="panel-title">Skipper AI (Google ADK Multi-Agent)</h2>
            <div className="brand-sub">
              Routing: Flash-Lite (Tools) → 3.8-Flash (Synthesis &amp; Safety Critique)
            </div>
          </div>
          <button type="button" className="btn" id="close-chat-btn" onClick={onClose}>
            <X size={16} />
          </button>
        </div>

        <div className="panel-body">
          <div className="chips">
            {STARTER_PROMPTS.map((prompt) => (
              <button
                key={prompt}
                type="button"
                className="chip"
                onClick={() => void submitMessage(prompt)}
              >
                {prompt}
              </button>
            ))}
          </div>

          {messages.map((msg) => (
            <div key={msg.id} style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div className={`chat-bubble chat-${msg.role}`}>
                {msg.text}
                {msg.traceId && (
                  <div className="chat-meta mono">OTel Trace: {msg.traceId.slice(0, 16)}…</div>
                )}
              </div>

              {msg.pendingConfirmation && (
                <div className="hitl-card" id={`hitl-card-${msg.pendingConfirmation.confirmation_id}`}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <ShieldAlert size={16} color="#9a5204" />
                    <h3 className="hitl-title">{msg.pendingConfirmation.action_title}</h3>
                  </div>
                  <div style={{ fontSize: "0.82rem", color: "#713f12" }}>
                    {msg.pendingConfirmation.hint}
                  </div>
                  <div className="hitl-actions">
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={busy}
                      onClick={() => void handleConfirm(msg.pendingConfirmation!, true)}
                    >
                      <Check size={14} /> Approve
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={busy}
                      onClick={() => void handleConfirm(msg.pendingConfirmation!, false)}
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              )}
            </div>
          ))}
        </div>

        <form className="chat-form" onSubmit={onSubmit}>
          <input
            id="chat-message-input"
            className="text-input"
            placeholder="Ask about UK wind, tides, or session timing..."
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={busy}
          />
          <button
            type="submit"
            id="chat-send-btn"
            className="btn btn-primary"
            disabled={busy || !input.trim()}
          >
            <Send size={14} />
          </button>
        </form>
      </aside>
    </div>
  );
}
