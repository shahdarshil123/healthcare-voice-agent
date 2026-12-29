import { CalendarCheck, Mic, Send, Square } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Button, Card, ErrorMessage, PageHeader, Textarea } from "@/components/ui";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/format";
import type { ChatReply, PendingAction, Source } from "@/lib/types";

interface Message {
  role: "user" | "assistant";
  text: string;
  sources?: Source[];
  /** A change the assistant prepared: shown as a card with Confirm / Not now until the user answers. */
  action?: PendingAction;
  actionOpen?: boolean;
}

const ACTION_TITLES = { book: "New appointment", reschedule: "Move appointment", cancel: "Cancel appointment" };

/**
 * The CareVoice assistant: questions about the hospital, answered from its documents (RAG) and live availability.
 * Typed messages go to /api/chat; a voice recording goes to /api/voice-chat (speech-to-text, then the same answer).
 * The conversation ID lets the server remember earlier messages of this conversation.
 *
 * A signed-in patient can also book, move or cancel: the assistant PREPARES the change and the page shows it on a
 * card. Nothing happens until the user presses Confirm (or answers "yes"); the server checks that, never the AI.
 */
export function AssistantPage() {
  const { user } = useAuth();
  const isPatient = user?.role === "patient";
  const [messages, setMessages] = useState<Message[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [recording, setRecording] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [timing, setTiming] = useState("");
  const recorder = useRef<MediaRecorder | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  // Keep the newest message in view. The braces matter: an effect may only return a clean-up function, and newer
  // browsers make scrollIntoView return a Promise, which React would then try to call (and the page would crash).
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy]);

  function received(reply: ChatReply, heard?: string) {
    setConversationId(reply.conversation_id);
    setMessages((before) => [
      // Only the newest prepared change can be confirmed: older cards close when a new reply arrives.
      ...before.map((message) => ({ ...message, actionOpen: false })),
      ...(heard ? [{ role: "user" as const, text: heard }] : []),
      {
        role: "assistant",
        text: reply.reply,
        sources: reply.sources,
        action: reply.pending_action ?? undefined,
        actionOpen: Boolean(reply.pending_action),
      },
    ]);
    const seconds = reply.total_seconds ?? reply.seconds;
    setTiming(`${seconds ?? "?"} s · ${reply.model} · prompt ${reply.prompt_version}`);
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || busy) return;
    setDraft("");
    setError(null);
    setMessages((before) => [...before, { role: "user", text }]);
    setBusy(true);
    try {
      received(await api.post<ChatReply>("/api/chat", { message: text, conversation_id: conversationId }));
    } catch (problem) {
      setError(problem);
    } finally {
      setBusy(false);
    }
  }

  /** The card's buttons: the server makes (or forgets) exactly the change shown on that card. */
  async function answerCard(action: PendingAction, button: "confirm" | "decline") {
    if (busy || !conversationId) return;
    setError(null);
    setMessages((before) => [
      ...before.map((message) => ({ ...message, actionOpen: false })),
      { role: "user", text: button === "confirm" ? "Confirm" : "Not now" },
    ]);
    setBusy(true);
    try {
      received(
        await api.post<ChatReply>(`/api/chat/actions/${action.action_id}/${button}`, {
          conversation_id: conversationId,
        }),
      );
    } catch (problem) {
      setError(problem);
    } finally {
      setBusy(false);
    }
  }

  async function startRecording() {
    setError(null);
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setError(new Error("The microphone isn't available. Allow microphone access in the browser and try again."));
      return;
    }
    const chunks: Blob[] = [];
    const mic = new MediaRecorder(stream);
    mic.ondataavailable = (event) => chunks.push(event.data);
    mic.onstop = async () => {
      stream.getTracks().forEach((track) => track.stop()); // turn the microphone off
      const form = new FormData();
      form.append("file", new Blob(chunks, { type: mic.mimeType }), "recording.webm");
      if (conversationId) form.append("conversation_id", conversationId);
      setBusy(true);
      try {
        const reply = await api.upload<ChatReply>("/api/voice-chat", form);
        received(reply, reply.transcript);
      } catch (problem) {
        setError(problem);
      } finally {
        setBusy(false);
      }
    };
    mic.start();
    recorder.current = mic;
    setRecording(true);
  }

  function stopRecording() {
    recorder.current?.stop();
    recorder.current = null;
    setRecording(false);
  }

  return (
    <>
      <PageHeader
        title="Assistant"
        description={
          isPatient
            ? "Ask about doctors, free times, or your appointments, or ask it to book, move, or cancel one for you."
            : "Ask about doctors, opening hours, insurance, preparing for a visit, or free appointment times."
        }
        action={
          messages.length > 0 && (
            <Button variant="secondary" size="sm" onClick={() => (setMessages([]), setConversationId(null), setTiming(""))}>
              New conversation
            </Button>
          )
        }
      />
      <Card className="flex h-[65vh] flex-col">
        <div className="flex-1 space-y-3 overflow-y-auto p-5" aria-live="polite">
          {messages.length === 0 && (
            <p className="py-10 text-center text-sm text-slate-500">
              {isPatient
                ? 'Try: "When is my next appointment?" or "Book a follow-up with Dr. Chen next week."'
                : 'Try: "Which cardiologists speak Spanish?" or "When is Dr. Patel free next week?"'}
            </p>
          )}
          {messages.map((message, index) => (
            <div key={index} className={cn("flex", message.role === "user" && "justify-end")}>
              <div
                className={cn(
                  "max-w-[80%] whitespace-pre-wrap rounded-lg px-4 py-2.5 text-sm",
                  message.role === "user" ? "bg-brand-500 text-white" : "bg-slate-100 text-slate-900",
                )}
              >
                {message.text}
                {message.sources && message.sources.length > 0 && (
                  <p className="mt-2 border-t border-slate-200 pt-1.5 text-xs text-slate-500">
                    Sources: {message.sources.map((s) => `${s.title} → ${s.section}`).join(" · ")}
                  </p>
                )}
                {message.action && (
                  <ActionCard
                    action={message.action}
                    open={Boolean(message.actionOpen)}
                    busy={busy}
                    onAnswer={(button) => answerCard(message.action!, button)}
                  />
                )}
              </div>
            </div>
          ))}
          {busy && <p className="text-sm text-slate-500">CareVoice is thinking…</p>}
          <div ref={bottom} />
        </div>

        <form onSubmit={send} className="space-y-2 border-t border-slate-100 p-4">
          <ErrorMessage error={error} />
          <div className="flex items-end gap-2">
            <Textarea
              rows={2}
              placeholder="Type your question…"
              value={draft}
              maxLength={2000}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) send(e);
              }}
              aria-label="Your question"
            />
            <Button type="submit" busy={busy && !recording} disabled={!draft.trim() || recording} aria-label="Send">
              <Send className="h-4 w-4" />
            </Button>
            {recording ? (
              <Button variant="danger" onClick={stopRecording} aria-label="Stop recording">
                <Square className="h-4 w-4" /> Stop
              </Button>
            ) : (
              <Button variant="secondary" onClick={startRecording} disabled={busy} aria-label="Speak">
                <Mic className="h-4 w-4" />
              </Button>
            )}
          </div>
          {timing && <p className="text-xs text-slate-400">{timing}</p>}
          <p className="text-xs text-slate-400">
            The assistant gives general information, not medical advice. In an emergency call 911.
          </p>
        </form>
      </Card>
    </>
  );
}

/** What the assistant prepared, with Confirm / Not now. The summary is written by the server, not the AI. */
function ActionCard({
  action,
  open,
  busy,
  onAnswer,
}: {
  action: PendingAction;
  open: boolean;
  busy: boolean;
  onAnswer: (button: "confirm" | "decline") => void;
}) {
  return (
    <div className="mt-3 rounded-md border border-brand-200 bg-white p-3 text-slate-900" role="group"
         aria-label={ACTION_TITLES[action.kind]}>
      <p className="flex items-center gap-1.5 text-sm font-semibold">
        <CalendarCheck className="h-4 w-4 text-brand-600" /> {ACTION_TITLES[action.kind]}: please check
      </p>
      <p className="mt-1 text-sm">{action.summary}</p>
      {open ? (
        <div className="mt-3 flex gap-2">
          <Button size="sm" busy={busy} variant={action.kind === "cancel" ? "danger" : "primary"}
                  onClick={() => onAnswer("confirm")}>
            Confirm
          </Button>
          <Button size="sm" variant="secondary" disabled={busy} onClick={() => onAnswer("decline")}>
            Not now
          </Button>
        </div>
      ) : (
        <p className="mt-2 text-xs text-slate-500">This card is closed: see the replies below.</p>
      )}
    </div>
  );
}
