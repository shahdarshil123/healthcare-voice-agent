import { Mic, Send, Square } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Button, Card, ErrorMessage, PageHeader, Textarea } from "@/components/ui";
import { api } from "@/lib/api";
import { cn } from "@/lib/format";
import type { ChatReply, Source } from "@/lib/types";

interface Message {
  role: "user" | "assistant";
  text: string;
  sources?: Source[];
}

/**
 * The CareVoice assistant: questions about the hospital, answered from its documents (RAG) and live availability.
 * Typed messages go to /api/chat; a voice recording goes to /api/voice-chat (speech-to-text, then the same answer).
 * The conversation ID lets the server remember earlier messages of this conversation.
 */
export function AssistantPage() {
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
      ...before,
      ...(heard ? [{ role: "user" as const, text: heard }] : []),
      { role: "assistant", text: reply.reply, sources: reply.sources },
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
        description="Ask about doctors, opening hours, insurance, preparing for a visit, or free appointment times."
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
              Try: "Which cardiologists speak Spanish?" or "When is Dr. Patel free next week?"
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
