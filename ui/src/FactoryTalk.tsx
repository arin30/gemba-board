// The "Talk to the factory" page: a chat with the factory lead. GET /api/factory/talk gives the conversation
// (factory_routes.py, api_factory_talk). The lead's answer comes piece by piece from /factory/talk/{id}/answer. While the lead
// is silent, the board sends "waiting" with the seconds since the lead began, and the page shows them.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import Button from "@atlaskit/button/new";
import Heading from "@atlaskit/heading";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import TextArea from "@atlaskit/textarea";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";

const examples = ["What is the factory working on now?", "Is anything waiting for me?", "What was finished this week?"];

// Sends one command to the board. The board accepts a form post only. Each command has a key of its own,
// so the board records a command one time when the browser sends it two times.
async function command(path: string, csrf: string, fields: Record<string, string> = {}) {
  const response = await fetch(path, { method: "POST", body: new URLSearchParams({ csrf, key: crypto.randomUUID(), ...fields }) });
  if (!response.ok) throw new Error(`${path} answered ${response.status}`);
  return response.json();
}

function time(created_at: string) {
  return new Date(created_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}

// One message. The reader's messages are at the right, and the factory's are at the left.
function Bubble(props: { mine: boolean; label: string; children: ReactNode }) {
  return (
    <div style={{ alignSelf: props.mine ? "flex-end" : "flex-start", maxWidth: "min(46rem, 88%)" }}>
      <Stack space="space.050">
        <Text size="small" color="color.text.subtlest" align={props.mine ? "end" : "start"}>{props.label}</Text>
        <div
          style={{
            background: token(props.mine ? "color.background.selected" : "color.background.neutral"),
            borderRadius: token("radius.xlarge"),
            padding: `${token("space.150")} ${token("space.200")}`,
            overflowWrap: "anywhere",
            overflowX: "auto", // a wide table in an answer moves sideways in its bubble
          }}
        >
          {props.children}
        </div>
      </Stack>
    </div>
  );
}

function Thinking(props: { text: string }) {
  return (
    <details>
      <summary><Text size="small" color="color.text.subtle">Thinking</Text></summary>
      <div style={{ whiteSpace: "pre-wrap" }}><Text size="small" color="color.text.subtle">{props.text}</Text></div>
    </details>
  );
}

const noAnswer = { thinking: "", text: "", waited: "", state: "working" as "working" | "reconnecting" | "complete" | "failed", reason: "" };

// What the reader sees above the answer while it is not complete.
function waitingLabel(answer: typeof noAnswer) {
  if (answer.state === "reconnecting") return "The connection to the board broke. The page connects again…";
  if (answer.state !== "working") return "Factory";
  return `The factory is working on your answer…${answer.waited && ` ${answer.waited} seconds`}`;
}

export default function FactoryTalk({ data }: { data: api.FactoryTalk }) {
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState("");
  const [confirming, setConfirming] = useState(false);
  // The page gets its data again every 5 seconds. Until then, these two hold what the reader did a moment ago:
  // the message that the reader sent, and the last message of a conversation that the reader cleared.
  const [sent, setSent] = useState<api.FactoryMessage>();
  const [clearedTo, setClearedTo] = useState(0);
  const [answer, setAnswer] = useState(noAnswer);
  const [attempt, setAttempt] = useState(0);

  const known = data.messages.some((message) => message.id === sent?.id);
  const messages = [...data.messages, ...(sent && !known ? [sent] : [])].filter((message) => message.id > clearedTo);
  // The factory answers the newest message when that message has no answer yet.
  const last = messages[messages.length - 1];
  const asked = data.can_send && last?.role === "owner" ? last.id : undefined;

  useEffect(() => {
    if (asked === undefined) return;
    setAnswer(noAnswer);
    const stream = new EventSource(`/factory/talk/${asked}/answer`);
    const add = (part: "thinking" | "text") => (event: MessageEvent) =>
      setAnswer((now) => ({ ...now, [part]: now[part] + JSON.parse(event.data) }));
    // The browser connects again by itself when the connection breaks, and the board then sends the answer from
    // its start. So each connection starts with an empty answer.
    stream.addEventListener("open", () => setAnswer(noAnswer));
    stream.addEventListener("thinking", add("thinking"));
    stream.addEventListener("text", add("text"));
    stream.addEventListener("waiting", (event) => setAnswer((now) => ({ ...now, waited: JSON.parse(event.data) })));
    stream.addEventListener("done", () => {
      stream.close();
      setAnswer((now) => ({ ...now, state: "complete" }));
    });
    // The board sends "error" with the cause. The browser sends "error" with no data when the connection breaks:
    // it connects again by itself, unless the board refused the connection.
    stream.addEventListener("error", (event) => {
      const cause = (event as MessageEvent).data;
      if (!cause && stream.readyState !== EventSource.CLOSED) return setAnswer({ ...noAnswer, state: "reconnecting" });
      stream.close();
      setAnswer((now) => ({ ...now, state: "failed", reason: cause ? JSON.parse(cause) : "The page cannot reach the board." }));
    });
    return () => stream.close();
  }, [asked, attempt]);

  // The chat fills the window below the page header. The message list scrolls inside the chat.
  const frame = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  const [height, setHeight] = useState(480);
  // True while the reader is at the newest message. The list then follows new text. It stays where it is while
  // the reader reads older messages.
  const atEnd = useRef(true);
  const placed = useRef(0); // where follow() put the list
  function fit() {
    const top = frame.current!.getBoundingClientRect().top + window.scrollY;
    setHeight(Math.max(320, window.innerHeight - top - 24));
  }
  function follow() {
    if (!atEnd.current) return;
    list.current!.scrollTop = list.current!.scrollHeight;
    placed.current = list.current!.scrollTop;
  }
  useLayoutEffect(() => {
    fit();
    follow();
  });
  useEffect(() => {
    window.addEventListener("resize", fit);
    // The messages also become higher without new data, for example when the fonts arrive.
    const grown = new ResizeObserver(follow);
    grown.observe(content.current!);
    return () => {
      window.removeEventListener("resize", fit);
      grown.disconnect();
    };
  }, []);

  async function send() {
    const body = draft.trim();
    if (!body || sending) return;
    setSending(true);
    setProblem("");
    try {
      const { id } = await command("/api/factory/talk", data.csrf, { body });
      setSent({ id, role: "owner", body, html: null, thinking: "", created_at: new Date().toISOString() });
      setDraft("");
      atEnd.current = true;
    } catch {
      setProblem("Your message was not sent. Try again.");
    }
    setSending(false);
  }

  async function startNewConversation() {
    setProblem("");
    try {
      await command("/api/factory/talk/clear", data.csrf);
      setClearedTo(last.id);
    } catch {
      setProblem("The new conversation did not start. Try again.");
    }
    setConfirming(false);
  }

  return (
    <div ref={frame} style={{ height, display: "flex", flexDirection: "column", gap: token("space.150") }}>
      {messages.length > 0 && data.can_send && (
        <Inline space="space.100" alignInline="end" alignBlock="center" shouldWrap>
          {confirming ? (
            <>
              <Text>Start a new conversation? You will not see this one again.</Text>
              <Button appearance="primary" onClick={startNewConversation}>Start new</Button>
              <Button appearance="subtle" onClick={() => setConfirming(false)}>Cancel</Button>
            </>
          ) : (
            <Button onClick={() => setConfirming(true)}>New conversation</Button>
          )}
        </Inline>
      )}

      <div
        ref={list}
        role="log"
        aria-label="Conversation"
        onScroll={(event) => {
          const view = event.currentTarget;
          // At the position where follow() put it, the list did not move by the reader's hand: the messages became higher.
          atEnd.current = view.scrollTop === placed.current || view.scrollHeight - view.scrollTop - view.clientHeight < 40;
        }}
        style={{ flex: 1, overflowY: "auto" }}
      >
        <div
          ref={content}
          // The padding at the right keeps the messages clear of the scroll bar.
          style={{ minHeight: "100%", boxSizing: "border-box", display: "flex", flexDirection: "column", gap: token("space.250"), padding: `${token("space.100")} ${token("space.250")} ${token("space.100")} ${token("space.100")}` }}
        >
          {messages.length === 0 && (
            <div style={{ margin: "auto", textAlign: "center" }}>
              <Stack space="space.200" alignInline="center">
                <Heading size="medium" as="h2">Ask the factory</Heading>
                <Text color="color.text.subtle">{data.can_send ? "Ask a question, or say what you want done." : "No messages yet."}</Text>
                {data.can_send && examples.map((example) => (
                  <Button
                    key={example}
                    onClick={() => {
                      setDraft(example);
                      box.current?.focus();
                    }}
                  >
                    {example}
                  </Button>
                ))}
              </Stack>
            </div>
          )}

          {messages.map((message) =>
            message.role === "owner" ? (
              <Bubble key={message.id} mine label={`You · ${time(message.created_at)}`}>
                <div style={{ whiteSpace: "pre-wrap" }}>{message.body}</div>
              </Bubble>
            ) : (
              <Bubble key={message.id} mine={false} label={`Factory · ${time(message.created_at)}`}>
                <Stack space="space.100">
                  {message.thinking && <Thinking text={message.thinking} />}
                  {/* The board escaped the answer's text before it added the formatting (chat_format.py). */}
                  <div dangerouslySetInnerHTML={{ __html: message.html! }} />
                </Stack>
              </Bubble>
            ),
          )}

          {asked !== undefined && (
            <Bubble mine={false} label={waitingLabel(answer)}>
              <Stack space="space.100">
                {answer.thinking && <Thinking text={answer.thinking} />}
                {answer.text && <div style={{ whiteSpace: "pre-wrap" }}>{answer.text}</div>}
                {answer.state === "failed" && (
                  <Stack space="space.100" alignInline="start">
                    <Text>{answer.reason}</Text>
                    <Button onClick={() => setAttempt(attempt + 1)}>Ask again</Button>
                  </Stack>
                )}
              </Stack>
            </Bubble>
          )}
        </div>
      </div>

      {problem && <div role="alert"><Text color="color.text.danger">{problem}</Text></div>}

      {data.can_send ? (
        <Inline space="space.100" alignBlock="end">
          <div style={{ flex: 1 }}>
            <TextArea
              ref={box}
              aria-label="Message"
              placeholder="Ask the factory…"
              value={draft}
              maxLength={16384}
              minimumRows={1}
              maxHeight="30vh"
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                // Enter sends. Shift+Enter makes a new line. Enter also chooses a word in some keyboards; that is not a send.
                if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
                event.preventDefault();
                send();
              }}
            />
          </div>
          <Button appearance="primary" isDisabled={!draft.trim()} isLoading={sending} onClick={send}>Send</Button>
        </Inline>
      ) : (
        <Text color="color.text.subtle">You can read this conversation. You cannot send messages here.</Text>
      )}
    </div>
  );
}
