// The work item page. GET /api/work/{id} gives the data (work_routes.py, api_work_item).
// The page answers these questions in this order: where the item is now, what waits for the reader, and what the
// agent does on it. The messages and the history come after. Two folds end the page: the forms that an owner
// uses seldom, and the details that only some readers need.
import { useState } from "react";
import type { CSSProperties, FormEvent, ReactNode } from "react";
import Button from "@atlaskit/button/new";
import Heading from "@atlaskit/heading";
import Lozenge from "@atlaskit/lozenge";
import { Inline, Stack, Text } from "@atlaskit/primitives/compiled";
import SectionMessage from "@atlaskit/section-message";
import TextArea from "@atlaskit/textarea";
import Textfield from "@atlaskit/textfield";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";
import { WorkLink } from "./Table";

const card: CSSProperties = { padding: token("space.200"), border: `1px solid ${token("color.border")}`, borderRadius: token("radius.large") };
const waitingCard: CSSProperties = { ...card, borderColor: token("color.border.warning"), background: token("color.background.warning") };
// A text that a person or an agent wrote keeps its line ends, and a long word does not make the page wider.
const written: CSSProperties = { whiteSpace: "pre-wrap", overflowWrap: "anywhere" };
const select: CSSProperties = {
  font: token("font.body"),
  color: token("color.text"),
  background: token("color.background.input"),
  border: `1px solid ${token("color.border.input")}`,
  borderRadius: token("radius.small"),
  padding: token("space.075"),
  maxWidth: "100%",
};

function Section(props: { title: string; children: ReactNode }) {
  return (
    <Stack space="space.150">
      <Heading size="medium" as="h2">{props.title}</Heading>
      {props.children}
    </Stack>
  );
}

const steps = ["New", "Plan", "Ready", "Work", "Completed"];

// How far a request is on its way from new to done.
function Steps({ at }: { at: number }) {
  return (
    <ol aria-label="Progress" style={{ display: "flex", gap: token("space.050"), listStyle: "none", padding: 0, margin: 0, maxWidth: "36rem" }}>
      {steps.map((name, step) => (
        <li
          key={name}
          aria-current={step === at ? "step" : undefined}
          style={{ flex: 1, margin: 0, paddingTop: token("space.075"), borderTop: `4px solid ${token(step <= at ? "color.border.brand" : "color.border")}` }}
        >
          <Text size="small" weight={step === at ? "bold" : "regular"} color={step === at ? "color.text" : "color.text.subtle"}>{name}</Text>
        </li>
      ))}
    </ol>
  );
}

// The input type of the browser for a kind of field. Each other kind is a plain text field.
const inputType: Partial<Record<api.ItemField["kind"], string>> = { number: "number", time: "datetime-local", password: "password", new_password: "password", secret: "password" };

// One field of a form. The field gets its start value one time. So the text that the reader types stays in the
// field when the page gets its data again.
function Field({ field }: { field: api.ItemField }) {
  // A hidden field holds data of the board, such as the version of the item, and changes with it.
  if (field.kind === "hidden") return <input type="hidden" name={field.name} value={field.value} />;
  if (field.kind === "check") {
    return (
      <label>
        <input type="checkbox" name={field.name} value={field.value} defaultChecked={field.on} /> {field.label}
      </label>
    );
  }
  return (
    <label>
      <Stack space="space.050">
        <Text size="small" weight="medium" color="color.text.subtle">{field.label}</Text>
        {field.kind === "long" ? (
          <TextArea name={field.name} defaultValue={field.value} isRequired={field.required} resize="vertical" autoComplete="off" />
        ) : field.kind === "choice" ? (
          <select name={field.name} style={select} defaultValue={field.value || undefined}>
            {field.options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
          </select>
        ) : (
          <Textfield
            name={field.name}
            defaultValue={field.value}
            isRequired={field.required}
            type={inputType[field.kind] ?? "text"}
            min={field.min}
            autoComplete={field.kind === "password" ? "current-password" : field.kind === "new_password" ? "new-password" : "off"}
          />
        )}
      </Stack>
    </label>
  );
}

// One form. The board's form routes accept a form post only, and they answer a good save with the address of the
// page to show next. The Settings page, the Improvements page and the Personal settings page use this form too.
export function Form({ form, csrf }: { form: api.ItemForm; csrf: string }) {
  // The board records a save one time for one key. The form keeps its key until the board answers. So a second
  // send after a lost answer does not save two times.
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [sending, setSending] = useState(false);
  const [refusal, setRefusal] = useState("");
  // The board asks the reader to confirm a change with a large effect: it answers the first send
  // with the effect and the label of the button. That button sends the same fields again with confirm=yes.
  const [confirm, setConfirm] = useState<{ effect: string; button: string }>();

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    // The button that the reader used is a field too: a form with two buttons sends the decision in it.
    const fields = new FormData(element, (event.nativeEvent as SubmitEvent).submitter);
    fields.set("csrf", csrf);
    fields.set("key", key);
    setSending(true);
    setRefusal("");
    try {
      const response = await fetch(form.action, {
        method: "POST",
        headers: { Accept: "application/json" }, // the board then gives the reason for a refusal as data
        body: new URLSearchParams(fields as unknown as Record<string, string>),
      });
      setKey(crypto.randomUUID());
      setConfirm(undefined);
      if (response.status === 428) {
        const step = await response.json();
        setConfirm({ effect: step.detail, button: step.confirm });
      } else if (!response.ok) {
        setRefusal((await response.json()).detail);
      } else if (new URL(response.url).pathname === location.pathname) {
        // The next page is this page. Its new address names the save, and the page shows the receipt.
        history.replaceState(null, "", response.url);
        element.reset();
        dispatchEvent(new Event("refresh"));
      } else {
        location.assign(response.url);
      }
    } catch {
      setRefusal("The board did not answer. Try again.");
    }
    setSending(false);
  }

  return (
    <form onSubmit={send}>
      <Stack space="space.100">
        {/* The confirm step sends the fields as they are, so the reader cannot change them during the step. */}
        <div style={{ display: confirm ? "none" : "contents" }}>
          {form.fields.map((field) => <Field key={field.name + field.value} field={field} />)}
        </div>
        {refusal && <SectionMessage appearance="error" title="Not saved"><p>{refusal}</p></SectionMessage>}
        {confirm && <SectionMessage appearance="warning" title="Confirm the change"><p>{confirm.effect}</p></SectionMessage>}
        <Inline space="space.100" alignBlock="center" shouldWrap>
          {confirm ? (
            <>
              <Button type="submit" name="confirm" value="yes" appearance="warning" isDisabled={sending}>{confirm.button}</Button>
              <Button onClick={() => setConfirm(undefined)}>Cancel</Button>
            </>
          ) : (
            form.buttons.map((button, place) => (
              <Button key={button.label} type="submit" name={button.name} value={button.value} appearance={place === 0 ? "primary" : "default"} isDisabled={sending}>
                {button.label}
              </Button>
            ))
          )}
          {form.help && <a href={`/help#${form.help}`}>Help</a>}
        </Inline>
      </Stack>
    </form>
  );
}

function Forms({ forms, csrf }: { forms: api.ItemForm[]; csrf: string }) {
  return <>{forms.map((form) => <Form key={form.action + form.title} form={form} csrf={csrf} />)}</>;
}

// One open action: what must be done, who does it and until when, and the forms that close it.
function Action({ action, csrf }: { action: api.ItemAction; csrf: string }) {
  return (
    <div style={action.yours ? waitingCard : card}>
      <Stack space="space.150">
        <div style={written}><Text weight="medium">{action.body}</Text></div>
        <Inline space="space.100" alignBlock="center" shouldWrap>
          <Text size="small" color="color.text.subtle">
            {action.yours ? "You" : action.owner} · {action.due ? `due ${action.due}` : "no due date"}
          </Text>
          {action.overdue && <Lozenge appearance="removed">Late</Lozenge>}
        </Inline>
        {action.note && <Text size="small" color="color.text.subtle">{action.note}</Text>}
        <Forms forms={action.forms} csrf={csrf} />
      </Stack>
    </div>
  );
}

function agentNow(agent: api.ItemAgent) {
  if (agent.state === "working") return `An agent is ${agent.doing} this item. It started ${agent.working_for} ago.`;
  if (agent.state === "needs_you") return "The agent waits for you.";
  if (agent.state === "reply_waits") return "Your reply waits for a free agent slot. The agent gets it when a slot is free.";
  if (agent.state === "finished") return `The agent finished ${agent.doing}.`;
  if (agent.state === "stopped") return "The agent stopped.";
  return `The ${agent.doing} is closed.`;
}

function Agent({ agent, csrf }: { agent: api.ItemAgent; csrf: string }) {
  return (
    <Section title="Agent">
      <div style={card}>
        <Stack space="space.150">
          <Text weight="medium">{agentNow(agent)}</Text>
          {agent.reason && <Text color="color.text.subtle">{agent.reason}</Text>}
          {agent.report && (
            <Stack space="space.050">
              <Text size="small" color="color.text.subtle">Latest report</Text>
              <div style={written}>{agent.report}</div>
              {agent.report_more && (
                <details>
                  <summary>More of the report</summary>
                  <div style={written}>{agent.report_more}</div>
                </details>
              )}
            </Stack>
          )}
          <Forms forms={agent.forms} csrf={csrf} />
        </Stack>
      </div>
    </Section>
  );
}

function HistoryLine({ event }: { event: api.ItemEvent }) {
  return (
    <li style={{ margin: 0 }}>
      <Text size="small" color="color.text.subtle">
        {event.when} · {event.text} {event.linked !== null && <WorkLink id={event.linked} />} · {event.who}
      </Text>
    </li>
  );
}

const newest = 5; // the number of history lines that the page shows before the fold
const timeLine: CSSProperties = { listStyle: "none", margin: 0, padding: `0 0 0 ${token("space.150")}`, borderLeft: `2px solid ${token("color.border")}`, display: "grid", gap: token("space.075") };

export default function WorkItem({ data }: { data: api.WorkItem }) {
  const { csrf } = data;
  const waiting = data.actions.filter((action) => action.yours);
  const others = data.actions.filter((action) => !action.yours);
  return (
    <Stack space="space.400">
      <Stack space="space.200">
        <Inline space="space.100" alignBlock="center" shouldWrap>
          <Lozenge isBold>{data.where}</Lozenge>
          <Text color="color.text.subtle">{data.kind}</Text>
        </Inline>
        {data.stage !== null && <Steps at={data.stage} />}
        {data.detail && <div style={written}>{data.detail}</div>}
      </Stack>

      {data.saved && (
        <SectionMessage appearance="success" title={`Saved: GF-${data.saved.work_id} ${data.saved.title}`}>
          <Stack space="space.100">
            <Text>{data.saved.text}</Text>
            {data.saved.undo && <Form form={data.saved.undo} csrf={csrf} />}
          </Stack>
        </SectionMessage>
      )}

      {(waiting.length > 0 || data.decide) && (
        <Section title="Waiting for you">
          {waiting.map((action) => <Action key={action.body} action={action} csrf={csrf} />)}
          {data.decide && (
            <details style={waitingCard}>
              <summary>Decide what happens with this item</summary>
              <div style={{ paddingTop: token("space.150") }}><Form form={data.decide} csrf={csrf} /></div>
            </details>
          )}
        </Section>
      )}

      {data.agent && <Agent agent={data.agent} csrf={csrf} />}

      {others.length > 0 && (
        <Section title="Next">
          {others.map((action) => <Action key={action.body} action={action} csrf={csrf} />)}
        </Section>
      )}

      {(data.messages.length > 0 || data.message_form) && (
        <Section title="Messages">
          {data.messages.map((message, place) => (
            <Stack key={place} space="space.050">
              <Text size="small" color="color.text.subtle">
                {message.speaker}
                {message.relayed_by && ` (relayed by ${message.relayed_by})`}
                {message.private && " · private"} · {message.when}
              </Text>
              <div style={written}>{message.body}</div>
            </Stack>
          ))}
          {data.message_form && <Form form={data.message_form} csrf={csrf} />}
        </Section>
      )}

      <Section title="History">
        <ol style={timeLine}>
          {data.history.slice(0, newest).map((event, place) => <HistoryLine key={place} event={event} />)}
        </ol>
        {data.history.length > newest && (
          <details>
            <summary>Earlier · {data.history.length - newest}</summary>
            <ol style={{ ...timeLine, marginTop: token("space.100") }}>
              {data.history.slice(newest).map((event, place) => <HistoryLine key={place} event={event} />)}
            </ol>
          </details>
        )}
      </Section>

      {data.forms.length > 0 && (
        <details>
          <summary>More actions</summary>
          <Stack space="space.100">
            {data.forms.map((form) => (
              <details key={form.action + form.title} style={card}>
                <summary>{form.title}</summary>
                <div style={{ paddingTop: token("space.150") }}><Form form={form} csrf={csrf} /></div>
              </details>
            ))}
          </Stack>
        </details>
      )}

      <details>
        <summary>Details</summary>
        <Stack space="space.200">
          {data.facts.map((group) => (
            <Stack key={group.title} space="space.100">
              <Heading size="xsmall" as="h3">{group.title}</Heading>
              {group.rows.map((fact, place) => (
                <Stack key={place} space="space.0">
                  <Text size="small" color="color.text.subtle">{fact.label}</Text>
                  {fact.block ? (
                    <pre style={{ ...written, margin: 0 }}>{fact.text}</pre>
                  ) : (
                    <div style={written}>{fact.href ? <a href={fact.href}>{fact.text}</a> : fact.text}</div>
                  )}
                </Stack>
              ))}
            </Stack>
          ))}
        </Stack>
      </details>
    </Stack>
  );
}
